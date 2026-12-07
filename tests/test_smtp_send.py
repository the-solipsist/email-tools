import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import smtp_send


def test_parse_md_message_rfc822():
    md = """To: recipient@example.com
Subject: Test Subject
Cc: cc@example.com

Hello, this is the body.
"""
    headers, body = smtp_send.parse_md_message(md)
    assert headers['to'] == 'recipient@example.com'
    assert headers['subject'] == 'Test Subject'
    assert headers['cc'] == 'cc@example.com'
    assert body == 'Hello, this is the body.'


def test_parse_md_message_yaml_frontmatter():
    md = """---
to: recipient@example.com
subject: YAML Subject
---

Body starts here.
"""
    headers, body = smtp_send.parse_md_message(md)
    assert headers['to'] == 'recipient@example.com'
    assert headers['subject'] == 'YAML Subject'
    assert body == 'Body starts here.'


def test_split_smtp():
    scheme, user, pw, host, port = smtp_send.split_smtp('smtps+plain://alice:secret@smtp.gmail.com:465')
    assert scheme == 'smtps+plain'
    assert user == 'alice'
    assert pw == 'secret'
    assert host == 'smtp.gmail.com'
    assert port == 465


def test_parse_parent_email():
    with tempfile.NamedTemporaryFile('w', suffix='.eml', delete=False) as f:
        f.write("From: sender@example.com\n")
        f.write("To: recipient@example.com\n")
        f.write("Subject: Original Subject\n")
        f.write("Message-ID: <msg-123@example.com>\n")
        f.write("Date: Wed, 18 Sep 2026 12:00:00 +0530\n")
        f.write("\n")
        f.write("Original body message\n")
        temp_path = f.name

    try:
        reply_meta = smtp_send.parse_parent_email(temp_path)
        assert reply_meta['message_id'] == '<msg-123@example.com>'
        assert reply_meta['subject'] == 'Re: Original Subject'
        assert 'sender@example.com' in reply_meta['to']
        assert reply_meta['body'] == 'Original body message'
    finally:
        os.unlink(temp_path)


def test_looks_like_html():
    assert smtp_send.looks_like_html('<!DOCTYPE html><html></html>')
    assert smtp_send.looks_like_html('  <html lang="en"><body></body></html>')
    assert not smtp_send.looks_like_html('Hello **there**')
    assert not smtp_send.looks_like_html('<p>inline html in markdown</p>')


def test_build_message_html_passthrough():
    html = '<html><body><p>Hello <b>there</b></p></body></html>'
    msg = smtp_send.build_message({'from': 'me@example.com'}, None, ['a@example.com'], [], [],
                                  'S', html, [], None, None, is_html=True)
    parts = {p.get_content_type(): p.get_content() for p in msg.iter_parts()}
    assert parts['text/html'].strip() == html
    assert 'Hello there' in parts['text/plain']


def test_resolve_account_from_must_match_exactly():
    import pytest
    accounts = {
        'personal@gmail.com': {'from': 'Me <personal@gmail.com>', 'outgoing': 'smtps://x'},
        'work': {'from': 'Me <me@work.org>', 'outgoing': 'smtps://y'},
    }
    assert smtp_send.resolve_account(accounts, from_addr='Me <me@work.org>')[0] == 'work'
    assert smtp_send.resolve_account(accounts, from_addr='personal@gmail.com')[0] == 'personal@gmail.com'
    with pytest.raises(SystemExit):
        smtp_send.resolve_account(accounts, from_addr='me@work')  # substring no longer accepted
    with pytest.raises(SystemExit):
        smtp_send.resolve_account(accounts, account_name='nosuch')


def test_build_message_markdown_line_breaks():
    sig_plain = 'Yours sincerely,\nAlice Example\nalice@example.org'
    sig_backslash = 'Yours sincerely,\\\nAlice Example\\\nalice@example.org'
    for body in (sig_plain, sig_backslash):
        msg = smtp_send.build_message({'from': 'me@example.com'}, None, ['a@example.com'], [], [],
                                      'S', body, [], None, None)
        parts = {p.get_content_type(): p.get_content() for p in msg.iter_parts()}
        html = parts['text/html']
        assert html.count('<br') == 2
        assert '<br />\n<br />' not in html
        assert '\\' not in parts['text/plain']


