"""Generate per-installation keys for the explicit local SQLite profile."""
import json
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured


def instance_keys(directory: Path) -> dict[str, str]:
    path = directory / 'instance.key'
    if not path.exists():
        if (directory / 'local.sqlite3').exists():
            raise ImproperlyConfigured('Restore instance.key for this database before starting')
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, 'w', encoding='ascii') as stream:
                json.dump({'django': secrets.token_urlsafe(64),
                           'mfa': Fernet.generate_key().decode('ascii')}, stream)
    try:
        keys = json.loads(path.read_text(encoding='ascii'))
        if (not isinstance(keys, dict) or not isinstance(keys.get('django'), str)
                or len(keys['django']) < 50 or not isinstance(keys.get('mfa'), str)):
            raise ValueError
        Fernet(keys['mfa'])
        return keys
    except (ValueError, OSError, TypeError):
        raise ImproperlyConfigured('Cannot load local instance keys. Restore instance.key and restart') from None
