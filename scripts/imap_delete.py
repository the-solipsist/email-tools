#!/usr/bin/env python3
"""Safely delete emails from an IMAP account.

HUMAN-ONLY TOOL: AI agents are strictly forbidden from executing this script.
Execution requires an interactive controlling terminal (/dev/tty) and a secret
passphrase/PIN known only to the human operator. Automated/non-interactive
execution is blocked.

Usage:
    # First-time setup: configure your secret passphrase (stored as a scrypt hash)
    python3 scripts/imap_delete.py --setup-secret

    # Verify you still remember your secret passphrase (no IMAP connection)
    python3 scripts/imap_delete.py --verify-secret

    # Dry-run: search and list messages that would be deleted (does not delete)
    python3 scripts/imap_delete.py personal --subject "Spam subject" --dry-run

    # Interactive deletion: prompts for confirmation and your secret PIN
    python3 scripts/imap_delete.py personal --subject "Spam subject"

Safety properties:
  * Messages are addressed by UID. Before flagging, the read-write session
    re-checks UIDVALIDITY and each message's Message-ID/Date/From/Subject
    against the preview the human confirmed; anything that changed is skipped.
  * Only the confirmed UIDs are expunged (UID EXPUNGE, RFC 4315). Servers
    without UIDPLUS are refused rather than running a folder-wide EXPUNGE.
  * Gmail semantics: deleting from INBOX or a label only removes that label
    (the message stays in All Mail); from [Gmail]/All Mail it follows your
    Gmail IMAP "expunged from the last visible folder" setting; from
    [Gmail]/Trash or [Gmail]/Spam it is deleted forever.
"""
import argparse
import datetime as dt
import getpass
import hashlib
import hmac
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import config_loader
import imap_common as ic

SECRET_FILE = config_loader.get_delete_secret_file_path()
MIN_SECRET_LEN = 8
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1


