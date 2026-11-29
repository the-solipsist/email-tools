#!/usr/bin/env python3
"""Send mail easily through configured accounts in aerc's accounts.conf.

Accepts a Markdown or HTML file containing headers (YAML frontmatter or RFC 822
format), or traditional CLI flags. Automatically sends both HTML and clean plain
text (multipart/alternative). Markdown is rendered to HTML via pandoc; HTML input
(.html/.htm file, --html, "Format: html" header, or a body starting with
<!DOCTYPE/<html) is sent as-is, with the plain-text part derived via pandoc.

Usage:
    # Easiest: Markdown file with headers
    send-mail draft.md
    send-mail --dry-run draft.md

    # Markdown file + CLI flags
    send-mail --to recipient@example.com --subject "Hello" message.md

    # Raw HTML body (headers at the top, same as Markdown)
    send-mail draft.html
    cat draft.html | send-mail --html --dry-run

    # Piped input
    cat draft.md | send-mail --dry-run

    # Classic syntax (still supported)
    send-mail user@example.com --to recipient@example.com \\
        --subject "Hello" --body-file message.md
"""
import argparse
import email.policy
import email.utils
import mimetypes
import os
import re
import shutil
import smtplib
import ssl
import subprocess
import sys
import urllib.parse

try:
    import yaml
except ImportError:
    yaml = None

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import config_loader

ACCOUNTS_CONF = config_loader.get_accounts_conf_path()
resolve_account_key = config_loader.resolve_account_key
parse_accounts = config_loader.parse_accounts


def split_smtp(uri):
    scheme, _, rest = uri.partition('://')
    userinfo, _, hostport = rest.rpartition('@')
    user, _, password = userinfo.partition(':')
    user = urllib.parse.unquote(user)
    password = urllib.parse.unquote(password) if password else None
    host, _, port = hostport.partition(':')
    port = int(port) if port else (465 if 'smtps' in scheme else 587)
    return scheme, user, password, host, port


def smtp_password(account):
    cmd = account.get('outgoing-cred-cmd') or account.get('source-cred-cmd')
    if cmd:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        if out.returncode != 0:
            sys.exit(f'error: outgoing-cred-cmd failed: {out.stderr.strip()}')
        return out.stdout.strip()
    _, _, password, _, _ = split_smtp(account['outgoing'])
    if not password:
        sys.exit('error: no password in outgoing URI and no cred-cmd set')
    return password


def resolve_account(accounts, account_name=None, from_addr=None):
    """Resolve the sending account by account key/alias, exact From address, or default.

    Never guesses: an unknown or ambiguous name or From address is an error,
    since sending through the wrong account is not reversible.
    """
    if account_name:
        key = resolve_account_key(account_name, accounts)
        if key is None:
            sys.exit(f'error: no unique account in {ACCOUNTS_CONF} matches {account_name!r} '
                     f'(available: {", ".join(accounts)})')
        return key, accounts[key]

    if from_addr:
        _, email_addr = email.utils.parseaddr(str(from_addr))
        target = (email_addr or str(from_addr)).strip().lower()
        hits = [k for k, v in accounts.items()
                if 'outgoing' in v and target in (
                    k.lower(), email.utils.parseaddr(v.get('from', ''))[1].lower())]
        if len(hits) == 1:
            return hits[0], accounts[hits[0]]
        if hits:
            sys.exit(f'error: From {target} matches several accounts ({", ".join(hits)}); '
                     'pass --account')
        sys.exit(f'error: no account in {ACCOUNTS_CONF} sends as {target}; '
                 'pass --account to send through a specific one')

    # Fallback 1: Priority account from config
    prio = resolve_account_key(config_loader.get_priority_account(), accounts)
    if prio and 'outgoing' in accounts[prio]:
        return prio, accounts[prio]

    # Fallback 2: First account with outgoing SMTP
    for k, v in accounts.items():
        if 'outgoing' in v:
            return k, v

    sys.exit('error: could not determine account and no default outgoing account found')


