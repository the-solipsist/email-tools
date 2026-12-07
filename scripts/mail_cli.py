#!/usr/bin/env python3
"""Unified front-door CLI for email access, search, inspection, sending, and routing.

AI agents: Use this unified tool instead of writing custom Python scripts!

Subcommands:
    search      Search live IMAP accounts or offline mail stores
    read        Inspect email headers, plain text, HTML, and attachments
    thread      Read an entire email thread chronologically (live IMAP or --local store)
    latest      Show the text of the last N messages in one step
    send        Send Markdown or HTML emails (multipart HTML + plain text) with threading
    delete      Safely delete emails (agents: --dry-run only; human confirms with PIN)
    filters     Generate Gmail-importable filter XML from a YAML/JSON spec
    folders     List IMAP folders/labels for an account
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
import importlib
import json
import os
import re
import shlex
import shutil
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
    """Split `mail search ...` args into (target, local, interactive, rest).

    If no positional target is given (first non-flag arg starts with '-'),
    target defaults to 'all'.
    """
    local = False
    interactive = False
    remaining = []
    for arg in argv:
        if arg == '--local':
            local = True
        elif arg in ('-i', '--interactive'):
            interactive = True
        else:
            remaining.append(arg)
    if not remaining or remaining[0].startswith('-'):
        return 'all', local, interactive, remaining
    return remaining[0], local, interactive, remaining[1:]


def _clean_field(val):
    return re.sub(r'[\t\r\n]+', ' ', str(val or '')).strip()


def format_fzf_lines(items, backend):
    """Format search JSON items (newest first) as tab-delimited rows for fzf."""
    lines = []
    for idx, it in enumerate(reversed(items), 1):
        date = _clean_field(it.get('date', ''))[:25]
        frm = _clean_field(it.get('from', ''))[:35]
        subj = _clean_field(it.get('subject', ''))
        mid = _clean_field(it.get('message_id', ''))
        if backend == 'imap':
            acc = _clean_field(it.get('account', ''))
            uid = _clean_field(it.get('uid', ''))
            folder = _clean_field(it.get('folder', ''))
            lines.append('\t'.join([str(idx), acc, uid, folder, mid, date, frm, subj]))
        else:
            path = _clean_field(it.get('path', ''))
            lines.append('\t'.join([str(idx), path, mid, date, frm, subj]))
    return lines


def _find_aerc_filter(name):
    for d in ('/usr/lib/aerc/filters', '/usr/libexec/aerc/filters', '/usr/local/libexec/aerc/filters'):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def select_pager():
    """Pick the best fast, word-wrapping reader/pager for interactive email viewing.

    Order:
      1. $MAIL_PAGER (explicit override)
      2. aerc's `wrap -w 100 | colorize` + `less -R` (preserves '> ' quote prefixes, ~6ms)
      3. `fold -s -w 100 | less -R` (universal word-wrapping fallback, ~2ms)
      4. $PAGER / `less -R`
    Returns (pager_cmd, preview_filter_cmd_or_None).
    """
    env_pager = os.environ.get('MAIL_PAGER')
    if env_pager:
        return env_pager, None
    base_pager = os.environ.get('PAGER') or 'less -R'
    wrap = _find_aerc_filter('wrap')
    colorize = _find_aerc_filter('colorize')
    if wrap:
        filt = f'{shlex.quote(wrap)} -w 100'
        if colorize:
            filt = f'{filt} | {shlex.quote(colorize)}'
        return f'{filt} | {base_pager}', filt
    if shutil.which('fold'):
        return f'fold -s -w 100 | {base_pager}', 'fold -s -w 100'
    return base_pager, None


def run_interactive_search(backend, target, rest):
    """Run a search with --json and open results in an interactive fzf picker."""
    if not shutil.which('fzf'):
        sys.exit('error: -i/--interactive requires `fzf` on PATH')

    script = 'maildir_search.py' if backend == 'maildir' else 'imap_search.py'
    search_args = [a for a in rest if a != '--json'] + ['--json']
    proc = subprocess.run(
        [sys.executable, os.path.join(SCRIPT_DIR, script), target] + search_args,
        stdout=subprocess.PIPE,
        text=True,
    )
    if proc.returncode != 0:
        sys.exit(proc.returncode)

    try:
        items = json.loads(proc.stdout or '[]')
    except json.JSONDecodeError as e:
        sys.exit(f'error: failed to parse search results: {e}')

    if not items:
        print('# 0 match(es)', file=sys.stderr)
        return

    lines = format_fzf_lines(items, backend)
    py = shlex.quote(sys.executable)
    reader = shlex.quote(os.path.join(SCRIPT_DIR, 'read_mail.py'))
    pager, preview_filter = select_pager()

    if backend == 'imap':
        read_cmd = f'{py} {reader} {{2}} {{3}} --folder {{4}}'
        thread_cmd = f'{py} {reader} --thread {{2}} {{3}} --folder {{4}}'
        preview_cmd = f'{read_cmd} | {preview_filter}' if preview_filter else read_cmd
        fzf_cmd = [
            'fzf',
            '--delimiter=\t',
            '--with-nth=2,6,7,8',
            '--tabstop=2',
            '--layout=reverse',
            '--header=Enter: read | Alt-Enter: thread | Ctrl-P: preview | Esc: quit',
            f'--preview={preview_cmd}',
            '--preview-window=down:60%:wrap:hidden',
            f'--bind=enter:execute({read_cmd} | {pager})',
            f'--bind=alt-enter:execute({thread_cmd} | {pager})',
            '--bind=ctrl-p:toggle-preview',
        ]
    else:
        read_cmd = f'{py} {reader} {{2}}'
        preview_cmd = f'{read_cmd} | {preview_filter}' if preview_filter else read_cmd
        fzf_cmd = [
            'fzf',
            '--delimiter=\t',
            '--with-nth=4,5,6',
            '--tabstop=2',
            '--layout=reverse',
            '--header=Enter: read | Ctrl-P: toggle preview | Esc: quit',
            f'--preview={preview_cmd}',
            '--preview-window=down:60%:wrap',
            f'--bind=enter:execute({read_cmd} | {pager})',
            '--bind=ctrl-p:toggle-preview',
        ]

    res = subprocess.run(fzf_cmd, input='\n'.join(lines) + '\n', text=True)
    # fzf exits 130 on Esc/Ctrl-C; treat normal user exit cleanly.
    if res.returncode not in (0, 1, 130):
        sys.exit(res.returncode)


def run_script(name, args):
    """Dispatch a sibling script in-process without spawning a second Python interpreter."""
    if SCRIPT_DIR not in sys.path:
        sys.path.insert(0, SCRIPT_DIR)
    mod_name = os.path.splitext(name)[0]
    mod = importlib.import_module(mod_name)
    prev_argv = sys.argv
    sys.argv = [os.path.join(SCRIPT_DIR, name)] + list(args)
    try:
        mod.main()
    finally:
        sys.argv = prev_argv
    sys.exit(0)


def build_parser():
    ap = argparse.ArgumentParser(prog='mail', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', metavar='<command>')
    sub.add_parser('routing', aliases=['topics'], help='show account roles and topic routing')
    sub.add_parser('accounts', aliases=['list'], help='list configured accounts and local stores')
    sp = sub.add_parser('search', help='search live IMAP or offline stores',
                        description='Remaining options go to imap_search.py or maildir_search.py.')
    sp.add_argument('--local', action='store_true', help='force searching the offline local store')
    sp.add_argument('-i', '--interactive', action='store_true',
                    help='browse search results interactively with fzf')
    sp.add_argument('target', nargs='?', default='all',
                    help='account alias, comma-separated accounts, "all" (default), local store alias, or directory')
    sp.add_argument('rest', nargs=argparse.REMAINDER)
    sub.add_parser('thread', aliases=['conversation'], add_help=False,
                   help='read an entire email thread chronologically (live IMAP or --local store)')
    sub.add_parser('folders', aliases=['labels'], add_help=False,
                   help='list IMAP folders/labels (imap_search.py --list-folders)')
    for name, aliases in (('read', ['view']), ('latest', ['last', 'tail']),
                          ('send', ['compose']), ('delete', []), ('filters', ['filter'])):
        p = sub.add_parser(name, aliases=aliases, add_help=False,
                           help=f'run {PASSTHROUGH[name]} (all options passed through)')
        p.add_argument('rest', nargs=argparse.REMAINDER)
    return ap


CANONICAL = {'topics': 'routing', 'list': 'accounts', 'view': 'read',
             'last': 'latest', 'tail': 'latest', 'compose': 'send',
             'labels': 'folders', 'conversation': 'thread'}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # Passthrough commands skip our parser so their own --help etc. reach the script.
    if argv and CANONICAL.get(argv[0], argv[0]) == 'thread':
        rest_argv = argv[1:]
        local = '--local' in rest_argv
        clean_args = [a for a in rest_argv if a != '--local']
        pos = [a for a in clean_args if not a.startswith('-')]
        if pos and search_backend(pos[0], local=local) == 'maildir':
            if len(pos) < 2:
                sys.exit('error: mail thread <store> <Message-ID or .eml path>')
            target, ident = pos[0], pos[1]
            extra = []
            skipped = 0
            for a in clean_args:
                if not a.startswith('-') and skipped < 2:
                    skipped += 1
                    continue
                extra.append(a)
            run_script('maildir_search.py', [target, '--thread', ident] + extra)
            return
        if local:
            sys.exit('error: --local requires a local store alias or directory')
        run_script('read_mail.py', ['--thread'] + clean_args)
        return
    if argv and CANONICAL.get(argv[0], argv[0]) == 'folders':
        run_script('imap_search.py', ['--list-folders'] + argv[1:])
        return
    if argv and CANONICAL.get(argv[0], argv[0]) in PASSTHROUGH:
        run_script(PASSTHROUGH[CANONICAL.get(argv[0], argv[0])], argv[1:])
        return
    if argv and argv[0] == 'search' and argv[1:] and argv[1:] not in (['-h'], ['--help']):
        target, local, interactive, rest = parse_search_args(argv[1:])
        if local and target.strip().lower() == 'all':
            sys.exit('error: --local requires a specific local store alias or directory')
        backend = search_backend(target, local)
        print(f'# searching {"offline store" if backend == "maildir" else "live IMAP"}: '
              f'{target}', file=sys.stderr)
        if interactive:
            run_interactive_search(backend, target, rest)
            return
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
