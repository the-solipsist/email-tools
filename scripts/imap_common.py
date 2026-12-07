"""Shared IMAP helpers for imap_search.py, imap_delete.py and read_mail.py.

Everything here addresses messages by UID (stable across sessions while the
folder's UIDVALIDITY is unchanged), never by sequence number.

On Gmail (X-GM-EXT-1) plain-word filters are pushed to the server as a single
X-GM-RAW query sent as a UTF-8 literal, so non-ASCII terms work too; regex
filters are still applied client-side to the headers we fetch.

Threads are resolved by Gmail's X-GM-THRID, RFC 5256 UID THREAD=REFERENCES when
the server advertises it, or a Message-ID/References walk as a fallback; see
fetch_thread() and search().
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
from typing import Any

import config_loader

imaplib._MAXLINE = 40_000_000  # type: ignore

DATE_FMT = '%d-%b-%Y'
HEADER_FIELDS = 'SUBJECT FROM TO CC DATE MESSAGE-ID'
# Threading headers are fetched only when a search filter or thread walk needs them.
THREAD_HEADER_FIELDS = HEADER_FIELDS + ' IN-REPLY-TO REFERENCES'
# Bytes of each message fetched for client-side --body regex matching; text
# parts come first in practically all mail, attachments after.
BODY_PEEK_BYTES = 512 * 1024
# Safety valves for client-side thread reconstruction on servers without
# X-GM-THRID or the RFC 5256 THREAD extension.
MAX_THREAD_SEARCHES = 500
MAX_THREAD_MESSAGES = 2000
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


def bare_message_id(value):
    """'<abc@x>' -> 'abc@x' (accepts already-bare values too)."""
    return str(value).strip().strip('<>').strip()


def _quoted(value):
    """Quote a header-search value for an IMAP SEARCH criterion."""
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'


def _header_criteria(header, value):
    if not value:
        return []
    return ['HEADER', header, _quoted(f'<{bare_message_id(value)}>')]


def build_search(gmail, subject=None, from_=None, body=None, message_id=None,
                 since=None, until=None, query=None, to=None, cc=None,
                 in_reply_to=None, references=None):
    """Return (criteria, literal, body_on_server) for a UID SEARCH.

    `literal` (bytes or None) is an X-GM-RAW query to send as a UTF-8 literal.
    `body_on_server` is True when the server already enforced the body filter,
    so no client-side body check is needed.

    `query` is a full Gmail search string (from:, has:attachment, larger:10M,
    label:, list:, OR, after:, ...) passed to the server verbatim via X-GM-RAW;
    it is Gmail-only and is ignored for other servers.

    Message-ID filters are exact: Message-ID uses rfc822msgid: on Gmail and
    HEADER elsewhere. In-Reply-To/References use HEADER on standard servers;
    search() resolves them through Gmail's X-GM-THRID because Gmail does not
    index HEADER References.
    """
    criteria = []
    buf = dt.timedelta(days=2)  # Date header vs. INTERNALDATE / timezone slack
    if since:
        criteria += ['SINCE', (since - buf).strftime(DATE_FMT)]
    if until:
        criteria += ['BEFORE', (until + dt.timedelta(days=1) + buf).strftime(DATE_FMT)]

    thread_criteria = (_header_criteria('In-Reply-To', in_reply_to)
                       + _header_criteria('References', references))

    if gmail:
        raw = []
        if query and query.strip():
            raw.append(query.strip())
        if is_plain(subject):
            raw.append(f'subject:"{subject}"')
        if is_plain(from_):
            raw.append(f'from:"{from_}"')
        if is_plain(to):
            raw.append(f'to:"{to}"')
        if is_plain(cc):
            raw.append(f'cc:"{cc}"')
        body_on_server = is_plain(body)
        if body_on_server:
            raw.append(f'"{body}"')
        if message_id:
            raw.append(f'rfc822msgid:{bare_message_id(message_id)}')
        if raw:
            return criteria + ['X-GM-RAW'], ' '.join(raw).encode('utf-8'), body_on_server
        return criteria, None, False

    if is_plain(subject, ascii_only=True):
        criteria += ['SUBJECT', f'"{subject}"']
    if is_plain(from_, ascii_only=True):
        criteria += ['FROM', f'"{from_}"']
    if is_plain(to, ascii_only=True):
        criteria += ['TO', f'"{to}"']
    if is_plain(cc, ascii_only=True):
        criteria += ['CC', f'"{cc}"']
    if is_plain(body, ascii_only=True):
        criteria += ['TEXT', f'"{body}"']
    if message_id:
        criteria += _header_criteria('Message-ID', message_id)
    criteria += thread_criteria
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


def fetch_headers(imap, uids, fields=HEADER_FIELDS):
    """Return [(uid, EmailMessage)] with the requested headers, in UID order."""
    out = []
    for chunk in chunks(uids, 200):
        typ, data = imap.uid('FETCH', ','.join(chunk),
                             f'(UID BODY.PEEK[HEADER.FIELDS ({fields})])')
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


def message_timestamp(msg):
    """Unix timestamp from the Date header (0.0 when unparsable), for ordering."""
    parsed = message_datetime(msg, dt.timezone.utc)
    return parsed.timestamp() if parsed is not None else 0.0


def message_ids_in(value):
    """Message-IDs contained in a Message-ID/References/In-Reply-To value.

    Angle brackets are optional in the wild, so a bare whitespace-separated
    header is accepted too. Returned bare (no <>) and in header order.
    """
    text = decode(value)
    ids = re.findall(r'<[^<>]+>', text)
    if ids:
        return [i[1:-1].strip() for i in ids]
    return [t for t in text.split() if t]


def message_id_in(value, wanted):
    """True when `wanted` is one of the Message-IDs in a header value."""
    wanted = bare_message_id(wanted).lower()
    return any(bare_message_id(i).lower() == wanted for i in message_ids_in(value))


def header_matches(msg, subject=None, from_=None, message_id=None,
                   since=None, until=None, tz=dt.timezone.utc,
                   to=None, cc=None, in_reply_to=None, references=None):
    if subject and not re.search(subject, decode(msg['Subject']), re.I):
        return False
    if from_ and not re.search(from_, decode(msg['From']), re.I):
        return False
    if to and not re.search(to, decode(msg['To']), re.I):
        return False
    if cc and not re.search(cc, decode(msg['Cc']), re.I):
        return False
    if message_id and not message_id_in(msg['Message-ID'], message_id):
        return False
    if in_reply_to and not message_id_in(msg['In-Reply-To'], in_reply_to):
        return False
    if references and not message_id_in(msg['References'], references):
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


def gmail_thread_uids_for_message_id(imap, message_id, folder=None):
    """UIDs in `folder` whose Gmail thread contains the given Message-ID.

    The anchor is resolved in [Gmail]/All Mail (so an archived thread root
    still works), then the thread is fetched back in `folder` (the currently
    selected folder when None).
    """
    criteria, literal, _ = build_search(True, message_id=message_id)
    all_folder = find_special_folder(imap, '\\All', '[Gmail]/All Mail')
    if folder is not None:
        select(imap, all_folder, readonly=True)
    anchors = uid_search(imap, criteria, literal)
    thrids = []
    for uid in anchors:
        thrid = gmail_thread_id(imap, uid)
        if thrid and thrid not in thrids:
            thrids.append(thrid)
    if folder is not None:
        select(imap, folder, readonly=True)
    uids = []
    for thrid in thrids:
        uids.extend(uid_search(imap, ['X-GM-THRID', thrid]))
    return list(dict.fromkeys(uids))


def search(imap, subject=None, from_=None, body=None, message_id=None,
           since=None, until=None, tz=dt.timezone.utc, limit=None, query=None,
           to=None, cc=None, in_reply_to=None, references=None, folder=None):
    """Search the selected folder; return [(uid, header EmailMessage)]."""
    gmail = is_gmail(imap)
    criteria, literal, body_on_server = build_search(
        gmail, subject, from_, body, message_id, since, until, query,
        to=to, cc=cc, in_reply_to=in_reply_to, references=references)
    anchor = references or in_reply_to
    if gmail and anchor:
        # Gmail cannot search References via IMAP HEADER; resolve the anchor's
        # Gmail thread and intersect it with any server-side filters.
        uids = gmail_thread_uids_for_message_id(imap, anchor, folder)
        if criteria or literal is not None:
            server_uids = set(uid_search(imap, criteria, literal))
            uids = [u for u in uids if u in server_uids]
    else:
        uids = uid_search(imap, criteria, literal)
    if body and not body_on_server and len(uids) > SLOW_SCAN_WARN:
        print(f'note: --body regex is checked client-side over up to {len(uids)} messages; '
              'narrow with --since/--from/--subject or use plain words for a server-side search',
              file=sys.stderr)
    fields = THREAD_HEADER_FIELDS if (in_reply_to or references) else HEADER_FIELDS
    results = []
    for chunk in chunks(uids, 200):
        hits = [(uid, msg) for uid, msg in fetch_headers(imap, chunk, fields)
                if header_matches(msg, subject, from_, message_id, since, until, tz,
                                  to=to, cc=cc, in_reply_to=in_reply_to,
                                  references=references)]
        if body and not body_on_server and hits:
            bodies = fetch_partial(imap, [uid for uid, _ in hits])
            hits = [(uid, msg) for uid, msg in hits
                    if uid in bodies and body_matches(bodies[uid], body)]
        results.extend(hits)
        if limit and len(results) >= limit:
            return results[:limit]
    return results


# --- threads -----------------------------------------------------------------

def gmail_thread_id(imap, uid):
    """X-GM-THRID of a message in the currently selected folder, or None."""
    try:
        typ, data = imap.uid('FETCH', str(uid), '(X-GM-THRID)')
    except Exception:
        return None
    if typ != 'OK':
        return None
    parts = []
    for item in data or []:
        if isinstance(item, bytes):
            parts.append(item)
        elif isinstance(item, tuple) and item:
            parts.append(item[0])
    m = re.search(rb'X-GM-THRID\s+(\d+)', b' '.join(parts))
    return m.group(1).decode() if m else None


def parse_thread_response(text):
    """Parse an RFC 5256 THREAD response into nested lists of UIDs.

    e.g. '(2)(3 6 (4 23)(44 7 96))' -> [[2], [3, 6, [4, 23], [44, 7, 96]]]
    """
    tokens = re.findall(r'\(|\)|\d+', text)
    pos = 0

    def parse_list() -> list[Any]:
        nonlocal pos
        if pos >= len(tokens) or tokens[pos] != '(':
            raise ValueError('malformed THREAD response')
        pos += 1
        out: list[Any] = []
        while pos < len(tokens) and tokens[pos] != ')':
            if tokens[pos] == '(':
                out.append(parse_list())
            else:
                out.append(int(tokens[pos]))
                pos += 1
        if pos >= len(tokens):
            raise ValueError('unbalanced THREAD response')
        pos += 1
        return out

    threads: list[Any] = []
    while pos < len(tokens):
        if tokens[pos] == '(':
            threads.append(parse_list())
        else:
            pos += 1
    return threads


def _flatten_thread(thread):
    out = []
    for item in thread:
        if isinstance(item, list):
            out.extend(_flatten_thread(item))
        else:
            out.append(str(item))
    return out


def _server_thread_uids(imap, uid):
    """UIDs of the RFC 5256 THREAD=REFERENCES thread containing `uid`, or None."""
    caps = capabilities(imap)
    if 'THREAD=REFERENCES' not in caps and 'THREAD=REFS' not in caps:
        return None
    try:
        # UID THREAD so the response contains UIDs, not sequence numbers.
        typ, data = imap.uid('THREAD', 'REFERENCES', 'US-ASCII', 'ALL')
        if typ != 'OK' or not data or not data[0]:
            return None
        raw = data[0]
        if isinstance(raw, tuple):
            raw = raw[0]
        text = raw.decode('ascii', errors='replace') if isinstance(raw, bytes) else str(raw)
        for thread in parse_thread_response(text):
            uids = _flatten_thread(thread)
            if str(uid) in uids:
                return uids
    except Exception:
        return None
    return None


def _find_uids_by_message_id(imap, message_id):
    return uid_search(imap, _header_criteria('Message-ID', message_id))


def _thread_closure(imap, seeds):
    """Expand seed messages to a full thread by walking Message-ID links.

    Used on standard IMAP servers without THREAD=REFERENCES. Each known
    Message-ID is looked up once (as the message itself, as a References entry,
    and as an In-Reply-To entry), so ancestors and descendants are found in
    both directions. Scope is the currently selected folder.
    """
    by_uid = {uid: msg for uid, msg in seeds}
    seen_ids: set[str] = set()
    pending: list[str] = []

    def enqueue(msg):
        ids = (message_ids_in(msg['Message-ID'])
               + message_ids_in(msg['References'])
               + message_ids_in(msg['In-Reply-To']))
        for mid in ids:
            key = bare_message_id(mid).lower()
            if key and key not in seen_ids:
                seen_ids.add(key)
                pending.append(mid)

    for _uid, msg in seeds:
        enqueue(msg)

    searches = 0
    while pending:
        mid = pending.pop(0)
        searches += 1
        if searches > MAX_THREAD_SEARCHES or len(by_uid) > MAX_THREAD_MESSAGES:
            print(f'warning: thread expansion stopped after {searches} searches '
                  f'and {len(by_uid)} messages; narrow with --folder', file=sys.stderr)
            break
        q = _quoted(f'<{bare_message_id(mid)}>')
        criteria = ('OR', 'HEADER', 'Message-ID', q,
                    'OR', 'HEADER', 'References', q,
                    'HEADER', 'In-Reply-To', q)
        new_uids = [u for u in uid_search(imap, criteria) if u not in by_uid]
        if not new_uids:
            continue
        for uid, msg in fetch_headers(imap, new_uids, THREAD_HEADER_FIELDS):
            by_uid[uid] = msg
            enqueue(msg)
    return list(by_uid.items())


def fetch_thread(imap, folder, uid=None, message_id=None):
    """Return (label, folder_used, [(uid, header EmailMessage)]) oldest first.

    On Gmail the whole conversation is fetched from [Gmail]/All Mail in one
    round-trip via X-GM-THRID. On standard IMAP, the RFC 5256 THREAD extension
    is used when advertised, with a Message-ID/References walk as fallback.
    `folder` is the folder the caller already selected; Gmail ignores it.
    """
    if is_gmail(imap):
        all_folder = find_special_folder(imap, '\\All', '[Gmail]/All Mail')
        # The caller's UID is folder-relative, so read the thread id before
        # switching to All Mail (where UIDs differ).
        thrid = gmail_thread_id(imap, uid) if uid is not None else None
        select(imap, all_folder, readonly=True)
        if thrid:
            uids = uid_search(imap, ['X-GM-THRID', thrid])
            pairs = fetch_headers(imap, uids, THREAD_HEADER_FIELDS)
            return f'X-GM-THRID {thrid}', all_folder, _sort_thread(pairs)

        # Starting from a Message-ID: resolve it in All Mail, then use its
        # thread id as above. The caller's folder-relative UID (if any) is
        # meaningless after the switch.
        uid = None
        if message_id:
            criteria, literal, _ = build_search(True, message_id=message_id)
            found = uid_search(imap, criteria, literal)
            uid = found[0] if found else None
            if uid:
                thrid = gmail_thread_id(imap, uid)
                if thrid:
                    uids = uid_search(imap, ['X-GM-THRID', thrid])
                    pairs = fetch_headers(imap, uids, THREAD_HEADER_FIELDS)
                    return f'X-GM-THRID {thrid}', all_folder, _sort_thread(pairs)
        # X-GM-THRID unavailable (unusual): fall back to walking links.
        if uid is None:
            return None, all_folder, []
        seeds = fetch_headers(imap, [str(uid)], THREAD_HEADER_FIELDS)
        if not seeds:
            return None, all_folder, []
        return ('Message-ID/References', all_folder,
                _sort_thread(_thread_closure(imap, seeds)))

    usefolder = folder
    if uid is None and message_id:
        found = _find_uids_by_message_id(imap, message_id)
        if not found:
            return None, usefolder, []
        uid = found[0]
    if uid is None:
        return None, usefolder, []

    seeds = fetch_headers(imap, [str(uid)], THREAD_HEADER_FIELDS)
    if not seeds:
        return None, usefolder, []

    server_uids = _server_thread_uids(imap, uid)
    if server_uids:
        pairs = fetch_headers(imap, server_uids, THREAD_HEADER_FIELDS)
        return 'THREAD=REFERENCES', usefolder, _sort_thread(pairs)
    return ('Message-ID/References', usefolder,
            _sort_thread(_thread_closure(imap, seeds)))


def _sort_thread(pairs):
    def key(pair):
        uid, msg = pair
        return (message_timestamp(msg), int(uid) if str(uid).isdigit() else 0)
    return sorted(pairs, key=key)
