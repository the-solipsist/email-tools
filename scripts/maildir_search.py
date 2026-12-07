#!/usr/bin/env python3
"""Search offline e-mail stores (.eml files and Maildirs) by header and body patterns.

Covers local Maildirs and .eml archives configured in config.yaml (or any directory
tree of .eml files / Maildirs). No credentials or network required. Read-only.

--message-id, --in-reply-to and --references match exact Message-IDs (angle
brackets optional) in the corresponding headers. --thread MESSAGE_ID_OR_PATH
reconstructs a whole conversation across the store, oldest first.

Usage:
    # By path or alias:
    python3 scripts/maildir_search.py archive --subject "itinerary" --since 2015
    python3 scripts/maildir_search.py work --subject "conference"
    python3 scripts/maildir_search.py personal --body "receipt" --json
    python3 scripts/maildir_search.py ~/.local/share/mail --from "billing"
    python3 scripts/maildir_search.py archive --thread "<root@example.com>"
    python3 scripts/maildir_search.py archive --thread /path/to/message.eml --json
"""
import argparse
import email
import json
import os
import re
import shutil
import sys
from email import policy
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import config_loader
import imap_common as ic

resolve_store = config_loader.resolve_store_path


def is_maildir_path(root):
    """Detect if directory structure looks like a Maildir."""
    for dp, dn, _ in os.walk(root):
        if any(sub in dn for sub in ('cur', 'new')):
            return True
        break
    return False


def iter_messages(root, maildir_mode=None):
    auto_maildir = is_maildir_path(root) if maildir_mode is None else maildir_mode
    for dp, dn, fn in os.walk(root):
        base = os.path.basename(dp)
        if base in ('cur', 'new', 'tmp'):
            for name in fn:
                yield os.path.join(dp, name)
        else:
            for name in fn:
                if name.endswith('.eml'):
                    yield os.path.join(dp, name)
                elif auto_maildir and not name.endswith('.meta') and not name.endswith('.json'):
                    # Some Maildir subdirectories
                    if '/cur/' in dp or '/new/' in dp:
                        yield os.path.join(dp, name)


def load(path):
    try:
        with open(path, 'rb') as fh:
            return email.message_from_binary_file(fh, policy=policy.default)
    except Exception:
        return None


def decode(value):
    return '' if value is None else str(value)


_HEADER_PARSER = BytesHeaderParser(policy=policy.default)
MAX_HEADER_BYTES = 1024 * 1024


def load_headers(path):
    """Parse only the header block of a message file (much faster than full load).

    Thread reconstruction needs just Message-ID/References/In-Reply-To, and
    reading whole multi-MB messages from a large archive is needlessly slow.
    """
    try:
        chunks = []
        size = 0
        with open(path, 'rb') as fh:
            while size < MAX_HEADER_BYTES:
                line = fh.readline()
                if not line or line in (b'\n', b'\r\n'):
                    break
                chunks.append(line)
                size += len(line)
        if not chunks:
            return None
        return _HEADER_PARSER.parsebytes(b''.join(chunks))
    except Exception:
        return None


def extract_text_body(msg):
    """Extract plain text or HTML body from an EmailMessage for body searching."""
    parts = []
    for part in msg.walk():
        if part.get_content_maintype() == 'text':
            try:
                payload = part.get_payload(decode=True)
                charset = part.get_content_charset() or 'utf-8'
                parts.append(payload.decode(charset, errors='replace'))
            except Exception:
                pass
    return '\n'.join(parts)


def match(msg, subject, from_, body, since, until,
          to=None, cc=None, message_id=None, in_reply_to=None, references=None):
    if subject and not re.search(subject, decode(msg['Subject']), re.I):
        return False
    if from_ and not re.search(from_, decode(msg['From']), re.I):
        return False
    if to and not re.search(to, decode(msg['To']), re.I):
        return False
    if cc and not re.search(cc, decode(msg['Cc']), re.I):
        return False
    if message_id and not ic.message_id_in(msg['Message-ID'], message_id):
        return False
    if in_reply_to and not ic.message_id_in(msg['In-Reply-To'], in_reply_to):
        return False
    if references and not ic.message_id_in(msg['References'], references):
        return False
    if body:
        text = extract_text_body(msg)
        if not re.search(body, text, re.I):
            return False
    parsed = None
    try:
        parsed = parsedate_to_datetime(decode(msg['Date']))
    except Exception:
        pass
    d = parsed.date() if parsed else None
    if since and (d is None or d.year < since):
        return False
    if until and (d is None or d.year > until):
        return False
    return True


