import os
import sys
from email.message import EmailMessage

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import read_mail


def test_html_to_text():
    raw_html = "<p>Hello <b>world</b>!</p><p>This is a test.</p>"
    text = read_mail.html_to_text(raw_html)
    assert "world" in text
    assert "test" in text


def test_parse_message_parts_plaintext():
    msg = EmailMessage()
    msg['Subject'] = 'Test Subject'
    msg['From'] = 'alice@example.com'
    msg['To'] = 'bob@example.com'
    msg.set_content('Hello, this is a plaintext email message.')

    parts = read_mail.parse_message_parts(msg)
    assert 'plaintext email message' in parts['text']
    assert 'plaintext email message' in parts['rendered']
    assert len(parts['attachments']) == 0


def test_parse_message_parts_multipart_html_fallback():
    msg = EmailMessage()
    msg['Subject'] = 'HTML Only'
    msg['From'] = 'alice@example.com'
    msg['To'] = 'bob@example.com'
    msg.add_alternative('<h1>Greetings</h1><p>From HTML world.</p>', subtype='html')

    parts = read_mail.parse_message_parts(msg)
    assert 'Greetings' in parts['rendered']
    assert len(parts['attachments']) == 0


def test_parse_message_parts_with_attachment():
    msg = EmailMessage()
    msg['Subject'] = 'With Attachment'
    msg.set_content('See attached file.')
    msg.add_attachment(b'fake pdf content', maintype='application', subtype='pdf', filename='report.pdf')

    parts = read_mail.parse_message_parts(msg)
    assert len(parts['attachments']) == 1
    assert parts['attachments'][0]['filename'] == 'report.pdf'
    assert parts['attachments'][0]['size'] == len(b'fake pdf content')


def test_default_folder_gmail_vs_other():
    sys.path.insert(0, os.path.dirname(__file__))
    from fake_imap import FakeIMAP

    gmail = FakeIMAP({}, caps={'IMAP4REV1', 'X-GM-EXT-1'})
    other = FakeIMAP({}, caps={'IMAP4REV1'})
    assert read_mail.default_folder(gmail) == '[Gmail]/All Mail'
    assert read_mail.default_folder(other) == 'INBOX'


def test_resolve_uid_numeric_and_msgid():
    sys.path.insert(0, os.path.dirname(__file__))
    from fake_imap import FakeIMAP

    msg = EmailMessage()
    msg['Subject'] = 'Hello'
    msg['From'] = 'alice@example.com'
    msg['Date'] = 'Mon, 01 Jan 2026 10:00:00 +0000'
    msg['Message-ID'] = '<abc@example.com>'
    msg.set_content('Body')

    imap = FakeIMAP({'42': msg})
    assert read_mail.resolve_uid(imap, '42', '[Gmail]/All Mail') == '42'
    assert read_mail.resolve_uid(imap, '<abc@example.com>', '[Gmail]/All Mail') == '42'


def test_fetch_thread_uids_works_on_non_gmail():
    sys.path.insert(0, os.path.dirname(__file__))
    from fake_imap import FakeIMAP

    root = EmailMessage()
    root['Subject'] = 'Topic'
    root['From'] = 'alice@example.com'
    root['Date'] = 'Mon, 01 Jan 2026 10:00:00 +0000'
    root['Message-ID'] = '<root@example.com>'
    root.set_content('Root')

    reply = EmailMessage()
    reply['Subject'] = 'Re: Topic'
    reply['From'] = 'bob@example.com'
    reply['Date'] = 'Mon, 01 Jan 2026 11:00:00 +0000'
    reply['Message-ID'] = '<reply@example.com>'
    reply['In-Reply-To'] = '<root@example.com>'
    reply['References'] = '<root@example.com>'
    reply.set_content('Reply')

    imap = FakeIMAP({'10': root, '11': reply}, caps={'IMAP4REV1'})
    assert read_mail.fetch_thread_uids(imap, '11', folder='INBOX') == ['10', '11']