def test_parse_reply_spec():
    assert smtp_send.parse_reply_spec('work:42') == ('uid', 'work', '42', None)
    assert smtp_send.parse_reply_spec('work:42:[Gmail]/All Mail') == (
        'uid', 'work', '42', '[Gmail]/All Mail')
    assert smtp_send.parse_reply_spec('<abc@mail.gmail.com>') == (
        'msgid', None, '<abc@mail.gmail.com>', None)
    assert smtp_send.parse_reply_spec('work:<abc@mail.gmail.com>') == (
        'msgid', 'work', '<abc@mail.gmail.com>', None)
    assert smtp_send.parse_reply_spec('work:<abc@mail.gmail.com>:[Gmail]/Sent Mail') == (
        'msgid', 'work', '<abc@mail.gmail.com>', '[Gmail]/Sent Mail')
    assert smtp_send.parse_reply_spec('/nonexistent/file.eml') is None


def test_build_message_sets_message_id():
    msg = smtp_send.build_message({'from': 'Alice Example <alice@example.org>'}, None,
                                  ['a@example.com'], [], [], 'S', 'Hi', [], None, None)
    mid = msg['Message-ID']
    assert mid is not None
    assert mid.startswith('<') and mid.endswith('@example.org>')


def test_merge_reply_all_cc():
    out = smtp_send.merge_reply_all_cc(
        to_list=['Alice Example <alice@example.com>'],
        cc_list=['legal@example.com'],
        parent_recipients=[
            'Alice <ALICE@example.com>',
            'Me Example <me@example.org>',
            'Bob Example <bob@example.com>',
        ],
        self_from='me@example.org',
    )
    assert out == ['legal@example.com', 'Bob Example <bob@example.com>']


def test_parse_address_list_preserves_commas_in_names():
    got = smtp_send.parse_address_list('"Doe, Jane" <jane@example.com>, Bob Example <bob@example.com>')
    assert got == ['"Doe, Jane" <jane@example.com>', 'Bob Example <bob@example.com>']


def test_resolve_reply_to_self_sent_message():
    parent = {
        'from': 'Me Example <me@example.org>',
        'to': ['Me Example <me@example.org>'],
        'parent_to': ['Alice Example <alice@example.com>'],
        'parent_cc': ['Bob Example <bob@example.com>'],
    }
    assert smtp_send.resolve_reply_to(parent, self_from='me@example.org') == [
        'Alice Example <alice@example.com>'
    ]
    assert smtp_send.resolve_reply_to(parent, self_from='other@example.org') == [
        'Me Example <me@example.org>'
    ]


def test_build_message_sets_local_date():
    msg = smtp_send.build_message({'from': 'me@example.org'}, None,
                                  ['a@example.com'], [], [], 'S', 'Hi', [], None, None)
    assert msg['Date'] is not None
    assert not msg['Date'].endswith('-0000')


def test_mentions_attachment_ignores_quoted_lines():
    assert smtp_send.mentions_attachment('Please find attached the invoice.')
    assert smtp_send.mentions_attachment('PFA the report.')
    assert not smtp_send.mentions_attachment('Sounds good, thanks!\n\n> Please find attached the file.')


def test_check_send_safety():
    # Self-only To
    issues = smtp_send.check_send_safety(
        ['me@example.org'], 0, 'Hi', [], self_from='Me <me@example.org>',
    )
    assert any('yourself' in i for i in issues)
    assert smtp_send.check_send_safety(
        ['me@example.org'], 0, 'Hi', [], self_from='Me <me@example.org>', allow_self=True,
    ) == []

    # Forgot attachment
    issues = smtp_send.check_send_safety(
        ['alice@example.com'], 0, 'See the attached PDF.', [], self_from='me@example.org',
    )
    assert any('attachment' in i for i in issues)
    assert smtp_send.check_send_safety(
        ['alice@example.com'], 0, 'See the attached PDF.', ['/tmp/x.pdf'], self_from='me@example.org',
    ) == []

    # Reply-all blast radius (>5 auto-added Cc)
    issues = smtp_send.check_send_safety(
        ['alice@example.com'], 6, 'Hi', [], self_from='me@example.org',
    )
    assert any('reply-all' in i for i in issues)
    assert smtp_send.check_send_safety(
        ['alice@example.com'], 6, 'Hi', [], self_from='me@example.org', confirm_many=True,
    ) == []


