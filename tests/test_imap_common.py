import datetime as dt
import os
import sys
from email.message import EmailMessage

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import imap_common as ic
from fake_imap import FakeIMAP


def _msg(subject, frm, body, date='Mon, 05 Oct 2026 10:00:00 +0530'):
    m = EmailMessage()
    m['Subject'] = subject
    m['From'] = frm
    m['Date'] = date
    m['Message-ID'] = f'<{subject.replace(" ", "")}@x>'
    m.set_content(body)
    return m


def test_split_source_imaps():
    scheme, user, password, host, port, query = ic.split_source(
        'imaps://user%40example.com:secret@imap.example.com:993')
    assert (scheme, user, password, host, port, query) == (
        'imaps', 'user@example.com', 'secret', 'imap.example.com', 993, {})


def test_chunks():
    assert list(ic.chunks(list(range(5)), 2)) == [[0, 1], [2, 3], [4]]


def test_is_plain():
    assert ic.is_plain('booking id')
    assert ic.is_plain('irctc.co.in')
    assert ic.is_plain('नमस्ते')  # combining marks are not regex syntax
    assert not ic.is_plain(r'NU\d+')
    assert not ic.is_plain('a|b')
    assert not ic.is_plain('नमस्ते', ascii_only=True)


def test_build_search_gmail_uses_utf8_raw_literal():
    criteria, literal, body_on_server = ic.build_search(
        True, subject='Invoice', from_='makemytrip', body='नमस्ते',
        since=dt.date(2026, 10, 5))
    assert criteria == ['SINCE', '03-Oct-2026', 'X-GM-RAW']
    assert literal == 'subject:"Invoice" from:"makemytrip" "नमस्ते"'.encode()
    assert body_on_server


def test_build_search_regex_body_stays_client_side():
    criteria, literal, body_on_server = ic.build_search(True, body=r'NU\d+')
    assert (criteria, literal, body_on_server) == ([], None, False)


def test_build_search_non_gmail_ascii_only():
    criteria, literal, _ = ic.build_search(False, subject='café', from_='irctc')
    assert criteria == ['FROM', '"irctc"'] and literal is None


def test_iter_fetch_uid_before_and_after_literal():
    data = [(b'1 (UID 42 BODY[] {3}', b'abc'), b')',
            (b'2 (BODY[] {3}', b'def'), b' UID 43)']
    assert list(ic.iter_fetch(data)) == [('42', b'abc'), ('43', b'def')]


def test_list_and_special_folders():
    fake = FakeIMAP({})
    assert ic.find_special_folder(fake, '\\Sent') == '[Gmail]/Sent Mail'
    assert ic.find_special_folder(fake, '\\All') == '[Gmail]/All Mail'
    assert ic.find_special_folder(fake, '\\Junk') is None


def test_search_filters_and_returns_uids():
    fake = FakeIMAP({
        '5': _msg('Invoice 1', 'Shop <a@shop.com>', 'order NU123'),
        '6': _msg('Invoice 2', 'Other <b@x.com>', 'order NU456'),
        '7': _msg('Hello', 'Shop <a@shop.com>', 'no number', date='Mon, 01 Jan 2024 10:00:00 +0000'),
    })
    hits = ic.search(fake, subject='invoice', from_='shop', body=r'NU\d+')
    assert [uid for uid, _ in hits] == ['5']
    hits = ic.search(fake, from_='shop', since=dt.date(2026, 1, 1), tz=dt.timezone.utc)
    assert [uid for uid, _ in hits] == ['5']
    # plain body on Gmail is trusted to the server (no client-side body filter)
    _args, literal = fake.searches[0]
    assert literal == b'subject:"invoice" from:"shop"'


def test_search_limit():
    fake = FakeIMAP({str(i): _msg(f'm{i}', 'a@x', 'b') for i in range(1, 6)})
    assert len(ic.search(fake, from_='a@x', limit=2)) == 2


def test_build_search_gmail_query_passed_verbatim():
    criteria, literal, body_on_server = ic.build_search(
        True, query='has:attachment larger:5M from:(a@x.com OR b@y.com)',
        since=dt.date(2026, 10, 5))
    assert criteria == ['SINCE', '03-Oct-2026', 'X-GM-RAW']
    assert literal == b'has:attachment larger:5M from:(a@x.com OR b@y.com)'
    assert body_on_server is False


def test_build_search_query_ignored_on_non_gmail():
    assert ic.build_search(False, query='is:unread') == ([], None, False)


def test_search_with_query_uses_raw_literal():
    fake = FakeIMAP({'9': _msg('Invoice', 'a@x', 'body')})
    hits = ic.search(fake, query='-label:Work newer_than:7d')
    assert [uid for uid, _ in hits] == ['9']
    args, literal = fake.searches[0]
    assert args == ('CHARSET', 'UTF-8', 'X-GM-RAW')
    assert literal == b'-label:Work newer_than:7d'


def test_search_query_ignored_for_non_gmail_account():
    fake = FakeIMAP({'9': _msg('Invoice', 'a@x', 'body')}, caps={'IMAP4REV1'})
    assert [uid for uid, _ in ic.search(fake, query='is:unread')] == ['9']
    _args, literal = fake.searches[0]
    assert literal is None


def test_build_search_header_filters_non_gmail():
    criteria, literal, body_on_server = ic.build_search(
        False, to='me@example.com', cc='you@example.com',
        message_id='<a@x>', in_reply_to='b@x', references='<c@x>')
    assert criteria == [
        'TO', '"me@example.com"', 'CC', '"you@example.com"',
        'HEADER', 'Message-ID', '"<a@x>"',
        'HEADER', 'In-Reply-To', '"<b@x>"',
        'HEADER', 'References', '"<c@x>"',
    ]
    assert literal is None and body_on_server is False


