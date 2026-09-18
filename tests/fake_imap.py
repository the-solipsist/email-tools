"""Minimal in-memory IMAP server double speaking imaplib's response shapes."""
import re
from typing import Any


class FakeIMAP:
    def __init__(self, messages, caps=None, uidvalidity='7'):
        self.messages: dict[str, Any] = dict(messages)  # uid -> EmailMessage
        self._post_auth_caps = caps if caps is not None else {'IMAP4REV1', 'UIDPLUS', 'X-GM-EXT-1'}
        self.uidvalidity = uidvalidity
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
        if command == 'SEARCH':
            self.searches.append((args, self.literal))
            self.literal = None
            return 'OK', [' '.join(sorted(self.messages, key=lambda u: int(u))).encode()]
        if command == 'FETCH':
            uidset, spec = args
            data = []
            for i, u in enumerate(self._uids(uidset), 1):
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
