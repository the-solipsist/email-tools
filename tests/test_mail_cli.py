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
    assert mail_cli.parse_search_args(['-q', 'from:example.com']) == ('all', False, ['-q', 'from:example.com'])
    assert mail_cli.parse_search_args(['--exclude', 'personal', '-q', 'x']) == (
        'all', False, ['--exclude', 'personal', '-q', 'x'])
    assert mail_cli.parse_search_args(['official,work', '-q', 'x']) == (
        'official,work', False, ['-q', 'x'])
    assert mail_cli.parse_search_args(['--local', 'archive', '--subject', 'hi']) == (
        'archive', True, ['--subject', 'hi'])
