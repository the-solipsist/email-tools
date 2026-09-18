#!/usr/bin/env python3
"""Show the text of the last N messages in a live IMAP folder in one step.

This is the one-shot equivalent of searching and then reading each hit:
it fetches the newest messages by UID and renders their headers and body.

Usage:
    python3 scripts/latest_mail.py personal -n 5
    python3 scripts/latest_mail.py personal -n 5 --folder "[Gmail]/All Mail"
    python3 scripts/latest_mail.py work -n 3 --json
    python3 scripts/latest_mail.py personal -n 1 --html

Messages are printed newest first. `--json` returns an array with the same
header/body fields as `read_mail.py --json`, plus account/UID metadata.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import imap_common as ic
import read_mail


def message_headers(msg):
    return {
        'Subject': str(msg.get('Subject', '')),
        'From': str(msg.get('From', '')),
        'To': str(msg.get('To', '')),
        'Cc': str(msg.get('Cc', '')),
        'Date': str(msg.get('Date', '')),
        'Message-ID': str(msg.get('Message-ID', '')),
        'In-Reply-To': str(msg.get('In-Reply-To', '')),
        'References': str(msg.get('References', '')),
    }


def fetch_latest(imap, count, folder='INBOX'):
    """Return (uidvalidity, [(uid, raw_bytes)]) for the newest `count` messages."""
    uidvalidity = ic.select(imap, folder, readonly=True)
    uids = sorted(ic.uid_search(imap, ['ALL']), key=int)
    chosen = uids[-count:] if count > 0 else []
    out = []
    for uid in reversed(chosen):  # newest first
        raw = ic.fetch_raw(imap, uid)
        if raw is not None:
            out.append((uid, raw))
    return uidvalidity, out


def message_to_dict(uid, raw, account, folder, uidvalidity, include_html=False):
    msg = ic.parse(raw)
    parts = read_mail.parse_message_parts(msg)
    item = {
        'account': account,
        'uid': uid,
        'uidvalidity': uidvalidity,
        'folder': folder,
        'headers': message_headers(msg),
        'body': parts['rendered'],
        'has_html': bool(parts['html']),
        'attachments': [
            {'filename': a['filename'], 'content_type': a['content_type'], 'size': a['size']}
            for a in parts['attachments']
        ],
    }
    if include_html:
        item['html_body'] = parts['html']
    return item


def format_message(index, uid, raw, include_html=False):
    msg = ic.parse(raw)
    parts = read_mail.parse_message_parts(msg)
    headers = message_headers(msg)

    lines = [
        f'[{index}] UID {uid}',
        f"Subject:    {headers['Subject']}",
        f"From:       {headers['From']}",
        f"To:         {headers['To']}",
    ]
    if headers['Cc']:
        lines.append(f"Cc:         {headers['Cc']}")
    lines.append(f"Date:       {headers['Date']}")
    if headers['Message-ID']:
        lines.append(f"Message-ID: {headers['Message-ID']}")
    if parts['attachments']:
        att = ', '.join(f"{a['filename']} ({a['size']} bytes)" for a in parts['attachments'])
        lines.append(f'Attachments: {att}')

    lines += ['', '=' * 70, '']
    body = parts['html'] if include_html and parts['html'] else parts['rendered']
    lines.append(str(body))
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('account', help='aerc account key or alias (e.g. personal, official, work)')
    ap.add_argument('-n', '--count', type=int, default=5,
                    help='number of newest messages to show (default: 5)')
    ap.add_argument('--folder', default='INBOX',
                    help='folder/label to read (default: INBOX)')
    ap.add_argument('--json', action='store_true', help='output a JSON array')
    ap.add_argument('--html', action='store_true',
                    help='show/include the raw HTML body instead of rendered text')
    args = ap.parse_args()

    if args.count < 1:
        sys.exit('error: --count must be >= 1')

    acc_key, account = ic.resolve_account(args.account)
    imap = ic.connect(account)
    try:
        uidvalidity, messages = fetch_latest(imap, args.count, args.folder)
    finally:
        imap.logout()

    if args.json:
        items = [
            message_to_dict(uid, raw, acc_key, args.folder, uidvalidity, include_html=args.html)
            for uid, raw in messages
        ]
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return

    print(f'# latest {len(messages)} in {acc_key} [{args.folder}] (newest first)')
    for i, (uid, raw) in enumerate(messages, 1):
        print('\n' + format_message(i, uid, raw, include_html=args.html))


if __name__ == '__main__':
    main()
