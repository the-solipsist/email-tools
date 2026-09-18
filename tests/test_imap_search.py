import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
sys.path.insert(0, os.path.dirname(__file__))

import config_loader
import imap_search
from fake_imap import FakeIMAP

SAMPLE_ACCOUNTS = {
    'official@gmail.com': {'source': 'imaps://u@imap.gmail.com'},
    'personal@gmail.com': {'source': 'imaps://p@imap.gmail.com'},
    'work': {'source': 'imaps://w@imap.gmail.com'},
    'local_only': {'source': 'maildir://~/Mail'},
}


def test_default_folder_gmail_vs_other():
    gmail = FakeIMAP({}, caps={'IMAP4REV1', 'X-GM-EXT-1'})
    other = FakeIMAP({}, caps={'IMAP4REV1'})
    assert imap_search.default_folder(gmail) == '[Gmail]/All Mail'
    assert imap_search.default_folder(other) == 'INBOX'


def test_resolve_accounts_all_and_exclude(monkeypatch):
    monkeypatch.setattr(config_loader, 'get_account_aliases',
                        lambda: {'official': 'official@gmail.com', 'personal': 'personal@gmail.com'})

    # 'all' picks only IMAP accounts (skips maildir://)
    got = [k for k, _ in imap_search.resolve_accounts('all', accounts=SAMPLE_ACCOUNTS)]
    assert got == ['official@gmail.com', 'personal@gmail.com', 'work']

    # Exclude via repeatable or comma-separated aliases
    got = [k for k, _ in imap_search.resolve_accounts(
        'all', exclude=['personal', 'work'], accounts=SAMPLE_ACCOUNTS)]
    assert got == ['official@gmail.com']

    got = [k for k, _ in imap_search.resolve_accounts(
        'all', exclude=['personal,work'], accounts=SAMPLE_ACCOUNTS)]
    assert got == ['official@gmail.com']


def test_resolve_accounts_comma_separated_and_dedupe(monkeypatch):
    monkeypatch.setattr(config_loader, 'get_account_aliases',
                        lambda: {'official': 'official@gmail.com', 'personal': 'personal@gmail.com'})
    got = [k for k, _ in imap_search.resolve_accounts(
        'official, work, official@gmail.com', accounts=SAMPLE_ACCOUNTS)]
    assert got == ['official@gmail.com', 'work']


def test_resolve_accounts_errors(monkeypatch):
    monkeypatch.setattr(config_loader, 'get_account_aliases', lambda: {})
    with pytest.raises(SystemExit):
        imap_search.resolve_accounts('nosuch', accounts=SAMPLE_ACCOUNTS)
    with pytest.raises(SystemExit):
        imap_search.resolve_accounts('all', exclude=['nosuch'], accounts=SAMPLE_ACCOUNTS)
    with pytest.raises(SystemExit):
        imap_search.resolve_accounts('work', exclude=['work'], accounts=SAMPLE_ACCOUNTS)