def parse_md_message(content):
    """Extract headers/frontmatter from markdown, returning (headers_dict, clean_body)."""
    headers = {}
    body = content

    # 1. YAML frontmatter (between --- and ---)
    m_yaml = re.match(r'^---\s*\n(.*?)\n---\s*\n(.*)$', content, re.DOTALL)
    if m_yaml:
        header_text, body = m_yaml.group(1), m_yaml.group(2)
        if yaml:
            try:
                parsed = yaml.safe_load(header_text)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        headers[k.lower().replace('_', '-')] = v
                    return headers, body.strip()
            except Exception:
                pass
        for line in header_text.splitlines():
            k, _, v = line.partition(':')
            if k and v:
                headers[k.strip().lower().replace('_', '-')] = v.strip()
        return headers, body.strip()

    # 2. RFC 822 style headers at the top of the file
    m_rfc = re.match(r'^(([A-Za-z\-]+:[^\n]*\n)+)\s*\n(.*)$', content, re.DOTALL)
    if m_rfc:
        header_text, body = m_rfc.group(1), m_rfc.group(3)
        for line in header_text.splitlines():
            k, _, v = line.partition(':')
            if k and v:
                key = k.strip().lower().replace('_', '-')
                val = v.strip()
                if key in ('attach', 'attachment', 'attachments', 'cc', 'to', 'bcc', 'references'):
                    if key in headers:
                        if isinstance(headers[key], list):
                            headers[key].append(val)
                        else:
                            headers[key] = [headers[key], val]
                    else:
                        headers[key] = val
                else:
                    headers[key] = val
        return headers, body.strip()

    return headers, body.strip()


def to_list_helper(val):
    if not val:
        return []
    if isinstance(val, list):
        res = []
        for item in val:
            res.extend(to_list_helper(item))
        return res
    return [x.strip() for x in str(val).split(',') if x.strip()]


def parse_address_list(val):
    """Parse RFC 5322 address list(s), preserving commas inside quoted display names."""
    if not val:
        return []
    raw_items = val if isinstance(val, list) else [val]
    strings = [str(x) for x in raw_items if x]
    out = []
    for name, addr in email.utils.getaddresses(strings):
        addr = addr.strip()
        if not addr:
            continue
        out.append(email.utils.formataddr((name.strip(), addr)) if name.strip() else addr)
    return out


PLAIN_EMAIL_DEFAULTS = os.path.join(
    os.path.dirname(os.path.realpath(__file__)), 'plain_email.yaml'
)


def markdown_to_html(md):
    # hard_line_breaks: in email, a newline is a line break. Without it,
    # signature blocks ("Warm regards,\nName\nTitle") collapse into one line.
    proc = subprocess.run(['pandoc', '-f', 'markdown+hard_line_breaks', '-t', 'html5'],
                          input=md, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f'error: pandoc conversion failed: {proc.stderr.strip()}')
    return proc.stdout


def markdown_to_plain(md):
    """Render Markdown as clean plaintext email (pandoc + plain_email.yaml, fallback to md_plain.py)."""
    if shutil.which('pandoc') is None:
        import md_plain
        return md_plain.markdown_to_plain(md)
    proc = subprocess.run(
        ['pandoc', '-d', PLAIN_EMAIL_DEFAULTS],
        input=md, capture_output=True, text=True,
    )
    if proc.returncode != 0:
        sys.exit(f'error: pandoc conversion failed: {proc.stderr.strip()}')
    return proc.stdout


def html_to_plain(html):
    proc = subprocess.run(['pandoc', '-f', 'html', '-t', 'plain', '--wrap=none'],
                          input=html, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f'error: pandoc conversion failed: {proc.stderr.strip()}')
    return proc.stdout


def looks_like_html(body):
    return bool(re.match(r'\s*<(!doctype\s+html|html)[\s>]', body, re.IGNORECASE))


def wrap_html_document(body_html):
    """Wrap an HTML fragment in a minimal HTML5 email document."""
    return (
        '<!DOCTYPE html>\n'
        '<html lang="en">\n'
        '<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        '</head>\n'
        '<body>\n'
        f'{body_html.rstrip()}\n'
        '</body>\n'
        '</html>\n'
    )


def connect_smtp(host, port, scheme):
    """Open an SMTP connection with verified TLS (implicit TLS or STARTTLS)."""
    ctx = ssl.create_default_context()
    if 'smtps' in scheme or port == 465:
        return smtplib.SMTP_SSL(host, port, context=ctx)
    smtp = smtplib.SMTP(host, port)
    smtp.starttls(context=ctx)
    return smtp


def insert_html_quote(html, quote_html):
    """Insert quote_html just before </body> if present, else append it."""
    m = re.search(r'</body\s*>', html, re.IGNORECASE)
    if m:
        return html[:m.start()] + quote_html + '\n' + html[m.start():]
    return f'{html}\n{quote_html}'


