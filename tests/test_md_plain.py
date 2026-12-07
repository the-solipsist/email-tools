import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import md_plain
import smtp_send


def test_md_plain_full_document():
    md = (
        '# Main Title\n\n'
        'Here is **bold**, *italic*, and `code_with_*stars*_[link](x)`, '
        'plus a [link](https://example.com/a) and a [repeat](https://example.com/a), '
        'bare <https://example.org>, and email <alice@example.org>.\n\n'
        '## Details\n\n'
        '| Col A | Col B |\n'
        '|---|---|\n'
        '| foo | bar |\n'
        '| `a|b` | baz |\n\n'
        '> Quoted text with **emphasis**.\n'
        '>\n'
        '> > Nested quote.\n\n'
        '```python\n'
        'x = "**not bold**"  # [not a link](https://nope)\n'
        '```\n\n'
        'Regards,\n'
        'Alice'
    )
    plain = md_plain.markdown_to_plain(md)
    assert 'Main Title\n==========' in plain
    assert 'Details\n-------' in plain
    assert '*bold*' in plain and '**bold**' not in plain
    assert '_italic_' in plain
    assert '`code_with_*stars*_[link](x)`' in plain
    assert 'link [1]' in plain and 'repeat [1]' in plain
    assert '[1]: https://example.com/a' in plain
    assert 'https://nope' not in plain.split('[1]:')[1]
    assert '<https://example.org>' in plain
    assert '<alice@example.org>' in plain
    assert 'Col A' in plain and 'foo' in plain and '`a|b`' in plain
    assert '> Quoted text with *emphasis*.' in plain
    assert '>> Nested quote.' in plain
    assert '    x = "**not bold**"  # [not a link](https://nope)' in plain
    assert 'Regards,\nAlice' in plain


def test_smtp_send_falls_back_to_md_plain_without_pandoc(monkeypatch):
    monkeypatch.setattr(shutil, 'which', lambda cmd: None)
    plain = smtp_send.markdown_to_plain('Hello **world** [site](https://example.org)')
    assert '*world*' in plain
    assert 'site [1]' in plain
    assert '[1]: https://example.org' in plain


def test_md_plain_places_ref_links_above_signature():
    md = 'See [site](https://example.org).\n\nRegards,\n\n-- \nAlice\n'
    plain = md_plain.markdown_to_plain(md)
    assert plain.index('[1]: https://example.org') < plain.index('-- \nAlice')