def collect_thread(root, seed, maildir_mode=None):
    """Return records for the conversation containing `seed`, oldest first.

    Messages are linked when one's References/In-Reply-To names another's
    Message-ID. A connected component is used rather than a walk from the seed,
    so replies that omit the root from a truncated References chain still join
    the thread through any shared ancestor. Duplicate Message-IDs (the same
    message copied into several label folders) are indexed once.
    """
    records: dict[str, dict[str, Any]] = {}
    for path in iter_messages(root, maildir_mode):
        msg = load_headers(path)
        if msg is None:
            continue
        mid = ic.bare_message_id(decode(msg['Message-ID']))
        if not mid:
            continue
        key = mid.lower()
        if key in records:
            continue
        refs = ic.message_ids_in(msg['References'])
        irt = ic.message_ids_in(msg['In-Reply-To'])
        records[key] = {
            'key': key,
            'path': path,
            'date': decode(msg['Date']),
            'from': decode(msg['From']),
            'to': decode(msg['To']),
            'cc': decode(msg['Cc']),
            'subject': decode(msg['Subject']),
            'message_id': decode(msg['Message-ID']).strip(),
            'in_reply_to': decode(msg['In-Reply-To']),
            'references': decode(msg['References']),
            'links': [ic.bare_message_id(x).lower() for x in refs + irt],
            'timestamp': ic.message_timestamp(msg),
        }

    seed_path = os.path.expanduser(seed)
    if os.path.isfile(seed_path):
        seed_msg = load_headers(seed_path)
        seed_key = (ic.bare_message_id(decode(seed_msg['Message-ID'])).lower()
                    if seed_msg is not None else '')
    else:
        seed_key = ic.bare_message_id(seed).lower()
    if not seed_key:
        return []

    # Union-find over every Message-ID seen, including referenced ancestors
    # whose own message is not in the store: that groups two replies sharing an
    # absent root, and lets `--thread <root-id>` work even when the root itself
    # was never archived.
    parent: dict[str, str] = {}

    def ensure(k):
        parent.setdefault(k, k)

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for key in records:
        ensure(key)
    for key, rec in records.items():
        roots = {key}
        for linked in rec['links']:
            if not linked:
                continue
            ensure(linked)
            roots.add(linked)
        first = find(next(iter(roots)))
        for other in roots:
            root_a, root_b = first, find(other)
            if root_a != root_b:
                parent[root_b] = root_a

    if seed_key not in parent:
        return []
    component = find(seed_key)
    thread = [rec for key, rec in records.items() if find(key) == component]
    thread.sort(key=lambda r: (r['timestamp'], r['path']))
    return thread