def gmail_thread_message_ids(imap, uid):
    """Message-IDs of the Gmail thread containing the selected message's UID, oldest first.

    Returns [] on non-Gmail servers or on any failure (callers fall back to the
    parent's own References).
    """
    import imap_common
    try:
        if not imap_common.is_gmail(imap):
            return []
        typ, data = imap.uid('FETCH', uid, '(X-GM-THRID)')
        m = re.search(rb'X-GM-THRID (\d+)', b' '.join(x if isinstance(x, bytes) else x[0] for x in data))
        if typ != 'OK' or not m:
            return []
        thrid = m.group(1).decode()
        imap_common.select(imap, '[Gmail]/All Mail', readonly=True)
        uids = imap_common.uid_search(imap, ['X-GM-THRID', thrid])
        found = []
        for _u, hdr in imap_common.fetch_headers(imap, uids):
            mid = (hdr.get('Message-ID') or '').strip()
            try:
                when = email.utils.parsedate_to_datetime(hdr.get('Date') or '').timestamp()
            except (TypeError, ValueError):
                when = 0
            if mid:
                found.append((when, mid))
        return [mid for _w, mid in sorted(found)]
    except Exception as exc:  # best effort only
        print(f'warning: could not expand thread references: {exc}', file=sys.stderr)
        return []


def parse_reply_spec(spec):
    """Classify a --reply target into a structured tuple, or None if unrecognized.

    Supported formats:
      - existing local .eml path         -> ('file', expanded_path)
      - [ACCOUNT:]<msg-id@host>[:FOLDER] -> ('msgid', account_or_None, msgid, folder_or_None)
      - ACCOUNT:UID[:FOLDER]             -> ('uid', account, uid, folder_or_None)
    """
    expanded = os.path.expanduser(spec.strip())
    if os.path.exists(expanded):
        return ('file', expanded)
    m_mid = re.fullmatch(r'(?:([^:/<>]+):)?(<[^<>\s]+@[^<>\s]+>)(?::(.+))?', expanded)
    if m_mid:
        return ('msgid', m_mid.group(1), m_mid.group(2), m_mid.group(3))
    m_uid = re.fullmatch(r'([^:/]+):(\d+)(?::(.+))?', expanded)
    if m_uid:
        return ('uid', m_uid.group(1), m_uid.group(2), m_uid.group(3))
    return None


def _default_reply_folder(imap):
    import imap_common
    if imap_common.is_gmail(imap):
        return imap_common.find_special_folder(imap, '\\All', '[Gmail]/All Mail')
    return 'INBOX'


def parse_parent_email(path, default_account=None):
    """Parse a parent .eml file or live IMAP message to extract threading metadata,
    recipients, and body for quoting.
    """
    import email.policy
    parsed = parse_reply_spec(path)
    if parsed is None:
        sys.exit('error: reply target not found (expected .eml path, ACCOUNT:UID[:FOLDER], '
                 f'or [ACCOUNT:]<Message-ID>[:FOLDER]): {path}')

    thread_ids = []
    kind = parsed[0]
    if kind == 'file':
        with open(parsed[1], 'rb') as f:
            msg = email.message_from_binary_file(f, policy=email.policy.default)
    else:
        import imap_common
        acct = parsed[1] or default_account
        if not acct:
            sys.exit(f'error: --reply {path!r} needs an account (pass ACCOUNT:<Message-ID>, '
                     '--account, or a From: header)')
        folder = parsed[3]
        _key, account = imap_common.resolve_account(acct)
        imap = imap_common.connect(account)
        try:
            folder = folder or _default_reply_folder(imap)
            imap_common.select(imap, folder, readonly=True)
            if kind == 'uid':
                uid = parsed[2]
            else:
                msgid = parsed[2]
                hits = imap_common.search(imap, message_id=msgid, limit=1)
                if not hits:
                    sys.exit(f'error: no message with Message-ID {msgid} in {folder} of {acct}')
                uid = hits[0][0]
            raw = imap_common.fetch_raw(imap, uid)
            thread_ids = gmail_thread_message_ids(imap, uid)
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        if not raw:
            sys.exit(f'error: no message with UID {uid} in {folder} of {acct}')
        msg = email.message_from_bytes(raw, policy=email.policy.default)

    msg_id = msg.get('Message-ID', '').strip()
    if msg_id and not msg_id.startswith('<'):
        msg_id = f'<{msg_id}>'

    refs = msg.get('References', '').strip()
    if thread_ids:
        # The parent's own References is often truncated or missing (some
        # mailers drop it); add every Message-ID in the Gmail thread, oldest first.
        have = refs.split()
        refs = ' '.join(have + [i for i in thread_ids if i not in have and i != msg_id])
    new_refs = f'{refs} {msg_id}'.strip() if refs else msg_id

    orig_subj = msg.get('Subject', '')
    clean_subj = re.sub(r'^(\s*re:\s*)+', '', orig_subj, flags=re.IGNORECASE).strip()
    re_subj = f'Re: {clean_subj}' if clean_subj else 'Re:'

    from_ = msg.get('From', '')
    reply_to = msg.get('Reply-To', '') or from_
    date = msg.get('Date', '')

    parent_to = parse_address_list(msg.get('To', ''))
    parent_cc = parse_address_list(msg.get('Cc', ''))

    # Extract body text for quoting
    body_text = ''
    part = msg.get_body(preferencelist=('plain', 'html'))
    if part:
        content = part.get_content()
        if part.get_content_type() == 'text/html':
            proc = subprocess.run(['pandoc', '-f', 'html', '-t', 'markdown'],
                                  input=content, capture_output=True, text=True)
            body_text = proc.stdout if proc.returncode == 0 else content
        else:
            body_text = content

    return {
        'message_id': msg_id,
        'references': new_refs,
        'subject': re_subj,
        'to': [reply_to] if reply_to else [],
        'parent_to': parent_to,
        'parent_cc': parent_cc,
        'from': from_,
        'all_recipients': [x for x in parent_to + parent_cc if x],
        'date': date,
        'body': body_text.strip(),
    }


