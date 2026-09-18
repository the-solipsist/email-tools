import os
import sys
import tempfile
from email.message import EmailMessage

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import maildir_search


def test_is_maildir_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        assert not maildir_search.is_maildir_path(tmpdir)
        os.makedirs(os.path.join(tmpdir, 'cur'))
        os.makedirs(os.path.join(tmpdir, 'new'))
        assert maildir_search.is_maildir_path(tmpdir)


def test_match_and_extract_body():
    msg = EmailMessage()
    msg['Subject'] = 'Important Meeting Update'
    msg['From'] = 'boss@company.com'
    msg['Date'] = 'Thu, 15 Sep 2026 10:00:00 +0000'
    msg.set_content('Please bring your budget proposal.')

    # Subject match
    assert maildir_search.match(msg, subject='meeting', from_=None, body=None, since=None, until=None)
    # Negative subject match
    assert not maildir_search.match(msg, subject='dinner', from_=None, body=None, since=None, until=None)
    # From match
    assert maildir_search.match(msg, subject=None, from_='boss', body=None, since=None, until=None)
    # Body match
    assert maildir_search.match(msg, subject=None, from_=None, body='budget', since=None, until=None)
    # Since / until year
    assert maildir_search.match(msg, subject=None, from_=None, body=None, since=2025, until=2027)
    assert not maildir_search.match(msg, subject=None, from_=None, body=None, since=2027, until=None)