def test_save_to_drafts(monkeypatch):
    import imap_common

    appended = []

    class DraftIMAP:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def list(self):
            return 'OK', [b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"']

        def append(self, mailbox, flags, date_time, message):
            appended.append((mailbox, flags, message))
            return 'OK', [b'APPEND completed']

    monkeypatch.setattr(imap_common, 'connect', lambda acct: DraftIMAP())
    msg = smtp_send.build_message({'from': 'me@example.org'}, None,
                                  ['a@example.com'], [], [], 'Draft', 'Hello', [], None, None)
    folder = smtp_send.save_to_drafts({'source': 'imaps://u@imap.gmail.com'}, msg)
    assert folder == '[Gmail]/Drafts'
    assert len(appended) == 1
    assert appended[0][0] == '"[Gmail]/Drafts"'
    assert '\\Draft' in appended[0][1]
    assert b'\r\n' in appended[0][2]
    assert b'\n' not in appended[0][2].replace(b'\r\n', b'')


def test_build_message_markdown_wraps_html5_document():
    msg = smtp_send.build_message(
        {'from': 'me@example.org'}, None, ['a@example.com'], [], [],
        'S', 'Hello **world**', [], None, None,
        quote_md='On Mon, Alice wrote:\n\n> Hi there',
    )
    parts = {p.get_content_type(): p.get_content() for p in msg.iter_parts()}
    html = parts['text/html']
    assert html.startswith('<!DOCTYPE html>\n<html lang="en">')
    assert '<meta charset="utf-8">' in html
    assert '<meta name="viewport"' in html
    assert '<body>' in html and '</body>' in html
    assert html.index('gmail_quote') < html.index('</body>')


def test_connect_smtp_uses_verified_ssl_context(monkeypatch):
    import smtplib
    import ssl

    seen = []

    class FakeSSL:
        def __init__(self, host, port, context=None):
            seen.append(('ssl', host, port, context))

    class FakePlain:
        def __init__(self, host, port):
            seen.append(('plain', host, port, None))

        def starttls(self, context=None):
            seen.append(('starttls', None, None, context))

    monkeypatch.setattr(smtplib, 'SMTP_SSL', FakeSSL)
    monkeypatch.setattr(smtplib, 'SMTP', FakePlain)

    smtp_send.connect_smtp('smtp.example.com', 465, 'smtps+plain')
    smtp_send.connect_smtp('smtp.example.com', 587, 'smtp+plain')

    ssl_ctx = seen[0][3]
    starttls_ctx = seen[2][3]
    for ctx in (ssl_ctx, starttls_ctx):
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.check_hostname is True
        assert ctx.verify_mode == ssl.CERT_REQUIRED


def test_markdown_to_plain_email_formatting():
    md = (
        '# Main Title\n\n'
        'Here is **bold**, *italic*, and `code`, plus a [link](https://example.com/a) '
        'and a [repeat](https://example.com/a), bare <https://example.org>, '
        'and email <alice@example.org>.\n\n'
        '## Details\n\n'
        '| Col A | Col B |\n'
        '|---|---|\n'
        '| foo | bar |\n\n'
        '> Quoted text with **emphasis**.\n\n'
        'Regards,\n'
        'Alice'
    )
    plain = smtp_send.markdown_to_plain(md)
    assert 'Main Title\n==========' in plain
    assert 'Details\n-------' in plain
    assert '*bold*' in plain and '**bold**' not in plain
    assert '_italic_' in plain
    assert '`code`' in plain
    assert 'link [1]' in plain and 'repeat [1]' in plain
    assert '[1]: https://example.com/a' in plain
    assert '<https://example.org>' in plain
    assert '<alice@example.org>' in plain and 'mailto:' not in plain
    assert '|' not in plain and 'Col A' in plain and 'foo' in plain
    assert '> Quoted text with *emphasis*.' in plain
    assert 'Regards,\nAlice' in plain


def test_pgp_encrypt_message_strips_bcc_and_wraps_rfc3156(monkeypatch):
    import subprocess
    from email.message import EmailMessage, Message

    msg = EmailMessage()
    msg['From'] = 'Alice <alice@example.com>'
    msg['To'] = 'Bob <bob@example.com>'
    msg['Bcc'] = 'Secret <secret@example.com>'
    msg['Subject'] = 'Confidential'
    msg.set_content('Top secret body')

    calls = []

    def fake_run(cmd, input=None, capture_output=False):
        calls.append((cmd, input))
        return subprocess.CompletedProcess(
            cmd, 0, stdout=b'-----BEGIN PGP MESSAGE-----\nFAKE\n-----END PGP MESSAGE-----\n',
            stderr=b'',
        )

    monkeypatch.setattr(subprocess, 'run', fake_run)
    outer = smtp_send.pgp_encrypt_message(
        msg, ['Bob <bob@example.com>', 'Secret <secret@example.com>'],
    )

    assert len(calls) == 1
    cmd, inner_bytes = calls[0]
    assert '--recipient' in cmd and 'bob@example.com' in cmd and 'secret@example.com' in cmd
    assert isinstance(inner_bytes, bytes)
    assert b'Bcc:' not in inner_bytes
    assert b'Top secret body' in inner_bytes

    assert outer.get_content_type() == 'multipart/encrypted'
    assert outer.get_param('protocol') == 'application/pgp-encrypted'
    assert outer['Bcc'] is None
    assert outer['Subject'] == 'Confidential'
    parts = outer.get_payload()
    assert isinstance(parts, list) and len(parts) == 2
    assert isinstance(parts[0], Message) and isinstance(parts[1], Message)
    assert parts[0].get_content_type() == 'application/pgp-encrypted'
    assert parts[1].get_content_type() == 'application/octet-stream'
    payload1 = parts[1].get_payload()
    assert isinstance(payload1, str) and 'BEGIN PGP MESSAGE' in payload1


def test_signature_separator_preserved_in_plain_and_html():
    md = 'See [site](https://example.org).\n\nRegards,\n\n-- \nAlice\n'
    plain = smtp_send.markdown_to_plain(md)
    html = smtp_send.markdown_to_html(md)
    assert '\n-- \nAlice\n' in plain
    assert plain.index('[1]: https://example.org') < plain.index('-- \nAlice')
    assert '<p>--<br />\nAlice</p>' in html


def test_build_message_wraps_html_signature_multi_client():
    md = 'Hello!\n\n> Quoted -- \n> Still quoted\n\nRegards,\n\n-- \nAlice\nExample Org'
    msg = smtp_send.build_message(
        {'from': 'alice@example.com'}, None, ['bob@example.com'], [], [],
        'Hi', md, [], None, None,
    )
    parts = {p.get_content_type(): p.get_content() for p in msg.iter_parts()}
    html = parts['text/html']
    plain = parts['text/plain']
    assert 'class="gmail_signature moz-signature protonmail_signature_block"' in html
    assert 'data-smartmail="gmail_signature"' in html
    assert html.count('gmail_signature') == 2  # class token + data-smartmail value
    assert '\n-- \nAlice\nExample Org' in plain


def test_parse_parent_email_strips_plaintext_and_html_signatures():
    # 1. Plaintext parent with RFC 3676 signature above a quoted reply
    with tempfile.NamedTemporaryFile('w', suffix='.eml', delete=False) as f:
        f.write('From: alice@example.com\n')
        f.write('To: bob@example.com\n')
        f.write('Subject: Topic\n')
        f.write('Message-ID: <p1@example.com>\n')
        f.write('Date: Wed, 18 Sep 2026 12:00:00 +0530\n\n')
        f.write('Main reply text.\n\n-- \nAlice Smith\nExample Org\n\n'
                '<bob@example.com> [2026-09-18 11:00 +0530]:\n\n> Earlier line\n')
        plain_path = f.name

    # 2. HTML-only parent with Gmail + Thunderbird signature containers
    with tempfile.NamedTemporaryFile('w', suffix='.eml', delete=False) as f:
        f.write('From: alice@example.com\n')
        f.write('To: bob@example.com\n')
        f.write('Subject: Topic HTML\n')
        f.write('Message-ID: <p2@example.com>\n')
        f.write('Date: Wed, 18 Sep 2026 12:00:00 +0530\n')
        f.write('Content-Type: text/html; charset="utf-8"\n\n')
        f.write('<html><body><p>HTML body line.</p>'
                '<div dir="ltr" class="gmail_signature" data-smartmail="gmail_signature">'
                '<div><p>--</p><p>Alice Sig</p></div></div>'
                '<pre class="moz-signature">-- \nTB Sig</pre>'
                '</body></html>\n')
        html_path = f.name

    try:
        meta1 = smtp_send.parse_parent_email(plain_path)
        assert 'Main reply text.' in meta1['body']
        assert 'Alice Smith' not in meta1['body']
        assert '> Earlier line' in meta1['body']

        meta2 = smtp_send.parse_parent_email(html_path)
        assert 'HTML body line.' in meta2['body']
        assert 'Alice Sig' not in meta2['body']
        assert 'TB Sig' not in meta2['body']
    finally:
        os.unlink(plain_path)
        os.unlink(html_path)
