"""Shared IMAP helpers for imap_search.py, imap_delete.py and read_mail.py.

Everything here addresses messages by UID (stable across sessions while the
folder's UIDVALIDITY is unchanged), never by sequence number.

On Gmail (X-GM-EXT-1) plain-word filters are pushed to the server as a single
X-GM-RAW query sent as a UTF-8 literal, so non-ASCII terms work too; regex
filters are still applied client-side to the headers we fetch.
"""
import datetime as dt
import email
import imaplib
import json
import re
import ssl
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Iterator
from email import policy
from email.utils import parsedate_to_datetime

import config_loader

imaplib._MAXLINE = 40_000_000  # type: ignore

DATE_FMT = '%d-%b-%Y'
HEADER_FIELDS = 'SUBJECT FROM TO CC DATE MESSAGE-ID'
# Bytes of each message fetched for client-side --body regex matching; text
# parts come first in practically all mail, attachments after.
BODY_PEEK_BYTES = 512 * 1024
_UID_RE = re.compile(rb'UID (\d+)')
# A filter is "plain" (safe to send to the server as words) if it has no regex
# syntax; '.' is allowed since it is almost always a literal dot (domains).
_REGEX_CHARS = set('\\^$|?*+()[]{}"')
_ASCII_PLAIN_RE = re.compile(r"^[A-Za-z0-9 .@+_'-]+$")
# Above this many candidates, a client-side --body scan gets a warning.
SLOW_SCAN_WARN = 500


# --- accounts & connection -------------------------------------------------

def resolve_account(name):
    """Return (key, account dict) for an account name/alias, or exit."""
    path = config_loader.get_accounts_conf_path()
    accounts = config_loader.parse_accounts(path)
    key = config_loader.resolve_account_key(name, accounts)
    if key is None:
        avail = ', '.join(accounts.keys())
        sys.exit(f'error: no unique account in {path} matches {name!r} (available: {avail})')
    return key, accounts[key]


def split_source(source):
    scheme, _, rest = source.partition('://')
    hostpart = rest
    query = {}
    if '?' in rest:
        hostpart, _, qs = rest.partition('?')
        query = dict(urllib.parse.parse_qsl(qs))
    userinfo, _, hostport = hostpart.rpartition('@')
    user = None
    password = None
    if userinfo:
        user, _, pw = userinfo.partition(':')
        user = urllib.parse.unquote(user)
        password = urllib.parse.unquote(pw) if pw else None
    host, _, port = hostport.partition(':')
    port = int(port) if port else 993
    return scheme, user, password, host, port, query


def run_cred_cmd(cmd):
    out = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f'error: source-cred-cmd failed: {out.stderr.strip()}')
    return out.stdout.strip()


def oauth_access_token(account):
    cmd = account.get('source-cred-cmd')
    if not cmd:
        sys.exit('error: oauth account has no source-cred-cmd')
    refresh = run_cred_cmd(cmd)
    _scheme, user, _pw, _host, _port, query = split_source(account['source'])
    data = urllib.parse.urlencode({
        'grant_type': 'refresh_token',
        'client_id': query['client_id'],
        'client_secret': query['client_secret'],
        'refresh_token': refresh,
    }).encode()
    req = urllib.request.Request(query['token_endpoint'], data=data)
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.load(resp)
    return user, body['access_token']


def connect(account):
    source = account.get('source', '')
    if not source.startswith('imap'):
        sys.exit(f'error: account source is not IMAP: {source.split("://")[0]}')
    scheme, user, password, host, port, _ = split_source(source)
    imap = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context())
    if 'oauth' in scheme:
        user, access = oauth_access_token(account)
        imap.authenticate('XOAUTH2', lambda _: (
            f'user={user}\x01auth=Bearer {access}\x01\x01').encode())
    else:
        if not password:
            cmd = account.get('source-cred-cmd')
            if not cmd:
                sys.exit(f'error: no password in source for {user}')
            password = run_cred_cmd(cmd)
        if not user or not password:
            sys.exit('error: missing username or password for IMAP login')
        imap.login(user, password)
    return imap


def capabilities(imap):
    """Post-authentication capability set (imaplib only records pre-auth ones)."""
    caps = getattr(imap, '_post_auth_caps', None)
    if caps is None:
        typ, data = imap.capability()
        caps = set(data[0].decode().upper().split()) if typ == 'OK' and data else set()
        imap._post_auth_caps = caps
    return caps


def is_gmail(imap):
    return 'X-GM-EXT-1' in capabilities(imap)


# --- folders -----------------------------------------------------------------

def quote_mailbox(name):
    return '"' + name.replace('\\', '\\\\').replace('"', '\\"') + '"'


def select(imap, folder, readonly=True):
    """SELECT/EXAMINE a folder and return its UIDVALIDITY (str), or exit."""
    typ, _ = imap.select(quote_mailbox(folder), readonly=readonly)
    if typ != 'OK':
        sys.exit(f'error: could not select folder {folder!r}')
    _, data = imap.response('UIDVALIDITY')
    return data[0].decode() if data and data[0] else None