def test_build_search_header_filters_gmail():
    criteria, literal, _ = ic.build_search(
        True, to='me@example.com', cc='you@example.com', message_id='<a@x>',
        in_reply_to='<b@x>', references='<c@x>')
    assert literal == b'to:"me@example.com" cc:"you@example.com" rfc822msgid:a@x'
    # Gmail resolves In-Reply-To/References through X-GM-THRID in search().
    assert criteria == ['X-GM-RAW']


def test_message_id_helpers():
    assert ic.bare_message_id(' <a@x> ') == 'a@x'
    assert ic.message_ids_in('<a@x> <b@y>') == ['a@x', 'b@y']
    assert ic.message_ids_in('a@x b@y') == ['a@x', 'b@y']
    assert ic.message_id_in('<a@x> <b@y>', 'b@y')
    assert not ic.message_id_in('<ab@x>', 'b@x')


def test_header_matches_recipient_and_threading_headers():
    msg = _msg('Re: Hello', 'A <a@x>', 'body')
    msg['To'] = 'Me <me@x>'
    msg['Cc'] = 'You <you@x>'
    msg['In-Reply-To'] = '<root@x>'
    msg['References'] = '<root@x> <mid@x>'
    assert ic.header_matches(msg, to='me@x')
    assert ic.header_matches(msg, cc='you@x')
    assert ic.header_matches(msg, in_reply_to='<root@x>')
    assert ic.header_matches(msg, references='mid@x')
    assert ic.header_matches(msg, references='root@x')
    assert not ic.header_matches(msg, references='absent@x')
    assert not ic.header_matches(msg, to='other@x')


def test_search_with_header_filters_non_gmail():
    fake = FakeIMAP({
        '1': _msg('one', 'a@x', 'b'),
        '2': _msg('two', 'a@x', 'b'),
    }, caps={'IMAP4REV1'})
    fake.messages['1']['To'] = 'Me <me@x>'
    fake.messages['2']['To'] = 'Other <other@x>'
    hits = ic.search(fake, to='me@x')
    assert [uid for uid, _ in hits] == ['1']


def test_search_references_on_gmail_uses_thread():
    root = _msg('root', 'a@x', 'b', date='Mon, 05 Oct 2026 09:00:00 +0000')
    reply = _msg('reply', 'b@x', 'b', date='Mon, 05 Oct 2026 10:00:00 +0000')
    other = _msg('other', 'c@x', 'b', date='Mon, 05 Oct 2026 11:00:00 +0000')
    reply['References'] = root['Message-ID']
    reply['In-Reply-To'] = root['Message-ID']
    fake = FakeIMAP({'20': root, '21': reply, '22': other},
                    thread_ids={'20': '900', '21': '900', '22': '901'})

    hits = ic.search(fake, references='<root@x>', folder='INBOX')
    assert [uid for uid, _ in hits] == ['21']

    hits = ic.search(fake, in_reply_to='<root@x>', folder='INBOX')
    assert [uid for uid, _ in hits] == ['21']


def test_fetch_thread_gmail_uses_x_gm_thrid():
    fake = FakeIMAP({
        '5': _msg('root', 'a@x', 'b', date='Mon, 05 Oct 2026 09:00:00 +0000'),
        '6': _msg('reply', 'b@x', 'b', date='Mon, 05 Oct 2026 11:00:00 +0000'),
        '7': _msg('other', 'c@x', 'b', date='Mon, 05 Oct 2026 10:00:00 +0000'),
    }, thread_ids={'5': '900', '6': '900', '7': '901'})
    label, folder, pairs = ic.fetch_thread(fake, 'INBOX', uid='5')
    assert label == 'X-GM-THRID 900'
    assert folder == '[Gmail]/All Mail'
    assert [uid for uid, _ in pairs] == ['5', '6']


def test_fetch_thread_standard_server_walks_references():
    root = _msg('root', 'a@x', 'b', date='Mon, 05 Oct 2026 09:00:00 +0000')
    reply1 = _msg('reply1', 'b@x', 'b', date='Mon, 05 Oct 2026 10:00:00 +0000')
    reply2 = _msg('reply2', 'c@x', 'b', date='Mon, 05 Oct 2026 11:00:00 +0000')
    other = _msg('other', 'd@x', 'b', date='Mon, 05 Oct 2026 12:00:00 +0000')
    reply1['In-Reply-To'] = root['Message-ID']
    reply1['References'] = root['Message-ID']
    reply2['References'] = f"{root['Message-ID']} {reply1['Message-ID']}"
    fake = FakeIMAP({'10': root, '11': reply1, '12': reply2, '13': other},
                    caps={'IMAP4REV1'})
    label, folder, pairs = ic.fetch_thread(fake, 'INBOX', uid='12')
    assert label == 'Message-ID/References'
    assert folder == 'INBOX'
    assert [uid for uid, _ in pairs] == ['10', '11', '12']


def test_parse_thread_response():
    assert ic.parse_thread_response('(2)(3 6 (4 23)(44 7 96))') == [
        [2], [3, 6, [4, 23], [44, 7, 96]]]


def test_server_thread_uids_uses_uid_thread():
    fake = FakeIMAP({'10': _msg('a', 'a@x', 'b'), '11': _msg('b', 'a@x', 'b'),
                     '12': _msg('c', 'a@x', 'b')},
                    caps={'IMAP4REV1', 'THREAD=REFERENCES'},
                    thread_response='(10)(11 12)(13)')
    assert ic._server_thread_uids(fake, '11') == ['11', '12']
    assert ic._server_thread_uids(fake, '99') is None
