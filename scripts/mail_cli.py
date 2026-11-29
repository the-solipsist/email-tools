#!/usr/bin/env python3
"""Unified front-door CLI for email access, search, inspection, sending, and routing.

AI agents: Use this unified tool instead of writing custom Python scripts!

Subcommands:
    search      Search live IMAP accounts or offline mail stores
    read        Inspect email headers, plain text, HTML, and attachments
    latest      Show the text of the last N messages in one step
    send        Send Markdown or HTML emails (multipart HTML + plain text) with threading
    delete      Safely delete emails (agents: --dry-run only; human confirms with PIN)
    filters     Generate Gmail-importable filter XML from a YAML/JSON spec
    routing     Show which topic, service, or correspondent lives in which account
    accounts    List configured accounts and local stores

Usage Examples:
    # 1. Check where a topic lives:
    python3 scripts/mail_cli.py routing

    # 2. Search emails (IMAP accounts win over same-named local stores;
    #    --local forces the offline store; omitting target searches all IMAP accounts):
    python3 scripts/mail_cli.py search -q 'from:example.com OR to:example.com'
    python3 scripts/mail_cli.py search personal --subject "receipt" --json
    python3 scripts/mail_cli.py search archive --subject "itinerary" --since 2015
    python3 scripts/mail_cli.py search --local work --subject "conference"

    # 3. Read an email (.eml or live IMAP):
    python3 scripts/mail_cli.py read /path/to/msg.eml
    python3 scripts/mail_cli.py read /path/to/msg.eml --json
    python3 scripts/mail_cli.py read personal 12345 --folder INBOX   # 12345 = UID

    # 3b. Read the text of the last N messages in one step (newest first):
    python3 scripts/mail_cli.py latest personal -n 5
    python3 scripts/mail_cli.py latest personal -n 5 --json

    # 4. Send or reply:
    python3 scripts/mail_cli.py send draft.md --dry-run
    python3 scripts/mail_cli.py send work --reply /path/to/msg.eml --body "Sounds good" --dry-run

    # 5. Delete preview:
    python3 scripts/mail_cli.py delete personal --subject "Spam" --dry-run

    # 6. Gmail filters (generates mailFilters.<account>.xml for manual import):
    python3 scripts/mail_cli.py filters filters.yaml --out /tmp/filters --print-search
"""
import argparse
import os
import subprocess
import sys

import config_loader

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_DIR = os.path.dirname(SCRIPT_DIR)


def print_help():
    print(__doc__)


def cmd_routing():
    routing_file = os.path.join(REPO_DIR, 'routing.md')
    if not os.path.exists(routing_file):
        routing_file = os.path.join(REPO_DIR, 'routing.example.md')

    if os.path.exists(routing_file):
        with open(routing_file, 'r', encoding='utf-8') as fh:
            print(fh.read())
    else:
        print("No routing.md or routing.example.md found.")


def cmd_accounts():
    aliases_by_account: dict[str, list[str]] = {}
    for alias, target in config_loader.get_account_aliases().items():
        aliases_by_account.setdefault(str(target), []).append(str(alias))

    accounts_conf = config_loader.get_accounts_conf_path()
    print(f"=== Configured Accounts in {accounts_conf} ===")
    if os.path.exists(accounts_conf):
        cur = None
        for line in open(accounts_conf, encoding='utf-8', errors='replace'):
            line = line.strip()
            if line.startswith('[') and line.endswith(']'):
                cur = line[1:-1].strip()
                aliases = aliases_by_account.get(cur)
                suffix = f"  (aliases: {', '.join(aliases)})" if aliases else ""
                print(f"\n[{cur}]{suffix}")
            elif cur and '=' in line and not line.startswith('#'):
                k, _, v = line.partition('=')
                k = k.strip()
                v = v.strip()
                if k in ('from', 'source', 'outgoing', 'default'):
                    # Mask potential embedded passwords in URIs
                    v_safe = v
                    if '://' in v and '@' in v:
                        scheme, rest = v.split('://', 1)
                        if '@' in rest:
                            uinfo, hostpart = rest.rsplit('@', 1)
                            u = uinfo.split(':')[0]
                            v_safe = f"{scheme}://{u}@...@{hostpart.split('?')[0]}"
                    print(f"  {k}: {v_safe}")
    print("\n=== Configured Local Stores ===")
    stores = config_loader.get_local_stores()
    for name, info in stores.items():
        if isinstance(info, dict):
            desc = info.get('description', '')
            path = info.get('path', '')
            print(f"  {name:<12} {path} ({desc})")
        else:
            print(f"  {name:<12} {info}")


