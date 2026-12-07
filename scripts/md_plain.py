#!/usr/bin/env python3
"""Pure-Python fallback to format Markdown as clean plaintext email.

Designed for users without pandoc installed. Mirrors scripts/plain_email.yaml +
scripts/plain_email.lua:
  - *bold*, _italic_, `code` (code spans and fenced blocks left untouched)
  - Setext headings (=== for H1, --- for H2+)
  - Numbered reference links [1] collected at the bottom; <url> and <email> kept
  - Pipe tables rendered as space-aligned plain tables (no raw pipes)
  - Blockquotes preserved with > / >> prefixes
  - Unwrapped paragraphs and preserved single-newline breaks

Usage:
    python3 scripts/md_plain.py draft.md
    cat draft.md | python3 scripts/md_plain.py
"""
import argparse
import re
import sys

_FENCE_RE = re.compile(r'^[ \t]{0,3}(`{3,}|~{3,})')
_ATX_HEADING_RE = re.compile(r'^[ \t]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$')
_TABLE_SEP_RE = re.compile(r'^[ \t]*\|?([ \t]*:?-{2,}:?[ \t]*\|)+[ \t]*:?-{2,}:?[ \t]*\|?[ \t]*$')
_QUOTE_RE = re.compile(r'^[ \t]{0,3}> ?(.*)$')
_LINK_RE = re.compile(r'\[([^\[\]]+)\]\(([^()\s]+)(?:\s+"[^"]*")?\)')
_AUTOLINK_RE = re.compile(r'<(https?://[^<>\s]+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})>')
_BOLD_RE = re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__')
_ITALIC_RE = re.compile(r'(?<!\*)\*(?=\S)([^*]+?)(?<=\S)\*(?!\*)|(?<!\w)_(?=\S)([^_]+?)(?<=\S)_(?!\w)')


class _RefCollector:
    def __init__(self) -> None:
        self.refs: list[str] = []
        self._index: dict[str, int] = {}

    def add(self, url: str) -> int:
        idx = self._index.get(url)
        if idx is None:
            idx = len(self.refs) + 1
            self.refs.append(url)
            self._index[url] = idx
        return idx


def _split_code_spans(text: str) -> list[tuple[bool, str]]:
    """Split text into [(is_code, segment), ...] so code spans are never altered."""
    parts: list[tuple[bool, str]] = []
    i = 0
    n = len(text)
    buf: list[str] = []
    while i < n:
        if text[i] == '`':
            j = i
            while j < n and text[j] == '`':
                j += 1
            delim = text[i:j]
            end = text.find(delim, j)
            if end != -1:
                if buf:
                    parts.append((False, ''.join(buf)))
                    buf = []
                parts.append((True, text[i:end + len(delim)]))
                i = end + len(delim)
                continue
        buf.append(text[i])
        i += 1
    if buf:
        parts.append((False, ''.join(buf)))
    return parts


def _format_inline(text: str, refs: _RefCollector) -> str:
    """Format inline Markdown outside code spans and autolinks."""
    out: list[str] = []
    for is_code, seg in _split_code_spans(text):
        if is_code:
            out.append(seg)
            continue

        # Protect <https://...> and <user@example.org> from emphasis rules
        protected: list[str] = []

        def _stash_auto(m: re.Match[str]) -> str:
            token = f'\x00AUTO{len(protected)}\x00'
            protected.append(m.group(0))
            return token

        seg = _AUTOLINK_RE.sub(_stash_auto, seg)

        # Convert [label](url) to reference links (stashing output to protect URLs)
        def _replace_link(m: re.Match[str]) -> str:
            label, url = m.group(1), m.group(2)
            if url == f'mailto:{label}':
                rendered = f'<{label}>'
            elif label == url:
                rendered = f'<{url}>'
            else:
                rendered = f'{_format_emphasis(label)} [{refs.add(url)}]'
            token = f'\x00AUTO{len(protected)}\x00'
            protected.append(rendered)
            return token

        seg = _LINK_RE.sub(_replace_link, seg)
        seg = _format_emphasis(seg)

        for idx, val in enumerate(protected):
            seg = seg.replace(f'\x00AUTO{idx}\x00', val)
        out.append(seg)
    return ''.join(out)


def _format_emphasis(seg: str) -> str:
    """Convert **bold** -> *bold* and *italic* -> _italic_ without colliding."""
    bold_tokens: list[str] = []

    def _stash_bold(m: re.Match[str]) -> str:
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        token = f'\x00BOLD{len(bold_tokens)}\x00'
        bold_tokens.append(f'*{inner}*')
        return token

    seg = _BOLD_RE.sub(_stash_bold, seg)

    def _replace_italic(m: re.Match[str]) -> str:
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        return f'_{inner}_'

    seg = _ITALIC_RE.sub(_replace_italic, seg)
    for idx, val in enumerate(bold_tokens):
        seg = seg.replace(f'\x00BOLD{idx}\x00', val)
    return seg