def format_reply_quote_header(from_str, date_str):
    """Format quoted reply header as: <email> [YYYY-MM-DD HH:MM +-offset]:"""
    _, email_addr = email.utils.parseaddr(from_str)
    if not email_addr:
        email_addr = from_str.strip('<>')

    formatted_date = ''
    if date_str:
        try:
            dt = email.utils.parsedate_to_datetime(date_str)
            offset_str = dt.strftime('%z')
            formatted_date = dt.strftime(f'%Y-%m-%d %H:%M {offset_str}')
        except Exception:
            formatted_date = date_str.strip()

    if formatted_date:
        return f'<{email_addr}> [{formatted_date}]:'
    return f'<{email_addr}>:'


def gmail_quote_style(html):
    """Restyle blockquotes preceded by an attribution paragraph into Gmail's native quote markup."""
    # Match <email> [date] attribution generated by pandoc
    m = re.search(
        r'<p>\s*<a\s+href=[\'"]mailto:([^\'"]+)[\'"][^>]*>\s*\1\s*</a>\s*'
        r'(\[\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\s+[+-]\d{4}\]:?)\s*</p>\s*<blockquote>',
        html, re.DOTALL | re.IGNORECASE
    )
    if m:
        addr, date = m.group(1), m.group(2)
        attr = f'&lt;<a href="mailto:{addr}">{addr}</a>&gt; {date}'
    else:
        m = re.search(
            r'<p>((?:(?!</p>).)*?(?:\[\d{4}-\d{2}-\d{2}[^\]]*\]|On\s+.*?wrote|wrote\s*:)(?:(?!</p>).)*?)</p>\s*<blockquote>',
            html, re.DOTALL | re.IGNORECASE
        )
        if not m:
            return html
        attr = m.group(1).strip()

    new = (
        '<div class="gmail_quote">\n'
        f'<div dir="ltr" class="gmail_attr">{attr}<br></div>\n'
        '<blockquote class="gmail_quote" style="margin:0px 0px 0px '
        '0.8ex;border-left:1px solid rgb(204,204,204);padding-left:1ex">\n'
    )
    res = html[:m.start()] + new + html[m.end():]
    return res.replace('</blockquote>', '</blockquote>\n</div>', 1)


def quote_to_html(quote_md):
    """Render a reply quote (attribution line, blank, then '> ' lines) as Gmail quote HTML.

    Built directly rather than through pandoc: the parent's text is plain and
    already carries its own '>' markers, which Markdown would reflow into one
    paragraph of literal '&gt;'. Existing '>' depth becomes nested blockquotes
    and every line break is kept.
    """
    import html as htmllib
    intro, _, rest = quote_md.partition('\n\n')
    attr = htmllib.escape(intro.strip())
    attr = re.sub(r'&lt;([^\s&;@]+@[^\s&;]+)&gt;',
                  r'&lt;<a href="mailto:\1">\1</a>&gt;', attr, count=1)
    style = ('margin:0px 0px 0px 0.8ex;border-left:1px solid rgb(204,204,204);'
             'padding-left:1ex')
    out, depth = [], 0
    for line in rest.splitlines():
        m = re.match(r'((?:>[ \t]?)+)', line)
        d = m.group(1).count('>') if m else 0
        text = line[m.end():] if m else line
        # The outer '> ' we added is the base level (1); deeper ones nest.
        want = max(d - 1, 0)
        while depth < want:
            out.append(f'<blockquote class="gmail_quote" style="{style}">')
            depth += 1
        while depth > want:
            out.append('</blockquote>')
            depth -= 1
        out.append(htmllib.escape(text) + '<br>')
    out.append('</blockquote>' * depth)
    body = '\n'.join(out)
    return ('<div class="gmail_quote">\n'
            f'<div dir="ltr" class="gmail_attr">{attr}<br></div>\n'
            f'<blockquote class="gmail_quote" style="{style}">\n{body}\n'
            '</blockquote>\n</div>\n')


