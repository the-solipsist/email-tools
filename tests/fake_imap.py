"""Minimal in-memory IMAP server double speaking imaplib's response shapes."""
import re
from typing import Any


class FakeIMAP:
    def __init__(self, messages, caps=None, uidvalidity='7', thread_ids=None,
                 thread_response=None):
        self.messages: dict[str, Any] = dict(messages)  # uid -> EmailMessage
        self._post_auth_caps = caps if caps is not None else {'IMAP4REV1', 'UIDPLUS', 'X-GM-EXT-1'}
        self.uidvalidity = uidvalidity
        self.thread_ids = dict(thread_ids or {})  # uid -> Gmail X-GM-THRID (str)
        self.thread_response = thread_response  # RFC 5256 THREAD response body
        self.flagged = set()
        self.expunged = set()
        self.searches = []
        self.literal = None

    def capability(self):
        return 'OK', [' '.join(sorted(self._post_auth_caps)).encode()]

    def select(self, mailbox, readonly=True):
        return 'OK', [str(len(self.messages)).encode()]

    def response(self, code):
        return code, [self.uidvalidity.encode()]

    def list(self):
        return 'OK', [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"',
            b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"',
            b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Trash"',
        ]

    def logout(self):
        return 'BYE', []

    def _uids(self, uidset):
        return [u for u in uidset.split(',') if u in self.messages]

    def uid(self, command, *args):
        command = command.upper()
        if command == 'THREAD':
            if self.thread_response is None:
                return 'BAD', [b'not supported']
            return 'OK', [self.thread_response.encode()]
        if command == 'SEARCH':
            literal, self.literal = self.literal, None
            self.searches.append((args, literal))
            expr = ' '.join(str(a) for a in args if a is not None)
            hits = set(self.messages)
            if m := re.search(r'X-GM-THRID\s+(\d+)', expr):
                hits = {u for u in hits if self.thread_ids.get(u) == m.group(1)}
            if literal and b'rfc822msgid:' in literal:
                wanted = literal.split(b'rfc822msgid:', 1)[1].decode().strip()
                hits = {u for u in hits
                        if wanted.lower() in str(self.messages[u].get('Message-ID', '')).lower()}
            header_terms = re.findall(r'HEADER\s+([\w-]+)\s+"<([^"]+)>"', expr)
            if header_terms:
                is_or = 'OR ' in expr
                matched = set()
                for u in hits:
                    checks = [
                        needle.lower() in str(self.messages[u].get(header, '') or '').lower()
                        for header, needle in header_terms
                    ]
                    if (any(checks) if is_or else all(checks)):
                        matched.add(u)
                hits = matched
            return 'OK', [' '.join(sorted(hits, key=lambda u: int(u))).encode()]
        if command == 'FETCH':
            uidset, spec = args
            data: list[Any] = []
            for i, u in enumerate(self._uids(uidset), 1):
                if 'X-GM-THRID' in spec:
                    thrid = self.thread_ids.get(u)
                    if thrid is not None:
                        data.append((f'{i} (X-GM-THRID {thrid} UID {u})'.encode(), b')'))
                    else:
                        data.append((f'{i} (UID {u})'.encode(), b')'))
                    continue
                raw = self.messages[u].as_bytes()
                if 'HEADER.FIELDS' in spec:
                    raw = raw.split(b'\n\n', 1)[0] + b'\n\n'
                elif m := re.search(r'<0\.(\d+)>', spec):
                    raw = raw[:int(m.group(1))]
                data += [(f'{i} (UID {u} BODY[] {{{len(raw)}}}'.encode(), raw), b')']
            return 'OK', data
        if command == 'STORE':
            uidset, op, _flags = args
            target = set(self._uids(uidset))
            self.flagged = self.flagged | target if op.startswith('+') else self.flagged - target
            return 'OK', [None]
        if command == 'EXPUNGE':
            (uidset,) = args
            gone = set(uidset.split(',')) & self.flagged
            for u in gone:
                del self.messages[u]
            self.expunged |= gone
            self.flagged -= gone
            return 'OK', [None]
        raise AssertionError(f'unexpected UID {command}')
