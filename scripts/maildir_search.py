#!/usr/bin/env python3
"""Search offline e-mail stores (.eml files and Maildirs) by header and body patterns.

Covers local Maildirs and .eml archives configured in config.yaml (or any directory
tree of .eml files / Maildirs). No credentials or network required. Read-only.

Usage:
    # By path or alias:
    python3 scripts/maildir_search.py archive --subject "itinerary" --since 2015
    python3 scripts/maildir_search.py work --subject "conference"
    python3 scripts/maildir_search.py personal --body "receipt" --json
    python3 scripts/maildir_search.py ~/.local/share/mail --from "billing"
"""
import argparse
import email
import json
import os
import re
import shutil
import sys
from email import policy
from email.utils import parsedate_to_datetime

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import config_loader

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


def match(msg, subject, from_, body, since, until):
    if subject and not re.search(subject, decode(msg['Subject']), re.I):
        return False
    if from_ and not re.search(from_, decode(msg['From']), re.I):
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


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('root', help='directory tree or local store alias (e.g. archive, work, all)')
    ap.add_argument('--subject', help='regex against Subject')
    ap.add_argument('--from', dest='from_', help='regex against From')
    ap.add_argument('--body', '--text', dest='body', help='regex against body text')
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

    if not (args.subject or args.from_ or args.body or args.since or args.until):
        sys.exit('error: give at least one of --subject/--from/--body/--since/--until')
    if args.copy:
        os.makedirs(args.copy, exist_ok=True)

    seen = set()
    matches = []
    n = 0
    for path in iter_messages(root_dir, args.maildir):
        msg = load(path)
        if msg is None:
            continue
        mid = decode(msg['Message-ID'])
        if args.dedupe and mid:
            if mid in seen:
                continue
            seen.add(mid)
        if not match(msg, args.subject, args.from_, args.body, args.since, args.until):
            continue

        n += 1
        out = os.path.join(args.copy, os.path.basename(path)) if args.copy else None
        if out:
            shutil.copy2(path, out)

        item = {
            'path': path,
            'date': decode(msg['Date']),
            'from': decode(msg['From']),
            'subject': decode(msg['Subject']),
            'message_id': mid,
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
