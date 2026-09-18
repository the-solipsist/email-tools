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
