"""Encryption for secrets stored in the database (Trading 212 keys, ntfy topics).

The master key is a Fernet key kept OUTSIDE the database, in a file readable only by
the service user (default /etc/t212-tracker/master.key), or in the T212_MASTER_KEY
environment variable. Losing the master key makes every stored secret unreadable, so
back it up somewhere safe, separate from the database backups."""
import os

from cryptography.fernet import Fernet, InvalidToken

KEY_FILE = os.getenv("MASTER_KEY_FILE", "/etc/t212-tracker/master.key")
_fernet = None


class VaultError(Exception):
    pass


def generate_key():
    return Fernet.generate_key().decode()


def _cipher():
    global _fernet
    if _fernet is None:
        key = os.getenv("T212_MASTER_KEY", "").strip()
        if not key and os.path.exists(KEY_FILE):
            with open(KEY_FILE, encoding="utf-8") as f:
                key = f.read().strip()
        if not key:
            raise VaultError(f"No master key found. Create {KEY_FILE} (see README: gen-key).")
        try:
            _fernet = Fernet(key.encode())
        except ValueError as e:
            raise VaultError(f"Master key is not a valid Fernet key: {e}") from None
    return _fernet


def encrypt(text):
    return _cipher().encrypt(text.encode("utf-8")).decode("ascii")


def decrypt(token):
    try:
        return _cipher().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise VaultError("Stored secret cannot be decrypted: wrong or changed master key.") from None
