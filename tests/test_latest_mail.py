import os
import sys
from email.message import EmailMessage

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import latest_mail
from fake_imap import FakeIMAP


def _msg(subject, body):
    m = EmailMessage()
    m['Subject'] = subject
    m['From'] = 'alice@example.com'
    m['To'] = 'bob@example.com'
    m['Date'] = 'Mon, 05 Oct 2026 10:00:00 +0530'
    m['Message-ID'] = f'<{subject.replace(" ", "")}@x>'
    m.set_content(body)
    return m


def test_fetch_latest_returns_newest_first_and_limits():
    fake = FakeIMAP({
        '1': _msg('One', 'body one'),
        '2': _msg('Two', 'body two'),
        '3': _msg('Three', 'body three'),
    })
    uidvalidity, messages = latest_mail.fetch_latest(fake, 2, 'INBOX')
    assert uidvalidity == '7'
    assert [uid for uid, _ in messages] == ['3', '2']
    assert b'body three' in messages[0][1]


def test_fetch_latest_count_larger_than_mailbox():
    fake = FakeIMAP({'1': _msg('One', 'body one'), '2': _msg('Two', 'body two')})
    _, messages = latest_mail.fetch_latest(fake, 10, 'INBOX')
    assert [uid for uid, _ in messages] == ['2', '1']


def test_message_to_dict_has_metadata_and_body():
    raw = _msg('Hello', 'Hello body').as_bytes()
    item = latest_mail.message_to_dict('7', raw, 'personal', 'INBOX', '9')
    assert item['account'] == 'personal'
    assert item['uid'] == '7'
    assert item['uidvalidity'] == '9'
    assert item['headers']['Subject'] == 'Hello'
    assert 'Hello body' in item['body']
    assert item['attachments'] == []


def test_format_message_includes_headers_and_body():
    raw = _msg('Hello', 'Hello body').as_bytes()
    text = latest_mail.format_message(1, '7', raw)
    assert '[1] UID 7' in text
    assert 'Subject:    Hello' in text
    assert 'From:       alice@example.com' in text
    assert 'Hello body' in text