PASSTHROUGH = {
    'read': 'read_mail.py',
    'latest': 'latest_mail.py',
    'send': 'smtp_send.py',
    'delete': 'imap_delete.py',
    'filters': 'gmail_filters.py',
}


def search_backend(target, local=False):
    """Pick 'imap' or 'maildir' for a search target.

    Paths and --local go offline; 'all' and comma-separated account lists go to
    live IMAP; otherwise a configured IMAP account wins over a same-named local
    store (live IMAP is the preferred source).
    """
    if local or os.path.isdir(os.path.expanduser(target)):
        return 'maildir'
    if target.strip().lower() == 'all' or ',' in target:
        return 'imap'
    accounts = config_loader.parse_accounts()
    key = config_loader.resolve_account_key(target, accounts)
    if key and accounts[key].get('source', '').startswith('imap'):
        return 'imap'
    if config_loader.find_store(target):
        return 'maildir'
    return 'imap'


def parse_search_args(argv):
    """Split `mail search ...` args into (target, local, rest).

    If no positional target is given (first non---local arg starts with '-'),
    target defaults to 'all'.
    """
    local = False
    remaining = []
    for arg in argv:
        if arg == '--local':
            local = True
        else:
            remaining.append(arg)
    if not remaining or remaining[0].startswith('-'):
        return 'all', local, remaining
    return remaining[0], local, remaining[1:]


def run_script(name, args):
    proc = subprocess.run([sys.executable, os.path.join(SCRIPT_DIR, name)] + args)
    sys.exit(proc.returncode)


def build_parser():
    ap = argparse.ArgumentParser(prog='mail', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', metavar='<command>')
    sub.add_parser('routing', aliases=['topics'], help='show account roles and topic routing')
    sub.add_parser('accounts', aliases=['list'], help='list configured accounts and local stores')
    sp = sub.add_parser('search', help='search live IMAP or offline stores',
                        description='Remaining options go to imap_search.py or maildir_search.py.')
    sp.add_argument('--local', action='store_true', help='force searching the offline local store')
    sp.add_argument('target', nargs='?', default='all',
                    help='account alias, comma-separated accounts, "all" (default), local store alias, or directory')
    sp.add_argument('rest', nargs=argparse.REMAINDER)
    sub.add_parser('thread', add_help=False,
                   help='read an entire Gmail thread chronologically (read_mail.py --thread)')
    for name, aliases in (('read', ['view']), ('latest', ['last', 'tail']),
                          ('send', ['compose']), ('delete', []), ('filters', ['filter'])):
        p = sub.add_parser(name, aliases=aliases, add_help=False,
                           help=f'run {PASSTHROUGH[name]} (all options passed through)')
        p.add_argument('rest', nargs=argparse.REMAINDER)
    return ap


CANONICAL = {'topics': 'routing', 'list': 'accounts', 'view': 'read',
             'last': 'latest', 'tail': 'latest', 'compose': 'send'}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # Passthrough commands skip our parser so their own --help etc. reach the script.
    if argv and argv[0] == 'thread':
        run_script('read_mail.py', ['--thread'] + argv[1:])
    if argv and CANONICAL.get(argv[0], argv[0]) in PASSTHROUGH:
        run_script(PASSTHROUGH[CANONICAL.get(argv[0], argv[0])], argv[1:])
    if argv and argv[0] == 'search' and argv[1:] and argv[1:] not in (['-h'], ['--help']):
        target, local, rest = parse_search_args(argv[1:])
        if local and target.strip().lower() == 'all':
            sys.exit('error: --local requires a specific local store alias or directory')
        backend = search_backend(target, local)
        print(f'# searching {"offline store" if backend == "maildir" else "live IMAP"}: '
              f'{target}', file=sys.stderr)
        script = 'maildir_search.py' if backend == 'maildir' else 'imap_search.py'
        run_script(script, [target] + rest)
    ap = build_parser()
    args = ap.parse_args(argv)
    cmd = CANONICAL.get(args.cmd, args.cmd)
    if cmd is None:
        ap.print_help()
        return
    if cmd == 'routing':
        cmd_routing()
    elif cmd == 'accounts':
        cmd_accounts()
    elif cmd == 'search':
        rest = list(args.rest)
        local = args.local or '--local' in rest
        rest = [a for a in rest if a != '--local']
        backend = search_backend(args.target, local)
        print(f'# searching {"offline store" if backend == "maildir" else "live IMAP"}: '
              f'{args.target}', file=sys.stderr)
        script = 'maildir_search.py' if backend == 'maildir' else 'imap_search.py'
        run_script(script, [args.target] + rest)
    else:
        run_script(PASSTHROUGH[cmd], args.rest)


if __name__ == '__main__':
    main()
