import os
import sys
from email.message import EmailMessage

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import imap_common
import imap_delete
from fake_imap import FakeIMAP


def test_scrypt_secret_roundtrip():
    stored = imap_delete.hash_secret('correct horse battery')
    assert stored.startswith('scrypt$')
    assert imap_delete.check_secret('correct horse battery', stored) == (True, False)
    assert imap_delete.check_secret('wrong', stored) == (False, False)


def test_legacy_sha256_secret_still_verifies():
    import hashlib
    salt = 'ab' * 16
    stored = f"{salt}:{hashlib.sha256((salt + '1234').encode()).hexdigest()}"
    assert imap_delete.check_secret('1234', stored) == (True, True)
    assert imap_delete.check_secret('4321', stored) == (False, True)


def _msg(subject, mid):
    m = EmailMessage()
    m['Subject'] = subject
    m['From'] = 'spam@example.com'
    m['Date'] = 'Mon, 05 Oct 2026 10:00:00 +0530'
    m['Message-ID'] = mid
    m.set_content('body')
    return m


def _preview(fake, uids):
    return [{'uid': u, 'fp': imap_delete.fingerprint(fake.messages[u]), 'subject': 's'}
            for u in uids]


def test_delete_only_expunges_confirmed_uids(monkeypatch):
    fake = FakeIMAP({'10': _msg('a', '<a@x>'), '11': _msg('b', '<b@x>'), '12': _msg('c', '<c@x>')})
    fake.flagged = {'12'}  # flagged \Deleted by another client; must survive
    matches = _preview(fake, ['10', '11'])
    monkeypatch.setattr(imap_common, 'connect', lambda account: fake)
    deleted, skipped = imap_delete.delete_confirmed({}, 'INBOX', fake.uidvalidity, matches,
                                                    open(os.devnull, 'w'))
    assert (deleted, skipped) == (2, 0)
    assert fake.expunged == {'10', '11'}
    assert '12' in fake.messages


def test_delete_skips_messages_changed_since_preview(monkeypatch):
    fake = FakeIMAP({'10': _msg('a', '<a@x>'), '11': _msg('b', '<b@x>')})
    matches = _preview(fake, ['10', '11'])
    fake.messages['11'] = _msg('different', '<other@x>')  # UID reused / message replaced
    monkeypatch.setattr(imap_common, 'connect', lambda account: fake)
    deleted, skipped = imap_delete.delete_confirmed({}, 'INBOX', fake.uidvalidity, matches,
                                                    open(os.devnull, 'w'))
    assert (deleted, skipped) == (1, 1)
    assert fake.expunged == {'10'}


def test_delete_aborts_on_uidvalidity_change(monkeypatch):
    fake = FakeIMAP({'10': _msg('a', '<a@x>')})
    matches = _preview(fake, ['10'])
    monkeypatch.setattr(imap_common, 'connect', lambda account: fake)
    with pytest.raises(SystemExit):
        imap_delete.delete_confirmed({}, 'INBOX', 'stale', matches, open(os.devnull, 'w'))
    assert fake.expunged == set()
    assert fake.flagged == set()


def test_delete_refuses_without_uidplus(monkeypatch):
    fake = FakeIMAP({'10': _msg('a', '<a@x>')}, caps={'IMAP4REV1'})
    matches = _preview(fake, ['10'])
    monkeypatch.setattr(imap_common, 'connect', lambda account: fake)
    with pytest.raises(SystemExit):
        imap_delete.delete_confirmed({}, 'INBOX', fake.uidvalidity, matches, open(os.devnull, 'w'))
    assert fake.expunged == set()


def test_gmail_warning_for_label_folder():
    fake = FakeIMAP({})
    assert 'only removes that label' in (imap_delete.gmail_warning(fake, 'INBOX') or '')
    assert 'FOREVER' in (imap_delete.gmail_warning(fake, '[Gmail]/Trash') or '')
