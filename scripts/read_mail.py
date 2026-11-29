#!/usr/bin/env python3
"""Read and display email messages cleanly (.eml file or directly from IMAP).

AI agents: Use this script to inspect email contents instead of writing custom
Python parsing scripts or MIME handlers.

Usage:
    # Read a local .eml file:
    python3 scripts/read_mail.py /path/to/message.eml

    # Read as JSON (structured metadata + body text):
    python3 scripts/read_mail.py /path/to/message.eml --json

    # Fetch and read directly from an IMAP account by UID or Message-ID:
    python3 scripts/read_mail.py personal 12345
    python3 scripts/read_mail.py work "<abc@mail.gmail.com>"
    python3 scripts/read_mail.py work 42 --folder INBOX

    # Read an entire Gmail thread chronologically:
    python3 scripts/read_mail.py work "<abc@mail.gmail.com>" --thread

    # Extract attachments:
    python3 scripts/read_mail.py /path/to/message.eml --extract-attach /tmp/attachments/

    # Show raw HTML body:
    python3 scripts/read_mail.py /path/to/message.eml --html
"""
import argparse
import email
import html
import json
import os
import re
import subprocess
import sys
from email import policy

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import imap_common


def html_to_text(html_str):
    """Convert HTML email body to clean readable Markdown/plaintext via pandoc."""
    if not html_str:
        return ''
    try:
        proc = subprocess.run(
            ['pandoc', '-f', 'html', '-t', 'markdown', '--wrap=none'],
            input=html_str, capture_output=True, text=True, timeout=10
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass

    # Basic fallback stripping tags if pandoc fails
    clean = re.sub(r'(?is)<(script|style).*?>.*?(</\1>)', '', html_str)
    clean = re.sub(r'(?i)<br\s*/?>', '\n', clean)
    clean = re.sub(r'(?i)</p>', '\n\n', clean)
    clean = re.sub(r'<[^>]+>', '', clean)
    return html.unescape(clean).strip()


def parse_message_parts(msg):
    """Extract plain text, HTML, and attachment information from an EmailMessage."""
    text_body = ''
    html_body = ''
    attachments = []

    for part in msg.walk():
        content_type = part.get_content_type()
        disposition = str(part.get_content_disposition() or '')
        filename = part.get_filename()

        if disposition == 'attachment' or filename:
            payload = part.get_payload(decode=True)
            size = len(payload) if payload else 0
            attachments.append({
                'filename': filename or 'unnamed_attachment',
                'content_type': content_type,
                'size': size,
                'part': part
            })
            continue

        if content_type == 'text/plain' and not text_body:
            try:
                payload = part.get_payload(decode=True)
                charset = part.get_content_charset() or 'utf-8'
                text_body = payload.decode(charset, errors='replace')
            except Exception:
                text_body = str(part.get_content())
        elif content_type == 'text/html' and not html_body:
            try:
                payload = part.get_payload(decode=True)
                charset = part.get_content_charset() or 'utf-8'
                html_body = payload.decode(charset, errors='replace')
            except Exception:
                html_body = str(part.get_content())

    # If no text/plain part was found, synthesize from HTML
    rendered_body = text_body if text_body else html_to_text(html_body)

    return {
        'text': text_body,
        'html': html_body,
        'rendered': rendered_body,
        'attachments': attachments
    }


def default_folder(imap):
    """Default folder to read from: All Mail on Gmail, INBOX otherwise."""
    if imap_common.is_gmail(imap):
        return imap_common.find_special_folder(imap, '\\All', '[Gmail]/All Mail')
    return 'INBOX'


def resolve_uid(imap, ident, folder):
    """Accept either a numeric UID or a Message-ID and return the matching UID."""
    s = str(ident).strip()
    if s.isdigit():
        return s
    hits = imap_common.search(imap, message_id=s, limit=1)
    if not hits:
        sys.exit(f'error: no message with Message-ID {s} in {folder}')
    return hits[0][0]


def fetch_thread_uids(imap, uid):
    """Return all UIDs in the same Gmail thread as `uid` (falls back to [uid])."""
    if not imap_common.is_gmail(imap):
        print('warning: --thread requires Gmail (X-GM-THRID); showing single message',
              file=sys.stderr)
        return [uid]
    typ, data = imap.uid('FETCH', str(uid), '(X-GM-THRID)')
    if typ != 'OK' or not data:
        return [uid]
    thrid = None
    for item in data:
        blob = item[0] if isinstance(item, tuple) else item
        if isinstance(blob, bytes):
            m = re.search(rb'X-GM-THRID\s+(\d+)', blob)
            if m:
                thrid = m.group(1).decode()
                break
    if not thrid:
        return [uid]
    typ, sdata = imap.uid('SEARCH', None, 'X-GM-THRID', thrid)
    if typ != 'OK' or not sdata or not sdata[0]:
        return [uid]
    return [u.decode() for u in sdata[0].split()]


def fetch_from_imap(account_name, ident, folder=None, thread=False):
    _key, account = imap_common.resolve_account(account_name)
    imap = imap_common.connect(account)
    try:
        folder = folder or default_folder(imap)
        imap_common.select(imap, folder, readonly=True)
        uid = resolve_uid(imap, ident, folder)
        if not thread:
            raw = imap_common.fetch_raw(imap, uid)
            if raw is None:
                sys.exit(f'error: no message with UID {uid} in {folder}')
            return [(uid, raw)]
        uids = fetch_thread_uids(imap, uid)
        out = []
        for u in uids:
            raw = imap_common.fetch_raw(imap, u)
            if raw is not None:
                out.append((u, raw))
        if not out:
            sys.exit(f'error: no messages fetched for thread of UID {uid} in {folder}')
        return out
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def format_message_dict(msg, parts, include_html=False, uid=None):
    headers = {
        'Subject': str(msg.get('Subject', '')),
        'From': str(msg.get('From', '')),
        'To': str(msg.get('To', '')),
        'Cc': str(msg.get('Cc', '')),
        'Date': str(msg.get('Date', '')),
        'Message-ID': str(msg.get('Message-ID', '')),
        'In-Reply-To': str(msg.get('In-Reply-To', '')),
        'References': str(msg.get('References', '')),
    }
    data = {
        'headers': headers,
        'body': parts['rendered'],
        'has_html': bool(parts['html']),
        'attachments': [{'filename': a['filename'], 'content_type': a['content_type'], 'size': a['size']}
                        for a in parts['attachments']],
    }
    if uid is not None:
        data['uid'] = uid
    if include_html:
        data['html_body'] = parts['html']
    return data


def print_message_text(headers, parts, show_html=False):
    print(f"Subject:    {headers['Subject']}")
    print(f"From:       {headers['From']}")
    print(f"To:         {headers['To']}")
    if headers['Cc']:
        print(f"Cc:         {headers['Cc']}")
    print(f"Date:       {headers['Date']}")
    if headers['Message-ID']:
        print(f"Message-ID: {headers['Message-ID']}")
    if parts['attachments']:
        att_str = ', '.join(f"{a['filename']} ({a['size']} bytes)" for a in parts['attachments'])
        print(f"Attachments: {att_str}")

    print('\n' + '=' * 70 + '\n')
    if show_html and parts['html']:
        print(parts['html'])
    else:
        print(parts['rendered'])


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('target', help='path to .eml file, OR account name (if fetching from IMAP)')
    ap.add_argument('num', nargs='?', metavar='uid_or_msgid',
                    help='message UID or <Message-ID> (when target is an account)')
    ap.add_argument('--folder', default=None,
                    help='IMAP folder to fetch from (default: All Mail on Gmail, INBOX otherwise)')
    ap.add_argument('--thread', action='store_true',
                    help='fetch and display the entire Gmail thread chronologically')
    ap.add_argument('--json', action='store_true', help='output structured JSON')
    ap.add_argument('--html', action='store_true', help='print raw HTML body instead of rendered text')
    ap.add_argument('--raw', action='store_true', help='print raw RFC 822 message bytes')
    ap.add_argument('--extract-attach', metavar='DIR', help='extract attachments to directory')
    args = ap.parse_args()

    fetched = []
    if os.path.isfile(args.target):
        if args.thread:
            sys.exit('error: --thread requires a live IMAP account')
        with open(args.target, 'rb') as fh:
            fetched = [(None, fh.read())]
    elif args.num:
        fetched = fetch_from_imap(args.target, args.num, args.folder, thread=args.thread)
    else:
        sys.exit(f'error: "{args.target}" is not a file, and no IMAP UID or Message-ID was provided.')

    if args.raw:
        for _u, raw_bytes in fetched:
            sys.stdout.buffer.write(raw_bytes)
        return

    parsed = []
    for uid, raw_bytes in fetched:
        msg = email.message_from_bytes(raw_bytes, policy=policy.default)
        parts = parse_message_parts(msg)
        parsed.append((uid, msg, parts))

    if args.thread and len(parsed) > 1:
        import datetime as dt
        epoch = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
        parsed.sort(key=lambda t: imap_common.message_datetime(t[1], dt.timezone.utc) or epoch)

    if args.extract_attach:
        os.makedirs(args.extract_attach, exist_ok=True)
        for _uid, _msg, parts in parsed:
            for att in parts['attachments']:
                part = att['part']
                payload = getattr(part, 'get_payload')(decode=True)
                fname = re.sub(r'[^A-Za-z0-9._-]+', '_', str(att['filename']))
                if payload:
                    out_path = os.path.join(args.extract_attach, fname)
                    with open(out_path, 'wb') as fh:
                        fh.write(payload)
                    print(f'Extracted: {out_path} ({att["size"]} bytes)', file=sys.stderr)

    if args.json:
        if args.thread:
            items = [format_message_dict(m, p, include_html=args.html, uid=u) for u, m, p in parsed]
            print(json.dumps(items, indent=2, ensure_ascii=False))
        else:
            u, m, p = parsed[0]
            print(json.dumps(format_message_dict(m, p, include_html=args.html), indent=2, ensure_ascii=False))
        return

    for idx, (uid, msg, parts) in enumerate(parsed, 1):
        if args.thread:
            if idx > 1:
                print('\n' + '#' * 70 + '\n')
            print(f'--- Message {idx}/{len(parsed)} (UID {uid}) ---')
        info = format_message_dict(msg, parts)
        print_message_text(info['headers'], parts, show_html=args.html)


if __name__ == '__main__':
    main()