def _split_table_row(line: str) -> list[str]:
    """Split a Markdown pipe-table row into cell strings, respecting code spans & \\|."""
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|') and not s.endswith('\\|'):
        s = s[:-1]
    cells: list[str] = []
    cur: list[str] = []
    in_code = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == '\\' and not in_code and i + 1 < len(s) and s[i + 1] == '|':
            cur.append('|')
            i += 2
            continue
        if ch == '`':
            in_code = not in_code
            cur.append(ch)
        elif ch == '|' and not in_code:
            cells.append(''.join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append(''.join(cur).strip())
    return cells


def _render_table(header_line: str, body_lines: list[str], refs: _RefCollector) -> str:
    rows = [[_format_inline(c, refs) for c in _split_table_row(header_line)]]
    for line in body_lines:
        rows.append([_format_inline(c, refs) for c in _split_table_row(line)])
    ncols = max(len(r) for r in rows)
    for r in rows:
        r.extend([''] * (ncols - len(r)))
    widths = [max(len(r[c]) for r in rows) for c in range(ncols)]
    widths = [max(w, 3) for w in widths]

    def _fmt_row(cells: list[str]) -> str:
        return '  ' + '   '.join(cells[c].ljust(widths[c]) for c in range(ncols)).rstrip()

    out = [_fmt_row(rows[0]), '  ' + '   '.join('-' * widths[c] for c in range(ncols))]
    for r in rows[1:]:
        out.append(_fmt_row(r))
    return '\n'.join(out)


def _render_lines(lines: list[str], refs: _RefCollector) -> list[str]:
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]

        # 1. Fenced code block
        fm = _FENCE_RE.match(line)
        if fm:
            fence = fm.group(1)
            i += 1
            while i < n:
                if lines[i].lstrip().startswith(fence):
                    i += 1
                    break
                out.append('    ' + lines[i] if lines[i] else '')
                i += 1
            continue

        # 2. Blockquote block
        if _QUOTE_RE.match(line):
            q_lines: list[str] = []
            while i < n:
                qm = _QUOTE_RE.match(lines[i])
                if not qm:
                    break
                q_lines.append(qm.group(1))
                i += 1
            rendered_q = _render_lines(q_lines, refs)
            for ql in rendered_q:
                if ql == '':
                    out.append('>')
                elif ql.startswith('>'):
                    out.append('>' + ql)
                else:
                    out.append('> ' + ql)
            continue

        # 3. Pipe table (header + separator + body rows)
        if '|' in line and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]):
            header = line
            i += 2
            body: list[str] = []
            while i < n and '|' in lines[i] and lines[i].strip():
                body.append(lines[i])
                i += 1
            out.append(_render_table(header, body, refs))
            continue

        # 4. ATX heading -> Setext heading
        hm = _ATX_HEADING_RE.match(line)
        if hm:
            level = len(hm.group(1))
            title = _format_inline(hm.group(2), refs)
            ch = '=' if level == 1 else '-'
            out.append(title)
            out.append(ch * max(len(title), 3))
            i += 1
            continue

        # 5. Normal line (paragraphs, lists, blank lines)
        out.append(_format_inline(line, refs) if line.strip() else '')
        i += 1

    return out


def markdown_to_plain(md: str) -> str:
    """Convert Markdown to clean plaintext email without external dependencies."""
    clean = re.sub(r'\\+\r?\n', '\n', md).replace('\r\n', '\n')
    refs = _RefCollector()
    lines = _render_lines(clean.split('\n'), refs)
    while lines and not lines[-1]:
        lines.pop()
    if refs.refs:
        ref_lines = [f'[{i}]: {url}' for i, url in enumerate(refs.refs, 1)]
        sig_idx = None
        for idx in range(len(lines) - 1, -1, -1):
            if re.match(r'^(?:--|EMAILSIGSEPTOKENX*) ?$', lines[idx]):
                sig_idx = idx
                break
        if sig_idx is not None:
            before = lines[:sig_idx]
            while before and not before[-1]:
                before.pop()
            after = lines[sig_idx:]
            lines = before + ([''] if before else []) + ref_lines + [''] + after
        else:
            lines = lines + ['', *ref_lines]
    return '\n'.join(lines) + '\n'


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('file', nargs='?', help='Markdown file to convert (reads stdin if omitted)')
    args = ap.parse_args()
    if args.file:
        with open(args.file, encoding='utf-8') as fh:
            src = fh.read()
    else:
        src = sys.stdin.read()
    sys.stdout.write(markdown_to_plain(src))


if __name__ == '__main__':
    main()
