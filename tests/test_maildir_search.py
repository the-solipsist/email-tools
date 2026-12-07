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


def test_match_recipient_and_threading_headers():
    msg = EmailMessage()
    msg['Subject'] = 'Re: Important Meeting'
    msg['From'] = 'boss@company.example'
    msg['To'] = 'Me <me@example.com>'
    msg['Cc'] = 'Team <team@example.com>'
    msg['Message-ID'] = '<reply@example.com>'
    msg['In-Reply-To'] = '<root@example.com>'
    msg['References'] = '<root@example.com>'
    msg['Date'] = 'Thu, 15 Sep 2026 10:00:00 +0000'
    msg.set_content('body')

    assert maildir_search.match(msg, None, None, None, None, None, to='me@example')
    assert maildir_search.match(msg, None, None, None, None, None, cc='team@example')
    assert maildir_search.match(msg, None, None, None, None, None, message_id='reply@example.com')
    assert maildir_search.match(msg, None, None, None, None, None, in_reply_to='<root@example.com>')
    assert maildir_search.match(msg, None, None, None, None, None, references='root@example.com')
    assert not maildir_search.match(msg, None, None, None, None, None, message_id='other@example.com')


def _write_eml(path, subject, message_id, date, references=None, in_reply_to=None):
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = 'a@example.com'
    msg['Date'] = date
    msg['Message-ID'] = message_id
    if references:
        msg['References'] = references
    if in_reply_to:
        msg['In-Reply-To'] = in_reply_to
    msg.set_content(subject)
    with open(path, 'wb') as fh:
        fh.write(msg.as_bytes())


def test_collect_thread_links_references():
    with tempfile.TemporaryDirectory() as tmpdir:
        _write_eml(os.path.join(tmpdir, 'root.eml'), 'root', '<root@x>',
                   'Mon, 05 Oct 2026 09:00:00 +0000')
        _write_eml(os.path.join(tmpdir, 'reply1.eml'), 'reply 1', '<r1@x>',
                   'Mon, 05 Oct 2026 10:00:00 +0000',
                   references='<root@x>', in_reply_to='<root@x>')
        _write_eml(os.path.join(tmpdir, 'reply2.eml'), 'reply 2', '<r2@x>',
                   'Mon, 05 Oct 2026 11:00:00 +0000',
                   references='<root@x> <r1@x>')
        _write_eml(os.path.join(tmpdir, 'other.eml'), 'other', '<other@x>',
                   'Mon, 05 Oct 2026 12:00:00 +0000')

        thread = maildir_search.collect_thread(tmpdir, '<root@x>')
        assert [rec['message_id'] for rec in thread] == ['<root@x>', '<r1@x>', '<r2@x>']

        # A middle message finds the same component, and a path works as the seed.
        assert [rec['message_id'] for rec in maildir_search.collect_thread(tmpdir, 'r2@x')] == \
            ['<root@x>', '<r1@x>', '<r2@x>']
        assert [rec['message_id'] for rec in maildir_search.collect_thread(
            tmpdir, os.path.join(tmpdir, 'reply1.eml'))] == ['<root@x>', '<r1@x>', '<r2@x>']


def test_collect_thread_with_missing_root():
    """Replies still group when the root message itself is not in the store."""
    with tempfile.TemporaryDirectory() as tmpdir:
        _write_eml(os.path.join(tmpdir, 'reply1.eml'), 'reply 1', '<r1@x>',
                   'Mon, 05 Oct 2026 10:00:00 +0000',
                   references='<missing-root@x>', in_reply_to='<missing-root@x>')
        _write_eml(os.path.join(tmpdir, 'reply2.eml'), 'reply 2', '<r2@x>',
                   'Mon, 05 Oct 2026 11:00:00 +0000',
                   references='<missing-root@x>')

        thread = maildir_search.collect_thread(tmpdir, '<missing-root@x>')
        assert [rec['message_id'] for rec in thread] == ['<r1@x>', '<r2@x>']
