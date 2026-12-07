"""Pure offline parsing and formatting helpers for composing email.

Handles Markdown/HTML draft parsing (YAML frontmatter and RFC 5322 headers),
Markdown -> HTML5 and Markdown -> plaintext email conversion (via pandoc with
scripts/plain_email.yaml, falling back to scripts/md_plain.py), HTML5 document
wrapping, and Gmail-compatible reply quote markup.
"""
import email.utils
import html as htmllib
import os
import re
import shutil
import subprocess
import sys
from html.parser import HTMLParser

try:
    import yaml
except ImportError:
    yaml = None

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
PLAIN_EMAIL_DEFAULTS = os.path.join(SCRIPT_DIR, 'plain_email.yaml')


def parse_md_message(content):
    """Extract YAML frontmatter or RFC 5322 headers from a draft, returning (headers, body)."""
    headers = {}
    body = content

    # 1. YAML frontmatter (between --- and ---)
    m_yaml = re.match(r'^---\s*\n(.*?)\n---\s*\n(.*)$', content, re.DOTALL)
    if m_yaml:
        header_text, body = m_yaml.group(1), m_yaml.group(2)
        if yaml:
            try:
                parsed = yaml.safe_load(header_text)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        headers[k.lower().replace('_', '-')] = v
                    return headers, body.strip()
            except Exception:
                pass
        for line in header_text.splitlines():
            k, _, v = line.partition(':')
            if k and v:
                headers[k.strip().lower().replace('_', '-')] = v.strip()
        return headers, body.strip()

    # 2. RFC 5322 style headers at the top of the file
    m_rfc = re.match(r'^(([A-Za-z\-]+:[^\n]*\n)+)\s*\n(.*)$', content, re.DOTALL)
    if m_rfc:
        header_text, body = m_rfc.group(1), m_rfc.group(3)
        for line in header_text.splitlines():
            k, _, v = line.partition(':')
            if k and v:
                key = k.strip().lower().replace('_', '-')
                val = v.strip()
                if key in ('attach', 'attachment', 'attachments', 'cc', 'to', 'bcc', 'references'):
                    if key in headers:
                        if isinstance(headers[key], list):
                            headers[key].append(val)
                        else:
                            headers[key] = [headers[key], val]
                    else:
                        headers[key] = val
                else:
                    headers[key] = val
        return headers, body.strip()

    return headers, body.strip()


_SIG_SEP_RE = re.compile(r'(?m)^\\?-- $')


def markdown_to_html(md):
    """Compile Markdown to an HTML5 fragment via pandoc (single newlines become <br />)."""
    # hard_line_breaks: in email, a newline is a line break. Without it,
    # signature blocks ("Warm regards,\nName\nTitle") collapse into one line.
    # Escape RFC 3676 "-- " signature delimiters so smart typography keeps "--".
    md_html = re.sub(r'(?m)^-- $', r'\\-- ', md)
    proc = subprocess.run(['pandoc', '-f', 'markdown+hard_line_breaks', '-t', 'html5'],
                          input=md_html, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f'error: pandoc conversion failed: {proc.stderr.strip()}')
    return proc.stdout


