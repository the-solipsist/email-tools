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


def test_search_account_includes_to_and_cc(monkeypatch):
    import argparse
    import email

    import imap_common as ic

    assert 'TO' in ic.HEADER_FIELDS.split()
    assert 'CC' in ic.HEADER_FIELDS.split()

    raw_msg = email.message_from_bytes(
        b'From: Alice <alice@example.com>\r\n'
        b'To: Bob <bob@anekaanta.in>\r\n'
        b'Cc: Carol <carol@anekaanta.org>\r\n'
        b'Subject: Hello\r\n'
        b'Date: Mon, 01 Jan 2026 10:00:00 +0000\r\n'
        b'Message-ID: <1@example.com>\r\n\r\n'
    )
    fake = FakeIMAP({}, caps={'IMAP4REV1'})
    monkeypatch.setattr(ic, 'connect', lambda account: fake)
    monkeypatch.setattr(ic, 'select', lambda imap, folder, readonly=True: '1')
    monkeypatch.setattr(ic, 'search', lambda *a, **kw: [('42', raw_msg)])

    args = argparse.Namespace(
        query=None, folder=None, subject=None, from_=None,
        body=None, limit=None, copy=None,
    )
    items = imap_search._search_one_account(
        'work', {'source': 'imaps://w@imap.example.com'}, args, None, None, None, False,
    )
    assert len(items) == 1
    assert items[0]['to'] == 'Bob <bob@anekaanta.in>'
    assert items[0]['cc'] == 'Carol <carol@anekaanta.org>'


def test_thread_one_account(monkeypatch):
    import email

    import imap_common as ic

    m1 = email.message_from_bytes(
        b'From: Alice <alice@example.com>\r\n'
        b'To: Bob <bob@example.com>\r\n'
        b'Subject: Topic\r\n'
        b'Date: Mon, 05 Oct 2026 09:00:00 +0000\r\n'
        b'Message-ID: <root@example.com>\r\n\r\n'
    )
    m2 = email.message_from_bytes(
        b'From: Bob <bob@example.com>\r\n'
        b'To: Alice <alice@example.com>\r\n'
        b'Subject: Re: Topic\r\n'
        b'Date: Mon, 05 Oct 2026 10:00:00 +0000\r\n'
        b'Message-ID: <reply@example.com>\r\n'
        b'In-Reply-To: <root@example.com>\r\n'
        b'References: <root@example.com>\r\n\r\n'
    )
    fake = FakeIMAP({'10': m1, '11': m2}, caps={'IMAP4REV1'})
    monkeypatch.setattr(ic, 'connect', lambda account: fake)

    label, folder_used, items = imap_search._thread_one_account(
        'work', {'source': 'imaps://w@imap.example.com'}, '<reply@example.com>',
        None, None, None, False,
    )
    assert label == 'Message-ID/References'
    assert folder_used == 'INBOX'
    assert [it['uid'] for it in items] == ['10', '11']
    assert items[1]['in_reply_to'] == '<root@example.com>'
