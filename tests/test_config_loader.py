import os
import sys

# Ensure scripts/ is on sys.path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import config_loader


def test_get_config_loads_or_defaults():
    cfg = config_loader.get_config()
    assert isinstance(cfg, dict)
    assert 'default_timezone' in cfg


def test_get_default_timezone():
    tz = config_loader.get_default_timezone()
    assert isinstance(tz, str)
    assert len(tz) > 0


def test_get_priority_account():
    pri = config_loader.get_priority_account()
    assert pri is not None


def test_get_account_roles():
    roles = config_loader.get_account_roles()
    assert isinstance(roles, dict)
    # If config.yaml is present, check keys
    if roles:
        assert 'official' in roles or 'personal' in roles or 'work' in roles


def test_resolve_account_key():
    accounts = {
        'official@example.com': {},
        'personal@example.com': {},
        'work': {},
    }
    # Exact match
    assert config_loader.resolve_account_key('personal@example.com', accounts) == 'personal@example.com'
    # Unique substring match
    resolved = config_loader.resolve_account_key('personal', accounts)
    assert resolved == 'personal@example.com'
    # Unknown key: never guess
    assert config_loader.resolve_account_key('nonexistent', accounts) is None
    # Ambiguous substring: never guess
    assert config_loader.resolve_account_key('example.com', accounts) is None
    # Case-insensitive exact key
    assert config_loader.resolve_account_key('WORK', accounts) == 'work'


def test_resolve_store_path():
    path = config_loader.resolve_store_path('all')
    assert path is not None
    assert not path.startswith('~')  # should be expanded


def test_fallback_config_when_missing(monkeypatch):
    monkeypatch.setattr(config_loader, 'find_config_file', lambda: None)
    config_loader._CONFIG_CACHE = None
    cfg = config_loader.get_config()
    assert cfg == {}
    assert config_loader.get_default_timezone() == 'Asia/Kolkata'
    assert 'accounts.conf' in config_loader.get_accounts_conf_path()
    # Reset cache
    config_loader._CONFIG_CACHE = None