def build_message(account, from_, to_list, cc_list, bcc_list, subject, body, files,
                  in_reply_to, references, is_html=False, quote_md=None):
    """Build a multipart/alternative message from a Markdown or HTML body.

    quote_md, if given, is a Markdown reply quote (attribution + '>' lines)
    appended to both parts.
    """
    from email.message import EmailMessage
    if is_html:
        html = body
        plain_text = html_to_plain(body)
        if quote_md:
            html = insert_html_quote(html, quote_to_html(quote_md))
            plain_text = f'{plain_text.rstrip()}\n\n{quote_md}'
    else:
        # markdown+hard_line_breaks turns every newline into <br />; strip any
        # trailing backslashes so they don't produce double <br /> tags or
        # appear in the plain-text part.
        clean_body = re.sub(r'\\+\r?\n', '\n', body)
        html_body = gmail_quote_style(markdown_to_html(clean_body))
        plain_text = markdown_to_plain(clean_body)
        if quote_md:
            html_body = f'{html_body.rstrip()}\n{quote_to_html(quote_md)}'
            plain_text = f'{plain_text.strip()}\n\n{quote_md}'
        html = wrap_html_document(html_body)
    msg = EmailMessage()
    msg['From'] = from_ or account.get('from')
    msg['To'] = ', '.join(to_list)
    if cc_list:
        msg['Cc'] = ', '.join(cc_list)
    if bcc_list:
        msg['Bcc'] = ', '.join(bcc_list)
    msg['Subject'] = subject
    msg['Date'] = email.utils.formatdate(localtime=True)
    sender_addr = email.utils.parseaddr(msg['From'] or '')[1]
    domain = sender_addr.split('@', 1)[1] if '@' in sender_addr else None
    msg['Message-ID'] = email.utils.make_msgid(domain=domain)
    if in_reply_to:
        msg['In-Reply-To'] = in_reply_to
    if references:
        if isinstance(references, list):
            references = ' '.join(references)
        msg['References'] = references
    msg.set_content(plain_text)
    msg.add_alternative(html, subtype='html')
    for path in files:
        path = os.path.expanduser(path)
        if not os.path.exists(path):
            sys.exit(f'error: attachment file not found: {path}')
        fname = os.path.basename(path)
        ctype, _ = mimetypes.guess_type(fname)
        if ctype is None:
            ctype = 'application/octet-stream'
        maintype, subtype = ctype.split('/', 1)
        with open(path, 'rb') as fh:
            msg.add_attachment(fh.read(), maintype=maintype, subtype=subtype,
                               filename=fname)
    return msg


def save_to_sent(account, msg):
    """APPEND a copy to the account's Sent folder (found via its \\Sent flag) over IMAP.

    Needed for relays that don't file sent mail themselves (e.g. smtp2go
    for a custom-domain relay); Gmail's own SMTP auto-saves, so callers skip it there.
    Skipped with a warning when the account has no IMAP source.
    """
    import imaplib
    import time

    import imap_common
    if not account.get('source', '').startswith('imap'):
        print('warning: no IMAP source; sent copy not saved', file=sys.stderr)
        return
    if 'Date' not in msg:
        msg['Date'] = email.utils.formatdate(localtime=True)
    try:
        imap = imap_common.connect(account)
    except (SystemExit, OSError, imaplib.IMAP4.error) as e:
        print(f'warning: IMAP login failed ({e}); sent copy not saved', file=sys.stderr)
        return
    with imap:
        sent = imap_common.find_special_folder(imap, '\\Sent')
        if not sent:
            print('warning: no \\Sent folder found; sent copy not saved', file=sys.stderr)
            return
        typ, _ = imap.append(imap_common.quote_mailbox(sent), '\\Seen',
                             imaplib.Time2Internaldate(time.time()),
                             msg.as_bytes(policy=email.policy.SMTP))
        if typ != 'OK':
            print('warning: IMAP APPEND failed; sent copy not saved', file=sys.stderr)
            return
    print(f'saved to {sent}')