def require_interactive_human():
    """Ensure this script is running in an interactive terminal with a human."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit(
            'SECURITY ERROR: Actual deletion requires an interactive terminal (TTY) and secret PIN.\n'
            'AI agents are only permitted to run imap_delete.py with the --dry-run flag.'
        )
    try:
        tty_in = open('/dev/tty', 'r')
        tty_out = open('/dev/tty', 'w')
    except Exception as e:
        sys.exit(f'SECURITY ERROR: Cannot open controlling /dev/tty: {e}\n'
                 'Execution aborted.')
    return tty_in, tty_out


def hash_secret(secret, salt=None, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P):
    """Return the stored form: scrypt$n$r$p$salt$hash (hex)."""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(secret.encode('utf-8'), salt=bytes.fromhex(salt),
                            n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)
    return f'scrypt${n}${r}${p}${salt}${digest.hex()}'


def check_secret(secret, stored):
    """Return (ok, is_legacy) for an entered secret against the stored hash line."""
    if stored.startswith('scrypt$'):
        _, n, r, p, salt, _digest = stored.split('$')
        candidate = hash_secret(secret, salt, int(n), int(r), int(p))
        return hmac.compare_digest(candidate, stored), False
    # Legacy format: salt:sha256(salt + secret)
    salt, _, expected = stored.partition(':')
    candidate = hashlib.sha256((salt + secret).encode('utf-8')).hexdigest()
    return hmac.compare_digest(candidate, expected), True


def load_secret_hash():
    try:
        with open(SECRET_FILE, 'r', encoding='utf-8') as fh:
            line = fh.read().strip()
    except OSError:
        return None
    return line if ('$' in line or ':' in line) else None


def setup_secret():
    tty_in, tty_out = require_interactive_human()
    print('=== IMAP Deletion Secret Setup ===', file=tty_out, flush=True)
    print('Configure a secret passphrase that only you know.', file=tty_out, flush=True)
    print('It is stored as a salted scrypt hash.', file=tty_out, flush=True)
    print('AI agents will NOT know or be able to determine this secret.\n', file=tty_out, flush=True)

    p1 = getpass.getpass('Enter new deletion secret passphrase: ', stream=tty_out)
    if len(p1.strip()) < MIN_SECRET_LEN:
        sys.exit(f'Error: Secret must be at least {MIN_SECRET_LEN} characters '
                 '(short PINs can be brute-forced from the hash file).')
    p2 = getpass.getpass('Confirm new deletion secret passphrase: ', stream=tty_out)
    if p1 != p2:
        sys.exit('Error: Passphrases do not match. Aborting.')

    os.makedirs(os.path.dirname(SECRET_FILE), exist_ok=True)
    fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        fh.write(hash_secret(p1) + '\n')
    os.chmod(SECRET_FILE, 0o600)
    print(f'\nSecret configured successfully in {SECRET_FILE} (mode 0600).', file=tty_out, flush=True)
    sys.exit(0)


def verify_secret(tty_out):
    stored = load_secret_hash()
    if not stored:
        print('No deletion secret has been configured yet.', file=tty_out, flush=True)
        print('Run: python3 scripts/imap_delete.py --setup-secret', file=tty_out, flush=True)
        sys.exit('Error: Missing deletion secret. Configure it first.')

    entered = getpass.getpass('Enter your deletion secret passphrase: ', stream=tty_out)
    ok, legacy = check_secret(entered, stored)
    if not ok:
        sys.exit('SECURITY ERROR: Invalid secret PIN/passphrase. Aborting deletion.')
    if legacy:
        print('warning: your deletion secret uses the old fast SHA-256 hash; re-run\n'
              '         python3 scripts/imap_delete.py --setup-secret  to upgrade it.',
              file=tty_out, flush=True)


def verify_secret_interactive():
    _tty_in, tty_out = require_interactive_human()
    verify_secret(tty_out)
    print('Deletion secret verified.', file=tty_out, flush=True)
    sys.exit(0)


def fingerprint(msg):
    return tuple(ic.decode(msg[h]) for h in ('Message-ID', 'Date', 'From', 'Subject'))


def gmail_warning(imap, folder):
    """Explain what deleting from this Gmail folder actually does."""
    if not ic.is_gmail(imap):
        return None
    special = {flag: ic.find_special_folder(imap, flag) for flag in ('\\All', '\\Trash', '\\Junk')}
    if folder in (special['\\Trash'], special['\\Junk']):
        return f'Gmail: messages in {folder} will be deleted FOREVER.'
    if folder == special['\\All']:
        return (f'Gmail: deleting from {folder} follows your Gmail IMAP setting "When a message '
                'is marked as deleted and expunged from the last visible IMAP folder" '
                '(archive, move to Trash, or delete forever).')
    all_mail = special['\\All'] or 'All Mail'
    return (f'Gmail: deleting from {folder} only removes that label; the messages stay in '
            f'{all_mail}. Delete from Trash to remove them for good.')


def delete_confirmed(account, folder, uidvalidity, matches, tty_out):
    """Flag and UID EXPUNGE exactly the confirmed messages, re-verifying each first."""
    def say(text):
        print(text, file=tty_out, flush=True)

    say('\nConnecting in read-write mode to delete messages...')
    imap = ic.connect(account)
    if 'UIDPLUS' not in ic.capabilities(imap):
        sys.exit('error: server lacks UIDPLUS; refusing to run a folder-wide EXPUNGE')
    if ic.select(imap, folder, readonly=False) != uidvalidity:
        sys.exit(f'error: UIDVALIDITY of {folder} changed since the preview; nothing deleted. '
                 'Re-run to get a fresh preview.')

    current = dict(ic.fetch_headers(imap, [m['uid'] for m in matches]))
    verified = [m['uid'] for m in matches
                if m['uid'] in current and fingerprint(current[m['uid']]) == m['fp']]
    skipped = [m for m in matches if m['uid'] not in verified]
    for m in skipped:
        say(f"  skipped (changed or gone since preview): UID {m['uid']} {m['subject']}")
    if not verified:
        sys.exit('Nothing left to delete after re-verification.')

    flagged = []
    for chunk in ic.chunks(verified, 500):
        uidset = ','.join(chunk)
        typ, data = imap.uid('STORE', uidset, '+FLAGS.SILENT', '(\\Deleted)')
        if typ != 'OK':
            if flagged:
                imap.uid('STORE', ','.join(flagged), '-FLAGS.SILENT', '(\\Deleted)')
            sys.exit(f'error: STORE failed ({data}); flags rolled back, nothing expunged.')
        flagged.extend(chunk)
    for chunk in ic.chunks(flagged, 500):
        typ, data = imap.uid('EXPUNGE', ','.join(chunk))
        if typ != 'OK':
            sys.exit(f'error: UID EXPUNGE failed: {data}')
    imap.logout()
    return len(flagged), len(skipped)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('account', nargs='?', help='aerc account key or alias')
    ap.add_argument('--setup-secret', action='store_true',
                    help='set up or change the human-only deletion secret')
    ap.add_argument('--verify-secret', action='store_true',
                    help='test whether you remember the deletion secret (no IMAP connection)')
    ap.add_argument('--folder', default='INBOX', help='folder to delete from (default: INBOX)')
    ap.add_argument('--subject', help='regex for Subject')
    ap.add_argument('--from', dest='from_', help='regex for From')
    ap.add_argument('--message-id', help='exact or substring Message-ID')
    ap.add_argument('--since', type=lambda s: dt.date.fromisoformat(s),
                    help='earliest date YYYY-MM-DD')
    ap.add_argument('--until', type=lambda s: dt.date.fromisoformat(s),
                    help='latest date YYYY-MM-DD')
    def_tz = config_loader.get_default_timezone()
    ap.add_argument('--tz', default=def_tz, help=f'timezone (default: {def_tz})')
    ap.add_argument('--dry-run', action='store_true',
                    help='preview matches without deleting')
    args = ap.parse_args()

    if args.setup_secret:
        setup_secret()

    if args.verify_secret:
        verify_secret_interactive()

    if not args.account:
        ap.error('account is required (unless using --setup-secret or --verify-secret)')

    if not any([args.subject, args.from_, args.message_id, args.since, args.until]):
        sys.exit('Safety error: At least one filter (--subject, --from, --message-id, --since, --until) is required.')

    # Gating: Non-dry-run deletion demands a controlling interactive terminal
    if not args.dry_run:
        require_interactive_human()

    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(args.tz)
    except Exception:
        tz = dt.timezone.utc

    acc_key, account = ic.resolve_account(args.account)

    # Step 1: Connect read-only to inspect matches
    imap = ic.connect(account)
    uidvalidity = ic.select(imap, args.folder, readonly=True)
    hits = ic.search(imap, args.subject, args.from_, message_id=args.message_id,
                     since=args.since, until=args.until, tz=tz)
    warning = gmail_warning(imap, args.folder) if hits else None
    imap.logout()

    if not hits:
        print(f'No matching messages found in {acc_key} / {args.folder}.')
        return

    matches = [{'uid': uid, 'fp': fingerprint(msg), 'subject': ic.decode(msg['Subject'])}
               for uid, msg in hits]
    print(f'\nFound {len(matches)} matching message(s) in {acc_key} [{args.folder}]:\n')
    for (uid, msg), m in zip(hits, matches):
        when = ic.message_datetime(msg, tz)
        print(f"  • UID:     {uid}")
        print(f"    Date:    {when or ic.decode(msg['Date'])}")
        print(f"    From:    {ic.decode(msg['From'])}")
        print(f"    Subject: {m['subject']}")
        print(f"    Msg-ID:  {ic.decode(msg['Message-ID'])}")
        print()
    if warning:
        print(f'NOTE: {warning}\n')

    if args.dry_run:
        print(f'[DRY-RUN] {len(matches)} message(s) matched. None deleted.')
        return

    # Step 2: Gating for actual deletion (HUMAN OPERATOR ONLY)
    tty_in, tty_out = require_interactive_human()

    print('=' * 60, file=tty_out, flush=True)
    print('WARNING: YOU ARE ABOUT TO PERMANENTLY DELETE EMAILS.', file=tty_out, flush=True)
    print(f'Total messages to delete: {len(matches)}', file=tty_out, flush=True)
    print('=' * 60, file=tty_out, flush=True)

    print(f'Type "YES" to confirm deletion of {len(matches)} message(s): ', end='', file=tty_out, flush=True)
    confirm = tty_in.readline()
    if confirm.strip() != 'YES':
        sys.exit('Confirmation failed ("YES" was not entered). Aborting deletion.')

    verify_secret(tty_out)

    # Step 3: Delete exactly the confirmed messages
    deleted, skipped = delete_confirmed(account, args.folder, uidvalidity, matches, tty_out)
    extra = f' ({skipped} skipped)' if skipped else ''
    print(f'\nSUCCESS: Deleted {deleted} message(s) from {args.folder}{extra}.', file=tty_out, flush=True)


if __name__ == '__main__':
    main()
