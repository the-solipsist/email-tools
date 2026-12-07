import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import mail_cli


def test_mail_cli_help(capsys):
    mail_cli.print_help()
    captured = capsys.readouterr()
    assert "Unified front-door CLI" in captured.out
    assert "routing" in captured.out
    assert "search" in captured.out
    assert "read" in captured.out
    assert "latest" in captured.out
    assert "send" in captured.out
    assert "delete" in captured.out


def test_mail_cli_routing(capsys):
    mail_cli.cmd_routing()
    captured = capsys.readouterr()
    assert "Primary Account Roles" in captured.out or "Routing" in captured.out


def test_mail_cli_accounts(capsys):
    mail_cli.cmd_accounts()
    captured = capsys.readouterr()
    assert "Configured Accounts" in captured.out or "Local Stores" in captured.out


def test_search_backend_prefers_imap_over_same_named_store(monkeypatch):
    import config_loader
    monkeypatch.setattr(config_loader, 'parse_accounts',
                        lambda path=None: {'cis': {'source': 'imaps://u@imap.gmail.com'}})
    monkeypatch.setattr(config_loader, 'get_account_aliases', lambda: {})
    monkeypatch.setattr(config_loader, 'get_local_stores',
                        lambda: {'cis': {'path': '/nonexistent'}, 'Zimbra': {'path': '/nonexistent'}})
    assert mail_cli.search_backend('cis') == 'imap'
    assert mail_cli.search_backend('cis', local=True) == 'maildir'
    assert mail_cli.search_backend('zimbra') == 'maildir'  # case-insensitive store alias
    assert mail_cli.search_backend('all') == 'imap'
    assert mail_cli.search_backend('official,work') == 'imap'


def test_parse_search_args():
    assert mail_cli.parse_search_args(['-q', 'from:example.com']) == (
        'all', False, False, ['-q', 'from:example.com'])
    assert mail_cli.parse_search_args(['-i', '-q', 'from:example.com']) == (
        'all', False, True, ['-q', 'from:example.com'])
    assert mail_cli.parse_search_args(['--exclude', 'personal', '-q', 'x']) == (
        'all', False, False, ['--exclude', 'personal', '-q', 'x'])
    assert mail_cli.parse_search_args(['official,work', '--interactive', '-q', 'x']) == (
        'official,work', False, True, ['-q', 'x'])
    assert mail_cli.parse_search_args(['--local', 'archive', '--subject', 'hi']) == (
        'archive', True, False, ['--subject', 'hi'])


def test_format_fzf_lines():
    imap_items = [
        {'account': 'work', 'uid': '10', 'folder': '[Gmail]/All Mail',
         'message_id': '<a@x>', 'date': 'Mon, 01 Jan 2026', 'from': 'Alice', 'subject': 'Older\tSubj'},
        {'account': 'personal', 'uid': '20', 'folder': '[Gmail]/All Mail',
         'message_id': '<b@x>', 'date': 'Tue, 02 Jan 2026', 'from': 'Bob', 'subject': 'Newer'},
    ]
    lines = mail_cli.format_fzf_lines(imap_items, 'imap')
    assert len(lines) == 2
    # Newest first, tabs in subject sanitized
    assert lines[0].startswith('1\tpersonal\t20\t[Gmail]/All Mail\t<b@x>\t')
    assert '\tOlder Subj' in lines[1]

    md_items = [
        {'path': '/tmp/a.eml', 'message_id': '<a@x>', 'date': 'Mon, 01 Jan 2026',
         'from': 'Alice', 'subject': 'Local'},
    ]
    md_lines = mail_cli.format_fzf_lines(md_items, 'maildir')
    assert md_lines == ['1\t/tmp/a.eml\t<a@x>\tMon, 01 Jan 2026\tAlice\tLocal']


def test_select_pager(monkeypatch):
    import shutil
    monkeypatch.delenv('MAIL_PAGER', raising=False)
    monkeypatch.delenv('PAGER', raising=False)

    # Prefer aerc wrap + colorize when installed
    monkeypatch.setattr(
        mail_cli, '_find_aerc_filter',
        lambda name: f'/usr/lib/aerc/filters/{name}',
    )
    pager, preview = mail_cli.select_pager()
    assert pager == '/usr/lib/aerc/filters/wrap -w 100 | /usr/lib/aerc/filters/colorize | less -R'
    assert preview == '/usr/lib/aerc/filters/wrap -w 100 | /usr/lib/aerc/filters/colorize'

    # Fall back to fold -s when aerc filters aren't present
    monkeypatch.setattr(mail_cli, '_find_aerc_filter', lambda name: None)
    monkeypatch.setattr(shutil, 'which', lambda cmd: '/usr/bin/fold' if cmd == 'fold' else None)
    pager, preview = mail_cli.select_pager()
    assert pager == 'fold -s -w 100 | less -R'
    assert preview == 'fold -s -w 100'

    monkeypatch.setenv('MAIL_PAGER', 'custom-pager')
    assert mail_cli.select_pager() == ('custom-pager', None)


def test_run_script_dispatches_in_process(monkeypatch):
    import importlib
    import sys
    import types

    import pytest

    seen = []

    def fake_main():
        seen.append(list(sys.argv))

    fake_mod = types.SimpleNamespace(main=fake_main)
    monkeypatch.setattr(importlib, 'import_module', lambda name: fake_mod if name == 'read_mail' else None)

    with pytest.raises(SystemExit) as exc:
        mail_cli.run_script('read_mail.py', ['--json', 'msg.eml'])
    assert exc.value.code == 0
    assert seen and seen[0][1:] == ['--json', 'msg.eml']


def test_folders_and_labels_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(mail_cli, 'run_script', lambda script, argv: calls.append((script, argv)))

    mail_cli.main(['folders', 'anekaanta'])
    mail_cli.main(['labels', 'anekaanta'])
    assert calls == [
        ('imap_search.py', ['--list-folders', 'anekaanta']),
        ('imap_search.py', ['--list-folders', 'anekaanta']),
    ]


def test_thread_dispatch_imap_and_local(monkeypatch):
    calls = []
    monkeypatch.setattr(mail_cli, 'run_script', lambda script, argv: calls.append((script, argv)))
    monkeypatch.setattr(mail_cli, 'search_backend',
                        lambda target, local=False: 'maildir' if (local or target == 'archive') else 'imap')

    mail_cli.main(['thread', 'work', '<root@example.com>'])
    mail_cli.main(['thread', 'archive', '<root@example.com>', '--json'])
    mail_cli.main(['thread', '--local', 'work', '<root@example.com>'])
    assert calls == [
        ('read_mail.py', ['--thread', 'work', '<root@example.com>']),
        ('maildir_search.py', ['archive', '--thread', '<root@example.com>', '--json']),
        ('maildir_search.py', ['work', '--thread', '<root@example.com>']),
    ]