def save_to_drafts(account, msg):
    """APPEND a composed message to the account's Drafts folder (\\Drafts) over IMAP."""
    import imaplib
    import time

    import imap_common
    if not account.get('source', '').startswith('imap'):
        sys.exit('error: --save-draft requires an IMAP source in accounts.conf')
    if 'Date' not in msg:
        msg['Date'] = email.utils.formatdate(localtime=True)
    imap = imap_common.connect(account)
    with imap:
        drafts = imap_common.find_special_folder(imap, '\\Drafts', 'Drafts')
        typ, _ = imap.append(imap_common.quote_mailbox(drafts), '(\\Draft \\Seen)',
                             imaplib.Time2Internaldate(time.time()),
                             msg.as_bytes(policy=email.policy.SMTP))
        if typ != 'OK':
            sys.exit(f'error: IMAP APPEND to {drafts!r} failed')
    return drafts


def _email_addr(s):
    return (email.utils.parseaddr(s)[1] or s).strip().lower()


def resolve_reply_to(parent, self_from=''):
    """Determine default To: list for a reply.

    When replying to your own sent message, inherit the parent's To: rather
    than addressing the reply to yourself.
    """
    if self_from and parent.get('from') and _email_addr(parent['from']) == _email_addr(self_from):
        if parent.get('parent_to'):
            return list(parent['parent_to'])
    return list(parent['to'])


def merge_reply_all_cc(to_list, cc_list, parent_recipients, self_from=''):
    """Return cc_list extended with parent_recipients not already in to_list/cc_list or self."""
    seen = {_email_addr(x) for x in list(to_list) + list(cc_list) if x}
    if self_from:
        seen.add(_email_addr(self_from))
    out = list(cc_list)
    for r in parent_recipients:
        a = _email_addr(r)
        if r and a and a not in seen:
            seen.add(a)
            out.append(r)
    return out


_ATTACH_HINT_RE = re.compile(
    r'\b(attached|attachment|attachments|attaching|enclosed|enclosing|pfa)\b',
    re.IGNORECASE,
)


def mentions_attachment(body, is_html=False):
    """Return True if non-quoted body text appears to promise an attachment."""
    if not body:
        return False
    text = html_to_plain(body) if is_html else body
    unquoted = '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('>'))
    return bool(_ATTACH_HINT_RE.search(unquoted))


