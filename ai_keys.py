"""
Storage for AI provider API keys

Keys go in the operating system's credential store (macOS Keychain, Windows
Credential Manager, or Secret Service on Linux) through the keyring package.
Where that isn't available they are kept in memory until the app closes.
They are never written to Page Sage's own files.
"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterable, Optional

SERVICE = 'PageSage'
ENV_VARS = {
    'anthropic': 'ANTHROPIC_API_KEY',
    'openai': 'OPENAI_API_KEY',
}

_memory = {}


def _keychain():
    """Return the keyring module if it has a secure backend, else None"""
    try:
        import keyring
        backend = keyring.get_keyring()
    except Exception:
        return None
    # The "fail" and "null" backends store nothing; keyrings.alt has plain text files
    if type(backend).__module__.startswith(
            ('keyring.backends.fail', 'keyring.backends.null', 'keyrings.alt')):
        return None
    return keyring


def _lookup(provider: str):
    """Return (key, source) for a provider, or (None, None)"""
    if provider not in ENV_VARS:
        return None, None
    if _memory.get(provider):
        return _memory[provider], 'memory'
    keychain = _keychain()
    if keychain:
        try:
            key = keychain.get_password(SERVICE, provider)
            if key:
                return key, 'keychain'
        except Exception:
            pass  # Locked, or access was declined
    key = os.environ.get(ENV_VARS[provider])
    return (key, 'environment') if key else (None, None)


def get_key(provider: str) -> Optional[str]:
    return _lookup(provider)[0]


def get_source(provider: str) -> Optional[str]:
    """Where the key comes from: 'keychain', 'memory', 'environment' or None"""
    return _lookup(provider)[1]


def set_key(provider: str, key: str) -> str:
    """Store a key. Returns 'keychain', or 'memory' if it lasts only this session"""
    if provider not in ENV_VARS:
        raise ValueError('Unknown AI provider')
    keychain = _keychain()
    if keychain:
        try:
            keychain.set_password(SERVICE, provider, key)
            _memory.pop(provider, None)
            return 'keychain'
        except Exception:
            pass
    _memory[provider] = key
    return 'memory'


def delete_key(provider: str) -> bool:
    """Forget a stored key. Returns False if the credential store refused"""
    _memory.pop(provider, None)
    keychain = _keychain()
    if keychain:
        try:
            if keychain.get_password(SERVICE, provider):
                keychain.delete_password(SERVICE, provider)
        except Exception:
            return False
    return True


def migrate_from_databases(paths: Iterable[Path]) -> None:
    """
    Move API keys that older versions saved inside index files to the keychain.
    If there is no keychain the file is left alone, so the key is not lost.
    """
    for path in paths:
        try:
            with closing(sqlite3.connect(str(path))) as conn:
                settings = dict(conn.execute(
                    "SELECT key, value FROM settings WHERE key IN ('ai_api_key', 'ai_provider')"))
                key = settings.get('ai_api_key')
                if key:
                    provider = settings.get('ai_provider')
                    if provider not in ENV_VARS:
                        provider = 'anthropic' if key.startswith('sk-ant-') else 'openai'
                    if get_source(provider) != 'keychain' and set_key(provider, key) != 'keychain':
                        print(f"Warning: {path.name} still contains an unencrypted API key. "
                              "Install keyring (pip install keyring) and restart to move it.")
                        continue
                if 'ai_api_key' in settings:
                    conn.execute("DELETE FROM settings WHERE key = 'ai_api_key'")
                    conn.commit()
                    conn.execute('VACUUM')  # Erase it from the file's free pages too
                    if key:
                        print(f"Moved the API key in {path.name} to your system keychain")
        except sqlite3.Error:
            continue  # Not a readable index