def markdown_to_plain(md):
    """Render Markdown as formatted plaintext email (pandoc + plain_email.yaml, fallback md_plain.py)."""
    # Preserve RFC 3676 "-- " signature delimiters (pandoc strips trailing spaces
    # and converts unescaped "--" to an en-dash).
    marker = None
    md_in = md
    if _SIG_SEP_RE.search(md):
        marker = 'EMAILSIGSEPTOKEN'
        while marker in md:
            marker += 'X'
        md_in = _SIG_SEP_RE.sub(marker, md)

    if shutil.which('pandoc') is None:
        import md_plain
        out = md_plain.markdown_to_plain(md_in)
    else:
        proc = subprocess.run(
            ['pandoc', '-d', PLAIN_EMAIL_DEFAULTS],
            input=md_in, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            sys.exit(f'error: pandoc conversion failed: {proc.stderr.strip()}')
        out = proc.stdout

    if marker is not None:
        out = out.replace(marker, '-- ')
    return out


def html_to_plain(html):
    """Derive a plain-text fallback from raw HTML input via pandoc."""
    proc = subprocess.run(['pandoc', '-f', 'html', '-t', 'plain', '--wrap=none'],
                          input=html, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f'error: pandoc conversion failed: {proc.stderr.strip()}')
    return proc.stdout


def looks_like_html(body):
    """Return True if `body` starts with an HTML doctype or <html> tag."""
    return bool(re.match(r'\s*<(!doctype\s+html|html)[\s>]', body, re.IGNORECASE))


def wrap_html_document(body_html):
    """Wrap an HTML fragment in a minimal HTML5 email document."""
    return (
        '<!DOCTYPE html>\n'
        '<html lang="en">\n'
        '<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        '</head>\n'
        '<body>\n'
        f'{body_html.rstrip()}\n'
        '</body>\n'
        '</html>\n'
    )


def insert_html_quote(html, quote_html):
    """Insert `quote_html` just before </body> if present, else append it."""
    m = re.search(r'</body\s*>', html, re.IGNORECASE)
    if m:
        return html[:m.start()] + quote_html + '\n' + html[m.start():]
    return f'{html}\n{quote_html}'


_SIG_DIV_OPEN = (
    '<div dir="ltr" class="gmail_signature moz-signature '
    'protonmail_signature_block" data-smartmail="gmail_signature">'
)
_SIG_P_RE = re.compile(r'<p>\s*--\s*(?:<br\b[^>]*>|</p>)', re.IGNORECASE)
_SIG_HTML_CLASSES = {'gmail_signature', 'moz-signature', 'protonmail_signature_block'}
_VOID_HTML_TAGS = {
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
    'link', 'meta', 'param', 'source', 'track', 'wbr',
}


def wrap_html_signature(html):
    """Wrap a trailing top-level '-- ' signature block in multi-client signature markup."""
    q_match = re.search(r'<div\b[^>]*\bclass=["\'][^"\']*\bgmail_quote\b', html, re.IGNORECASE)
    head = html[:q_match.start()] if q_match else html
    tail = html[q_match.start():] if q_match else ''

    if any(cls in head for cls in _SIG_HTML_CLASSES):
        return html

    matches = list(_SIG_P_RE.finditer(head))
    for m in reversed(matches):
        before = head[:m.start()]
        opens = len(re.findall(r'<blockquote\b', before, re.IGNORECASE))
        closes = len(re.findall(r'</blockquote>', before, re.IGNORECASE))
        if opens > closes:
            continue
        sig_block = head[m.start():].rstrip()
        prefix = head[:m.start()].rstrip()
        wrapped = f'{_SIG_DIV_OPEN}\n{sig_block}\n</div>\n'
        combined = f'{prefix}\n{wrapped}' if prefix else wrapped
        return combined + tail
    return html


class _SignatureStripper(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self.skip_stack: list[str] = []

    def _is_sig_tag(self, attrs):
        for k, v in attrs:
            if not v:
                continue
            kl = k.lower()
            if kl == 'class' and (_SIG_HTML_CLASSES & set(v.split())):
                return True
            if kl == 'id' and v.strip() == '_rc_sig':
                return True
            if kl == 'data-smartmail' and v.strip() == 'gmail_signature':
                return True
        return False

    def handle_starttag(self, tag, attrs):
        tl = tag.lower()
        if self.skip_stack:
            if tl not in _VOID_HTML_TAGS:
                self.skip_stack.append(tl)
            return
        if self._is_sig_tag(attrs):
            if tl not in _VOID_HTML_TAGS:
                self.skip_stack.append(tl)
            return
        self.out.append(self.get_starttag_text() or f'<{tag}>')

    def handle_startendtag(self, tag, attrs):
        if not self.skip_stack and not self._is_sig_tag(attrs):
            self.out.append(self.get_starttag_text() or f'<{tag} />')

    def handle_endtag(self, tag):
        tl = tag.lower()
        if self.skip_stack:
            if tl in self.skip_stack:
                while self.skip_stack:
                    top = self.skip_stack.pop()
                    if top == tl:
                        break
            return
        self.out.append(f'</{tag}>')

    def handle_data(self, data):
        if not self.skip_stack:
            self.out.append(data)

    def handle_entityref(self, name):
        if not self.skip_stack:
            self.out.append(f'&{name};')

    def handle_charref(self, name):
        if not self.skip_stack:
            self.out.append(f'&#{name};')

    def handle_comment(self, data):
        if not self.skip_stack:
            self.out.append(f'<!--{data}-->')


def strip_html_signatures(html):
    """Remove HTML signature containers (Gmail, Thunderbird, Proton, Roundcube)."""
    parser = _SignatureStripper()
    parser.feed(html)
    parser.close()
    return ''.join(parser.out)


_QUOTE_ATTR_RE = re.compile(
    r'^(?:On\s+.+wrote:\s*|<[^<>\s]+@[^<>\s]+>\s*(?:\[[^\]]+\])?:\s*|From:\s+.+)$',
    re.IGNORECASE,
)


def _quote_starts_at(lines, idx):
    line = lines[idx].rstrip('\r')
    if line.lstrip().startswith('>'):
        return True
    if _QUOTE_ATTR_RE.match(line.strip()):
        for j in (idx + 1, idx + 2):
            if j < len(lines):
                nxt = lines[j].rstrip('\r').strip()
                if not nxt:
                    continue
                return nxt.startswith('>')
    return False


def strip_text_signature(text):
    """Strip an unquoted RFC 3676 '-- ' signature block from plaintext/Markdown.

    If a quoted reply block follows the signature (top-posted messages), keep the
    quoted history and strip only the signature block.
    """
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    for i, raw in enumerate(lines):
        line = raw.rstrip('\r')
        if not skipping:
            if line == '-- ':
                skipping = True
                continue
            out.append(line)
        elif _quote_starts_at(lines, i):
            skipping = False
            if out and out[-1].strip():
                out.append('')
            out.append(line)
    return '\n'.join(out).rstrip()


def format_reply_quote_header(from_str, date_str):
    """Format quoted reply attribution as: <email> [YYYY-MM-DD HH:MM +-offset]:"""
    _, email_addr = email.utils.parseaddr(from_str)
    if not email_addr:
        email_addr = from_str.strip('<>')

    formatted_date = ''
    if date_str:
        try:
            dt = email.utils.parsedate_to_datetime(date_str)
            offset_str = dt.strftime('%z')
            formatted_date = dt.strftime(f'%Y-%m-%d %H:%M {offset_str}')
        except Exception:
            formatted_date = date_str.strip()

    if formatted_date:
        return f'<{email_addr}> [{formatted_date}]:'
    return f'<{email_addr}>:'


def gmail_quote_style(html):
    """Restyle blockquotes preceded by an attribution paragraph into Gmail's native quote markup."""
    # Match <email> [date] attribution generated by pandoc
    m = re.search(
        r'<p>\s*<a\s+href=[\'"]mailto:([^\'"]+)[\'"][^>]*>\s*\1\s*</a>\s*'
        r'(\[\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\s+[+-]\d{4}\]:?)\s*</p>\s*<blockquote>',
        html, re.DOTALL | re.IGNORECASE
    )
    if m:
        addr, date = m.group(1), m.group(2)
        attr = f'&lt;<a href="mailto:{addr}">{addr}</a>&gt; {date}'
    else:
        m = re.search(
            r'<p>((?:(?!</p>).)*?(?:\[\d{4}-\d{2}-\d{2}[^\]]*\]|On\s+.*?wrote|wrote\s*:)(?:(?!</p>).)*?)</p>\s*<blockquote>',
            html, re.DOTALL | re.IGNORECASE
        )
        if not m:
            return html
        attr = m.group(1).strip()

    new = (
        '<div class="gmail_quote">\n'
        f'<div dir="ltr" class="gmail_attr">{attr}<br></div>\n'
        '<blockquote class="gmail_quote" style="margin:0px 0px 0px '
        '0.8ex;border-left:1px solid rgb(204,204,204);padding-left:1ex">\n'
    )
    res = html[:m.start()] + new + html[m.end():]
    return res.replace('</blockquote>', '</blockquote>\n</div>', 1)


def quote_to_html(quote_md):
    """Render a reply quote (attribution line, blank, then '> ' lines) as Gmail quote HTML.

    Built directly rather than through pandoc: the parent's text is plain and
    already carries its own '>' markers, which Markdown would reflow into one
    paragraph of literal '&gt;'. Existing '>' depth becomes nested blockquotes
    and every line break is kept.
    """
    intro, _, rest = quote_md.partition('\n\n')
    attr = htmllib.escape(intro.strip())
    attr = re.sub(r'&lt;([^\s&;@]+@[^\s&;]+)&gt;',
                  r'&lt;<a href="mailto:\1">\1</a>&gt;', attr, count=1)
    style = ('margin:0px 0px 0px 0.8ex;border-left:1px solid rgb(204,204,204);'
             'padding-left:1ex')
    out, depth = [], 0
    for line in rest.splitlines():
        m = re.match(r'((?:>[ \t]?)+)', line)
        d = m.group(1).count('>') if m else 0
        text = line[m.end():] if m else line
        # The outer '> ' we added is the base level (1); deeper ones nest.
        want = max(d - 1, 0)
        while depth < want:
            out.append(f'<blockquote class="gmail_quote" style="{style}">')
            depth += 1
        while depth > want:
            out.append('</blockquote>')
            depth -= 1
        out.append(htmllib.escape(text) + '<br>')
    out.append('</blockquote>' * depth)
    body = '\n'.join(out)
    return ('<div class="gmail_quote">\n'
            f'<div dir="ltr" class="gmail_attr">{attr}<br></div>\n'
            f'<blockquote class="gmail_quote" style="{style}">\n{body}\n'
            '</blockquote>\n</div>\n')
