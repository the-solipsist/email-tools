"""Configuration loader for email tooling.

Separates generic code from user-specific configurations (aliases, account keys,
store paths, timezones) by reading config.yaml.
"""
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_DIR = os.path.dirname(SCRIPT_DIR)

_CONFIG_CACHE = None


def find_config_file():
    candidates = [
        os.environ.get('EMAIL_TOOLS_CONFIG'),
        os.path.expanduser('~/.config/email/config.yaml'),
        os.path.join(REPO_DIR, 'config.yaml'),
    ]
    for c in candidates:
        if c and os.path.isfile(os.path.expanduser(c)):
            return os.path.expanduser(c)
    return None


def get_config():
    global _CONFIG_CACHE
    if _CONFIG_CACHE is not None:
        return _CONFIG_CACHE

    cfg_file = find_config_file()
    data = {}
    if cfg_file and os.path.exists(cfg_file):
        try:
            import yaml
            with open(cfg_file, 'r', encoding='utf-8') as fh:
                data = yaml.safe_load(fh) or {}
        except Exception as e:
            print(f"warning: failed to parse {cfg_file}: {e}", file=sys.stderr)

    _CONFIG_CACHE = data
    return _CONFIG_CACHE


def get_accounts_conf_path():
    cfg = get_config()
    raw = cfg.get('accounts_conf', '~/.config/aerc/accounts.conf')
    return os.path.expanduser(raw)


def get_delete_secret_file_path():
    cfg = get_config()
    raw = cfg.get('delete_secret_hash_file', '~/.config/aerc/.delete_secret_hash')
    return os.path.expanduser(raw)


def get_default_timezone():
    return get_config().get('default_timezone', 'Asia/Kolkata')


def parse_accounts(path=None):
    if path is None:
        path = get_accounts_conf_path()
    path = os.path.expanduser(path)
    accounts = {}
    cur = None
    if not os.path.exists(path):
        return accounts
    for raw in open(path, encoding='utf-8', errors='replace'):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('[') and line.endswith(']'):
            cur = line[1:-1].strip()
            accounts[cur] = {}
            continue
        if cur is None or '=' not in line:
            continue
        k, _, v = line.partition('=')
        accounts[cur][k.strip()] = v.strip()
    return accounts


def get_priority_account():
    return get_config().get('priority_account')


def get_account_aliases():
    return get_config().get('account_aliases', {})


def get_account_roles():
    return get_config().get('account_roles', {})


def get_local_stores():
    return get_config().get('local_stores', {})


def resolve_account_key(name, accounts):
    """Resolve an alias, exact key, or unique key substring to an account key.

    Returns None when nothing matches or a substring matches more than one
    account, so callers never act on a guessed account.
    """
    if not name:
        return None
    clean = name.strip().lower()
    if name in accounts:
        return name
    for acc in accounts:
        if acc.lower() == clean:
            return acc

    aliases = {str(k).lower(): v for k, v in get_account_aliases().items()}
    if clean in aliases and aliases[clean] in accounts:
        return aliases[clean]

    hits = [acc for acc in accounts if clean in acc.lower()]
    return hits[0] if len(hits) == 1 else None


def find_store(alias):
    """Return the local_stores entry for an alias (case-insensitive), or None."""
    clean = alias.strip().lower()
    for name, info in get_local_stores().items():
        if str(name).lower() == clean:
            return info
    return None


def resolve_store_path(alias_or_path):
    """Resolve a store alias (or raw path) to an absolute filesystem path."""
    info = find_store(alias_or_path)
    if info is not None:
        path = info.get('path', '') if isinstance(info, dict) else str(info)
        return os.path.expanduser(path)
    expanded = os.path.expanduser(alias_or_path)
    if os.path.exists(expanded):
        return expanded
    return alias_or_path
