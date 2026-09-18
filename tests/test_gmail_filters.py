import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import gmail_filters as gf


def props(entry):
    return dict((k, v) for k, v in entry)


def test_normalise_filter_joins_terms_with_or():
    name, pairs = gf.normalise_filter({
        'name': 'Receipts',
        'from': ['receipts@acme.com', '@bank.com'],
        'subject': ['receipt', 'order confirmation'],
        'label': 'Receipts',
        'shouldArchive': True,
    }, 1)
    assert name == 'Receipts'
    assert props(pairs) == {
        'from': '(receipts@acme.com OR @bank.com)',
        'subject': '(receipt OR "order confirmation")',
        'label': 'Receipts',
        'shouldArchive': 'true',
    }


def test_normalise_filter_accepts_aliases_and_importance():
    _name, pairs = gf.normalise_filter({
        'name': 'Newsletters',
        'hasTheWord': 'list:news@acme.com',
        'archive': True,
        'markAsRead': 'yes',
        'neverSpam': True,
        'important': 'never',
        'category': 'promotions',
    }, 1)
    got = props(pairs)
    assert got['shouldArchive'] == 'true'
    assert got['shouldMarkAsRead'] == 'true'
    assert got['shouldNeverSpam'] == 'true'
    assert got['shouldNeverMarkAsImportant'] == 'true'
    assert got['smartLabelToApply'] == '^smartlabel_promo'


def test_size_parsing_sets_operator_and_unit():
    _name, pairs = gf.normalise_filter(
        {'name': 'Big', 'hasAttachment': True, 'size': '10M', 'label': 'Big'}, 1)
    got = props(pairs)
    assert (got['size'], got['sizeUnit'], got['sizeOperator']) == ('10', 's_smb', 's_sl')

    _name, pairs = gf.normalise_filter(
        {'name': 'Small', 'subject': 'x', 'size': 2048, 'sizeOperator': 'smaller',
         'label': 'S'}, 1)
    got = props(pairs)
    assert (got['size'], got['sizeUnit'], got['sizeOperator']) == ('2048', 's_sb', 's_ss')


@pytest.mark.parametrize('raw,message', [
    ({'name': 'no action', 'subject': 'x'}, 'at least one action'),
    ({'name': 'no criteria', 'label': 'x'}, 'at least one match condition'),
    ({'name': 'typo', 'subject': 'x', 'lable': 'x', 'label': 'y'}, 'unknown key'),
    ({'name': 'sizeless', 'subject': 'x', 'label': 'y', 'sizeOperator': 'larger'}, 'need a size'),
    ({'name': 'both', 'subject': 'x', 'label': 'y', 'importance': 'always',
      'shouldNeverMarkAsImportant': True}, 'always and never'),
])
def test_normalise_filter_rejects_bad_specs(raw, message):
    with pytest.raises(gf.SpecError, match=message):
        gf.normalise_filter(raw, 1)


def test_normalise_filter_quotes_only_real_phrases():
    _name, pairs = gf.normalise_filter({
        'name': 'X', 'from': ['a@x.com', 'Amy <amy@x.com>'],
        'doesNotHaveTheWord': 'newsletter', 'label': 'X'}, 1)
    assert props(pairs)['from'] == '(a@x.com OR "Amy <amy@x.com>")'
    assert props(pairs)['doesNotHaveTheWord'] == 'newsletter'


def test_build_xml_shape_and_escaping():
    xml = gf.build_xml(
        [('Receipts', [('subject', '(receipt OR "order confirmation")'), ('label', 'Receipts&Co'),
                       ('shouldArchive', 'true')])],
        account='personal', updated='2026-10-11T00:00:00Z')
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:apps="http://schemas.google.com/apps/2006">' in xml
    assert '<updated>2026-10-11T00:00:00Z</updated>' in xml
    assert '<!-- Receipts -->' in xml
    assert '<apps:property name="subject" value="(receipt OR &quot;order confirmation&quot;)"></apps:property>' in xml
    assert '<apps:property name="label" value="Receipts&amp;Co"></apps:property>' in xml
    assert '<apps:property name="shouldArchive" value="true"></apps:property>' in xml
    assert xml.endswith('</feed>\n')


def test_to_search_query_renders_gmail_syntax():
    _name, pairs = gf.normalise_filter({
        'name': 'X', 'from': ['a@x.com', 'b@y.com'], 'hasAttachment': True,
        'doesNotHaveTheWord': 'newsletter', 'size': '5M', 'label': 'X'}, 1)
    assert gf.to_search_query(pairs) == \
        'from:(a@x.com OR b@y.com) -newsletter has:attachment larger:5M'


def test_to_search_query_keeps_raw_word_operators():
    _name, pairs = gf.normalise_filter({
        'name': 'N', 'hasTheWord': 'list:news@acme.com OR list:digest@acme.com',
        'doesNotHaveTheWord': 'unsubscribe failed', 'category': 'promotions',
        'label': 'N'}, 1)
    assert gf.to_search_query(pairs) == \
        '(list:news@acme.com OR list:digest@acme.com) -(unsubscribe failed) category:promotions'


def test_split_spec_shapes():
    multi = gf.split_spec({'accounts': {'personal': [{'name': 'a'}], 'official': [{'name': 'b'}]}})
    assert sorted(multi) == ['official', 'personal']
    single = gf.split_spec({'filters': [{'name': 'a'}]})
    assert list(single) == ['filters']
    with pytest.raises(gf.SpecError, match='top-level'):
        gf.split_spec({'nope': []})


def test_main_writes_one_file_per_account(tmp_path):
    spec = tmp_path / 'filters.yaml'
    spec.write_text(json.dumps({'accounts': {
        'personal@gmail.com': [{'name': 'R', 'subject': 'receipt', 'label': 'Receipts'}],
        'official@gmail.com': [{'name': 'N', 'hasTheWord': 'list:news@x.com', 'label': 'News',
                                'shouldArchive': True}],
    }}), encoding='utf-8')
    out = tmp_path / 'out'
    gf.main([str(spec), '--out', str(out)])
    names = sorted(os.listdir(out))
    assert names == ['mailFilters.official_gmail.com.xml', 'mailFilters.personal_gmail.com.xml']
    xml = (out / 'mailFilters.official_gmail.com.xml').read_text(encoding='utf-8')
    assert '<apps:property name="hasTheWord" value="list:news@x.com"></apps:property>' in xml


def test_main_account_filter_and_check(tmp_path, capsys):
    spec = tmp_path / 'filters.yaml'
    spec.write_text(json.dumps({'accounts': {
        'personal': [{'name': 'R', 'subject': 'receipt', 'label': 'Receipts'}],
        'official': [{'name': 'N', 'hasTheWord': 'list:news@x.com', 'label': 'News'}],
    }}), encoding='utf-8')
    gf.main([str(spec), '--account', 'personal', '--stdout'])
    out = capsys.readouterr().out
    assert 'Subject' not in out
    assert out.count('<entry>') == 1

    outdir = tmp_path / 'out'
    gf.main([str(spec), '--out', str(outdir), '--check'])
    assert not outdir.exists()


def test_main_reports_spec_errors(tmp_path, capsys):
    spec = tmp_path / 'filters.yaml'
    spec.write_text('filters:\n- name: bad\n  subject: x\n', encoding='utf-8')
    with pytest.raises(SystemExit) as exc:
        gf.main([str(spec), '--check'])
    assert 'at least one action' in str(exc.value)
