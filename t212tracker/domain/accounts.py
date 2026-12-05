"""Rules about users, passwords and connected accounts. Pure logic: no database, no network."""
import hashlib
import hmac
import re
import secrets

T212_ACCOUNTS = ("ISA", "INVEST")  # the two Trading 212 accounts the app tracks
INR_ACCOUNTS = ("ICICI",)          # ICICI Direct (India): in rupees, never added to the GBP totals
ACCOUNTS = T212_ACCOUNTS + INR_ACCOUNTS
INR_SYM = "₹"

USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,32}$")
RESERVED_NAMES = {"login", "logout", "settings", "change-password", "healthz", "static", "admin", "api"}
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{12,64}$")  # ntfy topic names

DEFAULT_PASSWORD = "Test@12345"  # every new user gets this, and must change it at first login
MIN_PASSWORD = 12
SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=64)


def valid_username(name):
    """Usernames appear in the dashboard address, so names that clash with site pages are refused."""
    return bool(USERNAME_RE.match(name or "")) and name not in RESERVED_NAMES


def valid_topic(topic):
    return bool(TOPIC_RE.match(topic or ""))


def check_new_password(password):
    """Raises ValueError with a message the user can act on."""
    if password == DEFAULT_PASSWORD:
        raise ValueError("Choose a password other than the default.")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Password must be at least {MIN_PASSWORD} characters.")


def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${salt.hex()}${dk.hex()}"


def verify_password(password, stored):
    try:
        _, n, r, p, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
                            n=int(n), r=int(r), p=int(p), dklen=len(dk_hex) // 2)
    except ValueError:
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)