_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\) (?P<delim>"[^"]*"|NIL) (?P<name>.+)$')


def list_folders(imap):
    """Return [(name, set_of_flags)] for every folder."""
    typ, data = imap.list()
    out = []
    for raw in data or []:
        if not isinstance(raw, bytes):
            continue
        m = _LIST_RE.match(raw.decode('utf-8', errors='replace'))
        if not m:
            continue
        name = m.group('name')
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"').replace('\\\\', '\\')
        out.append((name, {f.lower() for f in m.group('flags').split()}))
    return out


def find_special_folder(imap, flag, default=None):
    """Folder carrying a special-use flag such as '\\Sent', '\\All', '\\Trash'."""
    flag = flag.lower()
    for name, flags in list_folders(imap):
        if flag in flags:
            return name
    return default


def default_folder(imap):
    """Default folder to read/search: All Mail on Gmail, INBOX otherwise."""
    if is_gmail(imap):
        return find_special_folder(imap, '\\All', '[Gmail]/All Mail')
    return 'INBOX'


def gmail_thread_uids(imap, uid, select_all_mail=False):
    """Return all UIDs in the same Gmail thread as `uid`, or [] if unavailable."""
    if not is_gmail(imap):
        return []
    typ, data = imap.uid('FETCH', str(uid), '(X-GM-THRID)')
    if typ != 'OK' or not data:
        return []
    thrid = None
    for item in data:
        blob = item[0] if isinstance(item, tuple) else item
        if isinstance(blob, bytes):
            m = re.search(rb'X-GM-THRID\s+(\d+)', blob)
            if m:
                thrid = m.group(1).decode()
                break
    if not thrid:
        return []
    if select_all_mail:
        select(imap, find_special_folder(imap, '\\All', '[Gmail]/All Mail'), readonly=True)
    typ, sdata = imap.uid('SEARCH', None, 'X-GM-THRID', thrid)
    if typ != 'OK' or not sdata or not sdata[0]:
        return []
    return [u.decode() for u in sdata[0].split()]


def append_message(account, special_flag, flags, raw_bytes, default=None):
    """APPEND raw RFC 5322 bytes to the folder carrying `special_flag`.

    Returns the target folder name, or raises ValueError / RuntimeError on failure.
    """
    import time

    if not account.get('source', '').startswith('imap'):
        raise ValueError('account has no IMAP source')
    imap = connect(account)
    with imap:
        folder = find_special_folder(imap, special_flag, default)
        if not folder:
            raise LookupError(f'no {special_flag} folder found')
        typ, _ = imap.append(
            quote_mailbox(folder), flags,
            imaplib.Time2Internaldate(time.time()), raw_bytes,
        )
        if typ != 'OK':
            raise RuntimeError(f'IMAP APPEND to {folder!r} failed')
    return folder


# --- search ------------------------------------------------------------------

def is_plain(pattern, ascii_only=False):
    if not pattern or not pattern.strip():
        return False
    if ascii_only:
        return bool(_ASCII_PLAIN_RE.match(pattern))
    return not (_REGEX_CHARS & set(pattern))


def build_search(gmail, subject=None, from_=None, body=None, message_id=None,
                 since=None, until=None, query=None):
    """Return (criteria, literal, body_on_server) for a UID SEARCH.

    `literal` (bytes or None) is an X-GM-RAW query to send as a UTF-8 literal.
    `body_on_server` is True when the server already enforced the body filter,
    so no client-side body check is needed.

    `query` is a full Gmail search string (from:, has:attachment, larger:10M,
    label:, list:, OR, after:, ...) passed to the server verbatim via X-GM-RAW;
    it is Gmail-only and is ignored for other servers.
    """
    criteria = []
    buf = dt.timedelta(days=2)  # Date header vs. INTERNALDATE / timezone slack
    if since:
        criteria += ['SINCE', (since - buf).strftime(DATE_FMT)]
    if until:
        criteria += ['BEFORE', (until + dt.timedelta(days=1) + buf).strftime(DATE_FMT)]

    if gmail:
        raw = []
        if query and query.strip():
            raw.append(query.strip())
        if is_plain(subject):
            raw.append(f'subject:"{subject}"')
        if is_plain(from_):
            raw.append(f'from:"{from_}"')
        body_on_server = is_plain(body)
        if body_on_server:
            raw.append(f'"{body}"')
        if message_id:
            raw.append(f'rfc822msgid:{message_id.strip().strip("<>")}')
        if raw:
            return criteria + ['X-GM-RAW'], ' '.join(raw).encode('utf-8'), body_on_server
        return criteria, None, False

    if is_plain(subject, ascii_only=True):
        criteria += ['SUBJECT', f'"{subject}"']
    if is_plain(from_, ascii_only=True):
        criteria += ['FROM', f'"{from_}"']
    if is_plain(body, ascii_only=True):
        criteria += ['TEXT', f'"{body}"']
    if message_id and is_plain(message_id.strip('<>'), ascii_only=True):
        criteria += ['HEADER', 'Message-ID', f'"{message_id.strip("<>")}"']
    return criteria, None, False