def check_send_safety(to_list, auto_cc_count, body, attach_files, self_from='',
                      is_html=False, allow_self=False, no_attach_check=False,
                      confirm_many=False, max_auto_cc=5):
    """Return a list of safety issues (empty if safe to send)."""
    issues = []
    self_addr = _email_addr(self_from) if self_from else ''
    if not allow_self and self_addr and to_list and all(_email_addr(x) == self_addr for x in to_list):
        issues.append(f'To: only addresses yourself ({self_addr}); pass --allow-self if intended')
    if not no_attach_check and not attach_files and mentions_attachment(body, is_html=is_html):
        issues.append('body mentions an attachment but no files are attached; '
                      'pass --attach FILE or --no-attach-check')
    if not confirm_many and auto_cc_count > max_auto_cc:
        issues.append(f'reply-all automatically added {auto_cc_count} Cc recipient(s) '
                      f'(limit {max_auto_cc}); pass --confirm-many-recipients or --reply-sender')
    return issues


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('target', nargs='?', default=None,
                    help='Path to Markdown/HTML file, or aerc account key')
    ap.add_argument('-f', '--file', help='Path to Markdown/HTML file with body / headers')
    ap.add_argument('-a', '--account', help='aerc account key (auto-detected if omitted)')
    ap.add_argument('-r', '--reply', '--reply-to-file', dest='reply_file',
                    help='Message being replied to: path to a .eml, ACCOUNT:UID[:FOLDER], '
                         'or [ACCOUNT:]<Message-ID>[:FOLDER] (live IMAP; builds full References)')
    ap.add_argument('--reply-all', action='store_true',
                    help='Reply to all (default when --reply is given; kept for compatibility)')
    ap.add_argument('--reply-sender', '--no-reply-all', dest='reply_sender', action='store_true',
                    help='Reply only to the sender instead of replying to all')
    ap.add_argument('--no-quote', action='store_true',
                    help='Do not automatically quote parent message body when replying')
    ap.add_argument('--to', help='comma-separated recipient(s)')
    ap.add_argument('--cc', default='', help='comma-separated Cc recipient(s)')
    ap.add_argument('--bcc', default='', help='comma-separated Bcc recipient(s)')
    ap.add_argument('--subject', help='Email subject')
    ap.add_argument('--body', help='Markdown (or HTML, with --html) body string')
    ap.add_argument('--body-file', help='File with Markdown/HTML body')
    ap.add_argument('--html', action='store_true',
                    help='Treat body as raw HTML (auto-detected for .html/.htm files, '
                         '"Format: html" header, or a body starting with <!DOCTYPE/<html)')
    ap.add_argument('--attach', action='append', default=[],
                    help='File to attach (repeatable)')
    ap.add_argument('--new-thread', action='store_true',
                    help='Allow a "Re:" subject without --reply (deliberately start a new thread)')
    ap.add_argument('--in-reply-to', help='Message-ID being replied to')
    ap.add_argument('--references', help='Full References chain')
    ap.add_argument('--from', dest='from_', help='Override From header / email address')
    ap.add_argument('--dry-run', action='store_true',
                    help='Write .eml to stdout instead of sending')
    ap.add_argument('--save-draft', '--draft', dest='save_draft', action='store_true',
                    help='Save composed message to the account\'s IMAP Drafts folder instead of sending')
    ap.add_argument('--no-save-sent', action='store_true',
                    help='Skip filing a copy in Sent via IMAP')
    ap.add_argument('--allow-self', action='store_true',
                    help='Allow sending when To: only addresses yourself')
    ap.add_argument('--no-attach-check', action='store_true',
                    help='Skip the "body mentions attachment without --attach" safety check')
    ap.add_argument('--confirm-many-recipients', action='store_true',
                    help='Allow reply-all when it automatically adds more than 5 Cc recipients')
    args = ap.parse_args()

    accounts = parse_accounts(ACCOUNTS_CONF)

    # Determine input source & account from positional argument
    md_content = None
    source_path = None
    account_key = args.account

    if args.target:
        if args.target == '-' or os.path.isfile(args.target) or args.target.endswith(('.md', '.html', '.htm')):
            if args.target == '-':
                md_content = sys.stdin.read()
            else:
                source_path = args.target
                with open(args.target, encoding='utf-8') as fh:
                    md_content = fh.read()
        else:
            resolved = resolve_account_key(args.target, accounts)
            if resolved and resolved in accounts:
                account_key = resolved
            elif os.path.exists(args.target):
                source_path = args.target
                with open(args.target, encoding='utf-8') as fh:
                    md_content = fh.read()
            else:
                sys.exit(f'error: "{args.target}" is neither an existing file nor a known account in {ACCOUNTS_CONF}')

    if args.file:
        source_path = args.file
        with open(args.file, encoding='utf-8') as fh:
            md_content = fh.read()
    elif args.body_file:
        source_path = args.body_file
        with open(args.body_file, encoding='utf-8') as fh:
            md_content = fh.read()
    elif args.body:
        md_content = args.body
    elif md_content is None and not sys.stdin.isatty():
        md_content = sys.stdin.read()

    if md_content is None:
        ap.error('no message content provided (specify a .md file, --body, --body-file, or pipe to stdin)')

    # Parse headers/frontmatter from markdown content
    file_headers, md_body = parse_md_message(md_content)

    fmt = str(file_headers.get('format') or '').strip().lower()
    is_html = (args.html or fmt == 'html' or
               (fmt != 'markdown' and
                ((source_path or '').lower().endswith(('.html', '.htm')) or looks_like_html(md_body))))

    from_ = args.from_ or file_headers.get('from')
    account_key = account_key or file_headers.get('account')

    # Handle parent email reply if specified
    reply_target = (args.reply_file or file_headers.get('reply') or
                    file_headers.get('reply-to-file') or file_headers.get('in-reply-to-file'))
    default_reply_acct = account_key
    if reply_target and not default_reply_acct and from_:
        try:
            default_reply_acct = resolve_account(accounts, from_addr=from_)[0]
        except SystemExit:
            default_reply_acct = None
    parent = parse_parent_email(reply_target, default_account=default_reply_acct) if reply_target else None

    # Every reply must be threaded: refuse "Re:"/--reply-all without a parent.
    if not parent:
        if args.reply_all or file_headers.get('reply-all'):
            sys.exit('error: --reply-all needs --reply ACCOUNT:UID[:FOLDER] (or a parent .eml)')
        subj = args.subject or file_headers.get('subject') or ''
        if (re.match(r'\s*re\s*:', subj, re.IGNORECASE) and not args.new_thread
                and not (args.in_reply_to or file_headers.get('in-reply-to'))):
            sys.exit('error: subject looks like a reply ("Re:") but no --reply given, so it '
                     'would start a new thread; use --reply ACCOUNT:UID[:FOLDER] (or a parent '
                     '.eml), or --new-thread if intended')

    self_addr = from_ or (accounts[default_reply_acct].get('from', '')
                          if default_reply_acct and default_reply_acct in accounts else '')

    # Resolve recipients
    to_list = parse_address_list(args.to) or parse_address_list(file_headers.get('to'))
    if not to_list and parent:
        to_list = resolve_reply_to(parent, self_from=self_addr)

    if not to_list:
        sys.exit('error: recipient (--to or "To:" in file) is required')

    cc_list = parse_address_list(args.cc) or parse_address_list(file_headers.get('cc'))
    explicit_cc_count = len(cc_list)
    hdr_reply_all = str(file_headers.get('reply-all', '')).strip().lower()
    reply_all_disabled = args.reply_sender or hdr_reply_all in ('false', 'no', '0')
    if parent and not reply_all_disabled:
        cc_list = merge_reply_all_cc(to_list, cc_list, parent['all_recipients'], self_from=self_addr)
    auto_cc_count = max(0, len(cc_list) - explicit_cc_count)

    bcc_list = parse_address_list(args.bcc) or parse_address_list(file_headers.get('bcc'))

    subject = args.subject or file_headers.get('subject') or (parent['subject'] if parent else None)
    if not subject:
        sys.exit('error: subject (--subject or "Subject:" in file) is required')

    # Threading headers
    quote_md = None
    if parent:
        in_reply_to = args.in_reply_to or file_headers.get('in-reply-to') or parent['message_id']
        references = args.references or file_headers.get('references') or parent['references']
        # Automatically append quoted parent message if not already quoted
        already_quoted = (re.search(r'<blockquote|gmail_quote', md_body, re.IGNORECASE) if is_html
                          else re.search(r'(^|\n)>\s+', md_body))
        if not args.no_quote and parent['body'] and not already_quoted:
            quote_intro = format_reply_quote_header(str(parent['from']), str(parent['date']))
            quoted_lines = '\n'.join(f"> {line}" for line in str(parent['body']).splitlines())
            quote_md = f"{quote_intro}\n\n{quoted_lines}\n"
    else:
        in_reply_to = args.in_reply_to or file_headers.get('in-reply-to')
        references = args.references or file_headers.get('references')
        if in_reply_to and not references:
            # A lone In-Reply-To makes Thunderbird & co. show a new thread.
            sys.exit('error: --in-reply-to without --references breaks threading in '
                     'non-Gmail clients; use --reply ACCOUNT:UID[:FOLDER] (or a parent '
                     '.eml) so the full References chain is built automatically')

    # Resolve attachments
    attach_files = list(args.attach)
    file_att = file_headers.get('attach') or file_headers.get('attachment') or file_headers.get('attachments')
    if file_att:
        attach_files.extend(to_list_helper(file_att))

    # Resolve account config
    account_name, account = resolve_account(accounts, account_key, from_)
    if not args.save_draft and not args.dry_run and 'outgoing' not in account:
        sys.exit(f'error: account "{account_name}" has no outgoing SMTP configured in {ACCOUNTS_CONF}')

    # Filter own email from cc_list if reply-all
    if parent and account.get('from'):
        _, my_email = email.utils.parseaddr(account['from'])
        if my_email:
            cc_list = [c for c in cc_list if my_email.lower() not in c.lower()]

    effective_from = from_ or account.get('from', '')
    safety_issues = check_send_safety(
        to_list, auto_cc_count, md_body, attach_files,
        self_from=effective_from, is_html=is_html,
        allow_self=args.allow_self, no_attach_check=args.no_attach_check,
        confirm_many=args.confirm_many_recipients,
    )
    if safety_issues:
        if args.dry_run or args.save_draft:
            for issue in safety_issues:
                print(f'warning: {issue}', file=sys.stderr)
        else:
            sys.exit('safety error: ' + '; '.join(safety_issues))

    # Build multipart/alternative (plain + HTML) message
    msg = build_message(account, from_, to_list, cc_list, bcc_list, subject,
                        md_body, attach_files, in_reply_to, references,
                        is_html=is_html, quote_md=quote_md)

    if args.dry_run:
        sys.stdout.buffer.write(msg.as_bytes())
        return

    if args.save_draft:
        drafts = save_to_drafts(account, msg)
        print(f'saved draft to {drafts} via [{account_name}]')
        return

    scheme, user, _, host, port = split_smtp(account['outgoing'])
    password = smtp_password(account)
    smtp = connect_smtp(host, port, scheme)
    with smtp:
        smtp.login(user, password)
        smtp.send_message(msg)

    print(f'sent via [{account_name}] to {to_list}' + (f' cc {cc_list}' if cc_list else ''))
    if not args.no_save_sent and 'gmail.com' not in host:
        save_to_sent(account, msg)


if __name__ == '__main__':
    main()