def _record_item(rec):
    return {
        'path': rec['path'],
        'date': rec['date'],
        'from': rec['from'],
        'to': rec['to'],
        'cc': rec['cc'],
        'subject': rec['subject'],
        'message_id': rec['message_id'],
        'in_reply_to': rec['in_reply_to'],
        'references': rec['references'],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('root', help='directory tree or local store alias (e.g. archive, work, all)')
    ap.add_argument('--subject', help='regex against Subject')
    ap.add_argument('--from', dest='from_', help='regex against From')
    ap.add_argument('--to', help='regex against To')
    ap.add_argument('--cc', help='regex against Cc')
    ap.add_argument('--body', '--text', dest='body', help='regex against body text')
    ap.add_argument('--message-id', '--msgid', dest='message_id',
                    help='exact Message-ID to match (angle brackets optional)')
    ap.add_argument('--in-reply-to', dest='in_reply_to',
                    help='match messages whose In-Reply-To contains this Message-ID')
    ap.add_argument('--references',
                    help='match messages whose References contains this Message-ID')
    ap.add_argument('--thread', metavar='MESSAGE_ID_OR_PATH',
                    help='show the entire conversation containing this Message-ID '
                         'or .eml path, oldest first (other search filters are not allowed)')
    ap.add_argument('--since', type=int, metavar='YEAR',
                    help='only messages from this year onward')
    ap.add_argument('--until', type=int, metavar='YEAR',
                    help='only messages up to this year')
    ap.add_argument('--maildir', action='store_true', default=None,
                    help='force Maildir mode (cur/new/tmp); default is auto-detect')
    ap.add_argument('--dedupe', action='store_true',
                    help='skip duplicate Messages (same Message-ID already seen)')
    ap.add_argument('--copy', help='copy matched files into this directory')
    ap.add_argument('--json', action='store_true', help='output structured JSON array')
    ap.add_argument('--limit', type=int, help='stop after N matches')
    args = ap.parse_args()

    root_dir = resolve_store(args.root)
    if not os.path.exists(root_dir):
        sys.exit(f'error: directory does not exist: {root_dir}')

    if args.thread:
        if any((args.subject, args.from_, args.to, args.cc, args.body, args.message_id,
                args.in_reply_to, args.references, args.since, args.until)):
            sys.exit('error: --thread shows one conversation; '
                     'do not combine it with other search filters')
        print(f'# indexing message headers in {root_dir} ...', file=sys.stderr)
        thread = collect_thread(root_dir, args.thread, args.maildir)
        if not thread:
            sys.exit(f'error: no message in {root_dir} matches {args.thread!r}; '
                     'pass an exact Message-ID or a .eml path from --copy/search output')
        if args.copy:
            os.makedirs(args.copy, exist_ok=True)
        out_items = []
        for rec in thread:
            item = _record_item(rec)
            if args.copy:
                dst = os.path.join(args.copy, os.path.basename(rec['path']))
                shutil.copy2(rec['path'], dst)
                item['copied_to'] = dst
            out_items.append(item)
        if args.json:
            print(json.dumps(out_items, indent=2, ensure_ascii=False))
            return
        print(f'# thread in {root_dir}: {len(out_items)} message(s) (oldest first)')
        for item in out_items:
            fields = [item['date'], item['from'], item['subject'], item['path']]
            if 'copied_to' in item:
                fields.append('-> ' + item['copied_to'])
            print('\t'.join(fields))
        return

    if not (args.subject or args.from_ or args.to or args.cc or args.body
            or args.message_id or args.in_reply_to or args.references
            or args.since or args.until):
        sys.exit('error: give at least one of --subject/--from/--to/--cc/--body/'
                 '--message-id/--in-reply-to/--references/--since/--until or --thread')
    if args.copy:
        os.makedirs(args.copy, exist_ok=True)

    seen = set()
    matches = []
    n = 0
    for path in iter_messages(root_dir, args.maildir):
        msg = load(path) if args.body else load_headers(path)
        if msg is None:
            continue
        mid = decode(msg['Message-ID'])
        if args.dedupe and mid:
            if mid in seen:
                continue
            seen.add(mid)
        if not match(msg, args.subject, args.from_, args.body, args.since, args.until,
                     to=args.to, cc=args.cc, message_id=args.message_id,
                     in_reply_to=args.in_reply_to, references=args.references):
            continue

        n += 1
        out = os.path.join(args.copy, os.path.basename(path)) if args.copy else None
        if out:
            shutil.copy2(path, out)

        item = {
            'path': path,
            'date': decode(msg['Date']),
            'from': decode(msg['From']),
            'to': decode(msg['To']),
            'cc': decode(msg['Cc']),
            'subject': decode(msg['Subject']),
            'message_id': mid,
            'in_reply_to': decode(msg['In-Reply-To']),
            'references': decode(msg['References']),
        }
        if out:
            item['copied_to'] = out
        matches.append(item)

        if not args.json:
            fields = [item['date'], item['from'], item['subject'], path]
            if out:
                fields.append('-> ' + out)
            print('\t'.join(fields))

        if args.limit and n >= args.limit:
            break

    if args.json:
        print(json.dumps(matches, indent=2, ensure_ascii=False))
    else:
        print(f'# {n} match(es)', file=sys.stderr)


if __name__ == '__main__':
    main()