def uid_search(imap, criteria, literal=None):
    if literal is not None:
        imap.literal = literal
        typ, data = imap.uid('SEARCH', 'CHARSET', 'UTF-8', *criteria)
    else:
        typ, data = imap.uid('SEARCH', *(criteria or ['ALL']))
    if typ != 'OK':
        sys.exit(f'error: search failed: {data}')
    return [u.decode() for u in (data[0] or b'').split()]


def iter_fetch(data) -> Iterator[tuple[str, bytes]]:
    """Yield (uid, payload_bytes) from an imaplib UID FETCH response."""
    uid: str | None = None
    payload: bytes | None = None
    for item in list(data or []) + [None]:
        if isinstance(item, bytes) and payload is not None and uid is None:
            m = _UID_RE.search(item)  # some servers put UID after the literal
            uid = m.group(1).decode() if m else None
        if isinstance(item, tuple) or item is None or isinstance(item, bytes):
            if payload is not None and uid:
                yield uid, payload
            uid, payload = None, None
        if isinstance(item, tuple):
            m = _UID_RE.search(item[0])
            uid, payload = (m.group(1).decode() if m else None), bytes(item[1])


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fetch_headers(imap, uids):
    """Return [(uid, EmailMessage)] with Subject/From/Date/Message-ID, in UID order."""
    out = []
    for chunk in chunks(uids, 200):
        typ, data = imap.uid('FETCH', ','.join(chunk),
                             f'(UID BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])')
        if typ != 'OK':
            continue
        out.extend((uid, parse(raw)) for uid, raw in iter_fetch(data))
    order = {u: i for i, u in enumerate(uids)}
    out.sort(key=lambda p: order.get(p[0], len(order)))
    return out


def fetch_partial(imap, uids, max_bytes=BODY_PEEK_BYTES):
    """Return {uid: EmailMessage} parsed from the first max_bytes of each message."""
    out = {}
    for chunk in chunks(uids, 50):
        typ, data = imap.uid('FETCH', ','.join(chunk), f'(UID BODY.PEEK[]<0.{max_bytes}>)')
        if typ != 'OK':
            continue
        for uid, raw in iter_fetch(data):
            out[uid] = parse(raw)
    return out


def fetch_raw(imap, uid) -> bytes | None:
    typ, data = imap.uid('FETCH', str(uid), '(UID BODY.PEEK[])')
    if typ != 'OK':
        return None
    for _uid, raw in iter_fetch(data):
        return raw
    return None


# --- matching ----------------------------------------------------------------

def parse(raw):
    return email.message_from_bytes(raw, policy=policy.default)


def decode(value):
    return '' if value is None else str(value)


def message_datetime(msg, tz):
    try:
        parsed = parsedate_to_datetime(decode(msg['Date']))
    except Exception:
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(tz)


def header_matches(msg, subject=None, from_=None, message_id=None,
                   since=None, until=None, tz=dt.timezone.utc):
    if subject and not re.search(subject, decode(msg['Subject']), re.I):
        return False
    if from_ and not re.search(from_, decode(msg['From']), re.I):
        return False
    if message_id and message_id.strip().strip('<>') not in decode(msg['Message-ID']):
        return False
    if since or until:
        parsed = message_datetime(msg, tz)
        if parsed is None:
            return False
        if since and parsed.date() < since:
            return False
        if until and parsed.date() > until:
            return False
    return True


def body_matches(msg, pattern):
    for part in msg.walk():
        if part.get_content_type() not in ('text/plain', 'text/html'):
            continue
        try:
            payload = part.get_payload(decode=True)
        except Exception:
            continue
        if not payload:
            continue
        try:
            text = payload.decode(part.get_content_charset() or 'utf-8', errors='replace')
        except LookupError:
            text = payload.decode('utf-8', errors='replace')
        if re.search(pattern, text, re.I):
            return True
    return False


def search(imap, subject=None, from_=None, body=None, message_id=None,
           since=None, until=None, tz=dt.timezone.utc, limit=None, query=None):
    """Search the selected folder; return [(uid, header EmailMessage)]."""
    criteria, literal, body_on_server = build_search(
        is_gmail(imap), subject, from_, body, message_id, since, until, query)
    uids = uid_search(imap, criteria, literal)
    if body and not body_on_server and len(uids) > SLOW_SCAN_WARN:
        print(f'note: --body regex is checked client-side over up to {len(uids)} messages; '
              'narrow with --since/--from/--subject or use plain words for a server-side search',
              file=sys.stderr)
    results = []
    for chunk in chunks(uids, 200):
        hits = [(uid, msg) for uid, msg in fetch_headers(imap, chunk)
                if header_matches(msg, subject, from_, message_id, since, until, tz)]
        if body and not body_on_server and hits:
            bodies = fetch_partial(imap, [uid for uid, _ in hits])
            hits = [(uid, msg) for uid, msg in hits
                    if uid in bodies and body_matches(bodies[uid], body)]
        results.extend(hits)
        if limit and len(results) >= limit:
            return results[:limit]
    return results
