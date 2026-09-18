#!/usr/bin/env python3
"""Generate Gmail-importable filter XML (`mailFilters.xml`) from a YAML/JSON spec.

Gmail filters cannot be created over IMAP or with an app password; the supported
path is Settings -> Filters and Blocked Addresses -> Import filters, which accepts
the Atom XML below (property names as Gmail itself exports them). This script turns a
small, readable spec into one such file per account.

Spec format (YAML or JSON). Two shapes are accepted -- with an `accounts:` map for
several mailboxes, or a bare `filters:` list for one:

    accounts:
      personal:
        - name: Receipts                      # comment in the XML; Gmail ignores it
          from: [receipts@acme.com, "@bank.com"]
          subject: [receipt, invoice, "order confirmation"]
          hasTheWord: 'list:news@acme.com'
          doesNotHaveTheWord: newsletter
          hasAttachment: true
          size: 10M                           # or 10 (with sizeUnit)
          sizeOperator: larger                # larger | smaller
          excludeChats: true
          label: Receipts
          forwardTo: verified@example.com
          shouldArchive: true
          shouldMarkAsRead: true
          shouldStar: true
          shouldNeverSpam: true
          shouldTrash: true
          importance: never                   # or always
          category: promotions                # personal|social|promotions|updates|forums

Lists for from/to/subject/hasTheWord are joined with OR (the form Gmail needs), so
`subject: [receipt, invoice]` becomes `(receipt OR invoice)`. Use a plain string to
pass Gmail search operators through verbatim. Friendly aliases are accepted too
(`archive`, `markAsRead`, `star`, `neverSpam`, `trash`, `skipInbox`, `important`).

Usage:
    python3 scripts/gmail_filters.py filters.yaml --out /tmp/filters
    python3 scripts/gmail_filters.py filters.yaml --account personal --stdout
    python3 scripts/gmail_filters.py filters.yaml --check          # validate only
    python3 scripts/gmail_filters.py filters.yaml --print-search   # Gmail search per filter

Then in Gmail: Settings -> See all settings -> Filters and Blocked Addresses ->
Import filters -> choose the generated file. Create the labels and verify forwarding
addresses *before* importing, and tick "Also apply filter to matching conversations"
only if you want existing mail sorted too.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from xml.sax.saxutils import escape

import yaml

# Gmail's own XML property names, split by whether they describe a match or an action.
CRITERIA = ('from', 'to', 'subject', 'hasTheWord', 'doesNotHaveTheWord',
            'hasAttachment', 'excludeChats', 'size', 'sizeUnit', 'sizeOperator')
ACTIONS = ('label', 'forwardTo', 'shouldArchive', 'shouldMarkAsRead', 'shouldStar',
           'shouldTrash', 'shouldNeverSpam', 'shouldAlwaysMarkAsImportant',
           'shouldNeverMarkAsImportant', 'smartLabelToApply')

# Keys accepted for matching criteria, plus their friendly aliases.
OR_JOINED = ('from', 'to', 'subject', 'hasTheWord')

ALIASES = {
    'skipinbox': 'shouldArchive',
    'archive': 'shouldArchive',
    'markasread': 'shouldMarkAsRead',
    'read': 'shouldMarkAsRead',
    'star': 'shouldStar',
    'neverspam': 'shouldNeverSpam',
    'nevermarkasspam': 'shouldNeverSpam',
    'delete': 'shouldTrash',
    'trash': 'shouldTrash',
    'forward': 'forwardTo',
    'applylabel': 'label',
    'category': 'smartLabelToApply',
    'categorizeas': 'smartLabelToApply',
}

CATEGORIES = {
    'personal': '^smartlabel_personal',
    'social': '^smartlabel_social',
    'promotions': '^smartlabel_promo',
    'promo': '^smartlabel_promo',
    'updates': '^smartlabel_notification',
    'notifications': '^smartlabel_notification',
    'forums': '^smartlabel_group',
    'group': '^smartlabel_group',
}

SIZE_OPERATORS = {'larger': 's_sl', 'gt': 's_sl', 's_sl': 's_sl',
                  'smaller': 's_ss', 'lt': 's_ss', 's_ss': 's_ss'}
SIZE_UNITS = {'b': 's_sb', 'bytes': 's_sb', 's_sb': 's_sb',
              'k': 's_skb', 'kb': 's_skb', 's_skb': 's_skb',
              'm': 's_smb', 'mb': 's_smb', 's_smb': 's_smb'}

SIZE_RE = re.compile(r'^\s*(\d+)\s*([bkm]?)\s*$', re.IGNORECASE)


class SpecError(ValueError):
    """A filter spec that Gmail would reject, or that we cannot map faithfully."""


def _truthy(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ('1', 'true', 'yes', 'y', 'on')


def _quote_term(term):
    """Quote a multi-word search term so Gmail treats it as a phrase."""
    term = str(term).strip()
    if not term or term.startswith('"') or term.startswith('(') or '"' in term:
        return term
    if re.search(r'\s', term):
        return f'"{term}"'
    return term


def _join_or(value, field):
    """Normalise a criterion: a list becomes `(a OR b)`, a string passes through."""
    if isinstance(value, (list, tuple)):
        terms = [_quote_term(v) for v in value if str(v).strip()]
        if not terms:
            raise SpecError(f'{field}: empty list of terms')
        return terms[0] if len(terms) == 1 else '(' + ' OR '.join(terms) + ')'
    return str(value).strip()


def _parse_size(value):
    """Return (size, sizeUnit) from `10M`, `500kb`, `2000`, or an explicit pair."""
    match = SIZE_RE.match(str(value))
    if not match:
        raise SpecError(f'size: cannot parse {value!r} (use e.g. 10M, 500K, 2048)')
    number, unit = match.group(1), match.group(2).lower()
    return number, SIZE_UNITS.get(unit or 'b', 's_sb')


def normalise_filter(raw, index):
    """Validate one filter and return (name, ordered list of (property, value) pairs)."""
    if not isinstance(raw, dict):
        raise SpecError(f'filter #{index}: expected a mapping, got {type(raw).__name__}')

    label = raw.get('name') or f'filter #{index}'
    props = {}
    size = None
    size_unit = None

    for key, value in raw.items():
        if key == 'name':
            continue
        lowered = str(key).replace('_', '').lower()
        canonical = ALIASES.get(lowered)
        if canonical is None and key in CRITERIA + ACTIONS:
            canonical = key
        if canonical is None and lowered in ('important', 'importance'):
            if str(value).strip().lower() in ('never', 'false', 'no', 'off'):
                canonical, value = 'shouldNeverMarkAsImportant', True
            elif str(value).strip().lower() in ('always', 'true', 'yes', 'on'):
                canonical, value = 'shouldAlwaysMarkAsImportant', True
            else:
                raise SpecError(f'{label}: importance must be "always" or "never"')
        if canonical is None:
            raise SpecError(f'{label}: unknown key {key!r}')

        if canonical in ('hasAttachment', 'excludeChats', 'shouldArchive',
                         'shouldMarkAsRead', 'shouldStar', 'shouldTrash',
                         'shouldNeverSpam', 'shouldAlwaysMarkAsImportant',
                         'shouldNeverMarkAsImportant'):
            props[canonical] = 'true' if _truthy(value) else 'false'
        elif canonical == 'size':
            size, size_unit = _parse_size(value)
        elif canonical == 'sizeUnit':
            unit = SIZE_UNITS.get(str(value).strip().lower())
            if unit is None:
                raise SpecError(f'{label}: sizeUnit must be one of b, kb, mb')
            size_unit = unit
        elif canonical == 'sizeOperator':
            op = SIZE_OPERATORS.get(str(value).strip().lower())
            if op is None:
                raise SpecError(f'{label}: sizeOperator must be "larger" or "smaller"')
            props['sizeOperator'] = op
        elif canonical == 'smartLabelToApply':
            smart = CATEGORIES.get(str(value).strip().lower())
            if smart is None:
                raise SpecError(f'{label}: category must be one of '
                                + ', '.join(sorted(set(CATEGORIES) - {'promo', 'group', 'notifications'})))
            props['smartLabelToApply'] = smart
        elif canonical in OR_JOINED:
            props[canonical] = _join_or(value, f'{label}: {canonical}')
        else:
            text = str(value).strip()
            if text:
                props[canonical] = text

    if size is not None:
        props['size'] = size
        props['sizeUnit'] = size_unit or 's_sb'
        props.setdefault('sizeOperator', 's_sl')
    if 'sizeOperator' in props or 'sizeUnit' in props:
        if 'size' not in props:
            raise SpecError(f'{label}: sizeOperator/sizeUnit need a size')
    if props.get('shouldAlwaysMarkAsImportant') == 'true' and \
            props.get('shouldNeverMarkAsImportant') == 'true':
        raise SpecError(f'{label}: cannot both always and never mark as important')

    criteria = [k for k in CRITERIA if k in props and k != 'doesNotHaveTheWord']
    actions = [k for k in ACTIONS if k in props]
    if not criteria:
        raise SpecError(f'{label}: needs at least one match condition '
                        f'(from/to/subject/has the words/attachment/size)')
    if not actions:
        raise SpecError(f'{label}: needs at least one action '
                        f'(label, archive, forward, mark as read, ...)')

    order = [k for k in CRITERIA + ACTIONS if k in props]
    return label, [(k, props[k]) for k in order]


def to_search_query(props):
    """Render the equivalent Gmail search string (handy for testing in the search bar)."""
    smart_reverse = {'^smartlabel_personal': 'primary', '^smartlabel_social': 'social',
                     '^smartlabel_promo': 'promotions', '^smartlabel_notification': 'updates',
                     '^smartlabel_group': 'forums'}
    parts = []
    for key, value in props:
        if key in ('from', 'to', 'subject'):
            parts.append(f'{key}:{value}')
        elif key == 'hasTheWord':
            parts.append(f'({value})' if ' ' in value else value)
        elif key == 'doesNotHaveTheWord':
            parts.append(f'-({value})' if ' ' in value else f'-{value}')
        elif key == 'hasAttachment' and value == 'true':
            parts.append('has:attachment')
        elif key == 'smartLabelToApply':
            parts.append(f'category:{smart_reverse.get(value, value)}')
    size = dict(props)
    if size.get('size'):
        unit = {'s_sb': '', 's_skb': 'K', 's_smb': 'M'}.get(size.get('sizeUnit') or '', '')
        op = 'larger' if size.get('sizeOperator') == 's_sl' else 'smaller'
        parts.append(f'{op}:{size["size"]}{unit}')
    return ' '.join(parts)


def xml_escape(value):
    return escape(str(value), {'"': '&quot;'})


def build_xml(filters, account=None, updated=None):
    """Render Gmail's Atom filter XML for one account's list of filters."""
    stamp = updated or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:apps="http://schemas.google.com/apps/2006">',
        '  <title>Mail Filters</title>',
        f'  <id>tag:mail.google.com,2008:filters:{xml_escape(account or "filters")}</id>',
        f'  <updated>{stamp}</updated>',
        '  <author>',
        '    <name>Email toolkit</name>',
        '    <email>noreply@localhost</email>',
        '  </author>',
    ]
    for name, props in filters:
        lines.append(f'  <!-- {name} -->')
        lines.append('  <entry>')
        lines.append('    <category term="filter"></category>')
        lines.append('    <title>Mail Filter</title>')
        lines.append('    <content></content>')
        for key, value in props:
            lines.append(f'    <apps:property name="{key}" value="{xml_escape(value)}"></apps:property>')
        lines.append('  </entry>')
    lines.append('</feed>')
    return '\n'.join(lines) + '\n'


def load_spec(path):
    with open(path, encoding='utf-8') as fh:
        text = fh.read()
    if path.lower().endswith('.json'):
        return json.loads(text)
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise SpecError(f'cannot parse {path}: {e}') from e


def split_spec(data):
    """Return {account: [raw filters]} from either the `accounts:` or `filters:` shape."""
    if not isinstance(data, dict):
        raise SpecError('spec must be a mapping with an "accounts" or "filters" key')
    if 'accounts' in data:
        accounts = data['accounts']
        if not isinstance(accounts, dict) or not accounts:
            raise SpecError('"accounts" must be a non-empty mapping of account -> filters')
        out = {}
        for account, filters in accounts.items():
            if not isinstance(filters, list) or not filters:
                raise SpecError(f'account {account!r} must have a non-empty list of filters')
            out[str(account)] = filters
        return out
    if 'filters' in data:
        filters = data['filters']
        if not isinstance(filters, list) or not filters:
            raise SpecError('"filters" must be a non-empty list')
        return {str(data.get('account') or 'filters'): filters}
    raise SpecError('spec must contain a top-level "accounts" or "filters" key')


def safe_filename(account):
    return re.sub(r'[^A-Za-z0-9._-]+', '_', account).strip('_') or 'filters'


def build_parser():
    ap = argparse.ArgumentParser(
        prog='mail filters', description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('spec', help='YAML or JSON filter spec')
    ap.add_argument('--account', help='only emit this account (alias or exact key)')
    ap.add_argument('--out', default='.', help='directory for the generated XML (default: .)')
    ap.add_argument('--stdout', action='store_true', help='print XML instead of writing files')
    ap.add_argument('--check', action='store_true', help='validate the spec and write nothing')
    ap.add_argument('--print-search', action='store_true',
                    help='also print the equivalent Gmail search string per filter')
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        data = load_spec(args.spec)
        accounts = split_spec(data)
    except (SpecError, OSError, json.JSONDecodeError) as e:
        sys.exit(f'error: {e}')

    try:
        if args.account:
            wanted = args.account.strip().lower()
            keys = [a for a in accounts if a.lower() == wanted or wanted in a.lower()]
            if len(keys) != 1:
                sys.exit(f'error: --account {args.account!r} matched {len(keys)} accounts')
            accounts = {keys[0]: accounts[keys[0]]}
        prepared = {a: [normalise_filter(raw, i) for i, raw in enumerate(filters, 1)]
                    for a, filters in accounts.items()}
    except SpecError as e:
        sys.exit(f'error: {e}')

    total = sum(len(f) for f in prepared.values())
    print(f'# {total} filter(s) in {len(prepared)} account(s) are valid', file=sys.stderr)

    if args.print_search:
        for account, filters in prepared.items():
            for name, props in filters:
                print(f'# {account} / {name}: {to_search_query(props)}', file=sys.stderr)

    if args.check:
        return

    os.makedirs(args.out, exist_ok=True)
    for account, filters in prepared.items():
        xml = build_xml(filters, account=account)
        if args.stdout:
            sys.stdout.write(xml)
            continue
        path = os.path.join(args.out, f'mailFilters.{safe_filename(account)}.xml')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(xml)
        print(f'wrote {path} ({len(filters)} filter(s))')


if __name__ == '__main__':
    main()
