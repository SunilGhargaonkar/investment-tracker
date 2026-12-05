"""Database schema, migrations, user accounts and encrypted per-user secrets.

Every tracker table carries user_id. Rows written before multi-user support belong to
user 1, so create that user first (t212-manage create-user) on an existing database."""
import sqlite3
import time

from t212tracker.domain.accounts import (
    ACCOUNTS, DEFAULT_PASSWORD, MIN_PASSWORD, check_new_password, hash_password, valid_username,
    verify_password)
from t212tracker.infrastructure import crypto as vault


LOGIN_WINDOW = 15 * 60   # seconds
LOGIN_MAX_FAILS = 5      # locks out at 2x this many failures (username or IP) inside LOGIN_WINDOW

# tables that gained a user_id column; rows already in them belong to user 1.
# positions_latest and weight_alerts have keys that need user_id too: see migrate().
USER_TABLES = ("snaps", "account_summary", "alerts", "summary_snapshots")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
  is_disabled INTEGER NOT NULL DEFAULT 0, must_change INTEGER NOT NULL DEFAULT 0,
  created_ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS credentials(
  user_id INTEGER NOT NULL REFERENCES users(id), account TEXT NOT NULL,
  api_key_enc TEXT NOT NULL, api_secret_enc TEXT NOT NULL, updated_ts INTEGER NOT NULL,
  PRIMARY KEY(user_id, account));
CREATE TABLE IF NOT EXISTS user_settings(
  user_id INTEGER PRIMARY KEY REFERENCES users(id), ntfy_topic_enc TEXT, updated_ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS login_attempts(ts INTEGER NOT NULL, username TEXT, ip TEXT);
CREATE TABLE IF NOT EXISTS broker_sessions(
  user_id INTEGER NOT NULL REFERENCES users(id), account TEXT NOT NULL,
  token_enc TEXT NOT NULL, created_ts INTEGER NOT NULL, PRIMARY KEY(user_id, account));
CREATE TABLE IF NOT EXISTS digest_state(user_id INTEGER PRIMARY KEY REFERENCES users(id), last_ts INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS i_login_ts ON login_attempts(ts);
CREATE TABLE IF NOT EXISTS snaps(ts INTEGER, account TEXT, ticker TEXT,
  qty REAL, price REAL, ppl REAL, avg REAL, user_id INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS i_snaps ON snaps(account, ticker, ts);
CREATE INDEX IF NOT EXISTS i_snaps_ts ON snaps(ts);
CREATE TABLE IF NOT EXISTS alerts(ts INTEGER, account TEXT, ticker TEXT,
  user_id INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS account_summary(ts INTEGER, account TEXT, currency TEXT,
  cash REAL, invested REAL, value REAL, unrealised REAL, user_id INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS summary_snapshots(ts INTEGER, account TEXT, raw TEXT,
  user_id INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS demo_positions(user_id INTEGER NOT NULL REFERENCES users(id), account TEXT NOT NULL,
  ticker TEXT NOT NULL, qty REAL NOT NULL, avg REAL NOT NULL, source_user_id INTEGER NOT NULL,
  PRIMARY KEY(user_id, account, ticker));
"""


def connect(path):
    c = sqlite3.connect(path, timeout=30)  # wait for other writers instead of failing
    c.execute("PRAGMA journal_mode=WAL")   # the web app can read while the tracker writes
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _columns(c, table):
    return {row[1] for row in c.execute(f"PRAGMA table_info({table})")}


def migrate(c):
    """Create tables and add user_id to databases made by the single-user tracker."""
    c.executescript(SCHEMA)
    if "must_change" not in _columns(c, "users"):
        c.execute("ALTER TABLE users ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0")
    for table in USER_TABLES:
        if "user_id" not in _columns(c, table):
            c.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
    c.execute("CREATE INDEX IF NOT EXISTS i_snaps_user ON snaps(user_id, account, ticker, ts)")
    # positions_latest is replaced on every poll, so an old version is simply dropped
    if _exists(c, "positions_latest") and "user_id" not in _columns(c, "positions_latest"):
        c.execute("DROP TABLE positions_latest")
    c.execute(
        "CREATE TABLE IF NOT EXISTS positions_latest(user_id INTEGER NOT NULL, account TEXT,"
        " ts INTEGER, ticker TEXT, name TEXT, ccy TEXT, qty REAL, price REAL, ppl REAL,"
        " value REAL, cost REAL, avg REAL, PRIMARY KEY(user_id, account, ticker))"
    )
    # weight_alerts: one row per day per holding; keep the old rows, owned by user 1
    if _exists(c, "weight_alerts") and "user_id" not in _columns(c, "weight_alerts"):
        c.execute("ALTER TABLE weight_alerts RENAME TO weight_alerts_old")
    c.execute(
        "CREATE TABLE IF NOT EXISTS weight_alerts(user_id INTEGER NOT NULL DEFAULT 1, day TEXT,"
        " account TEXT, ticker TEXT, PRIMARY KEY(user_id, day, account, ticker))"
    )
    if _exists(c, "weight_alerts_old"):
        c.execute("INSERT OR IGNORE INTO weight_alerts(user_id, day, account, ticker)"
                  " SELECT 1, day, account, ticker FROM weight_alerts_old")
        c.execute("DROP TABLE weight_alerts_old")
    # snaps_hourly is a cache rebuilt from snaps, so an old version is simply dropped
    if _exists(c, "snaps_hourly") and "user_id" not in _columns(c, "snaps_hourly"):
        c.execute("DROP TABLE snaps_hourly")
    c.execute(
        "CREATE TABLE IF NOT EXISTS snaps_hourly(user_id INTEGER NOT NULL, account TEXT,"
        " ticker TEXT, hour TEXT, ts INTEGER, qty REAL, price REAL, ppl REAL,"
        " PRIMARY KEY(user_id, account, ticker, hour))"
    )
    c.commit()


def _exists(c, table):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


# ---- users ---------------------------------------------------------------------


def create_user(c, username, password=DEFAULT_PASSWORD):
    """New users get the default password and must change it at first login."""
    if not valid_username(username):
        raise ValueError("Username must be 3-32 characters: lowercase letters, digits, - or _, and not reserved.")
    must_change = 1 if password == DEFAULT_PASSWORD else 0
    c.execute("INSERT INTO users(username, password_hash, must_change, created_ts) VALUES (?,?,?,?)",
              (username, hash_password(password), must_change, int(time.time())))
    c.commit()
    return c.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0]


def get_user(c, username):
    return c.execute("SELECT id, username, is_disabled FROM users WHERE username=?",
                     (username,)).fetchone()


def must_change_password(c, user_id):
    row = c.execute("SELECT must_change FROM users WHERE id=?", (user_id,)).fetchone()
    return bool(row and row[0])


def set_password(c, user_id, password):
    """A user's own change: must be new and at least MIN_PASSWORD characters."""
    check_new_password(password)
    c.execute("UPDATE users SET password_hash=?, must_change=0 WHERE id=?",
              (hash_password(password), user_id))
    c.commit()


def reset_password(c, user_id):
    """Owner action: back to the default password, which the user must change at next login."""
    c.execute("UPDATE users SET password_hash=?, must_change=1 WHERE id=?",
              (hash_password(DEFAULT_PASSWORD), user_id))
    c.commit()


def delete_user(c, user_id):
    """Removes the user and everything stored for them: keys, topic, snapshots, alerts."""
    username = c.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()[0]
    for table in ("snaps", "snaps_hourly", "account_summary", "alerts", "weight_alerts",
                  "positions_latest", "summary_snapshots", "credentials", "user_settings", "digest_state",
                  "demo_positions", "broker_sessions"):
        if _exists(c, table) and "user_id" in _columns(c, table):
            c.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
    c.execute("DELETE FROM login_attempts WHERE username=?", (username,))
    c.execute("DELETE FROM users WHERE id=?", (user_id,))
    c.commit()
    return username


def check_login(c, username, password, ip, now=None):
    """Returns the user id, or None. Failed attempts are counted per username and per IP."""
    now = now or int(time.time())
    since = now - LOGIN_WINDOW
    fails = c.execute(
        "SELECT COUNT(*) FROM login_attempts WHERE ts>? AND (username=? OR ip=?)",
        (since, username, ip)).fetchone()[0]
    if fails >= LOGIN_MAX_FAILS * 2:  # locked: too many failures for this name or address in the window
        return None
    row = c.execute("SELECT id, password_hash, is_disabled FROM users WHERE username=?",
                    (username,)).fetchone()
    ok = bool(row) and not row[2] and verify_password(password, row[1])
    if not ok:
        c.execute("INSERT INTO login_attempts VALUES (?,?,?)", (now, username, ip))
        c.commit()
        return None
    c.execute("DELETE FROM login_attempts WHERE username=?", (username,))
    c.commit()
    return row[0]


# ---- secrets -------------------------------------------------------------------

def save_credentials(c, user_id, account, api_key, api_secret):
    if account not in ACCOUNTS:
        raise ValueError(f"Unknown account {account}")
    c.execute(
        "INSERT INTO credentials VALUES (?,?,?,?,?) ON CONFLICT(user_id, account) DO UPDATE SET"
        " api_key_enc=excluded.api_key_enc, api_secret_enc=excluded.api_secret_enc,"
        " updated_ts=excluded.updated_ts",
        (user_id, account, vault.encrypt(api_key), vault.encrypt(api_secret), int(time.time())))
    c.commit()


def delete_credentials(c, user_id, account):
    c.execute("DELETE FROM credentials WHERE user_id=? AND account=?", (user_id, account))
    c.execute("DELETE FROM broker_sessions WHERE user_id=? AND account=?", (user_id, account))
    c.commit()


def load_credential(c, user_id, account):
    """(key, secret) for one account, or None."""
    row = c.execute("SELECT api_key_enc, api_secret_enc FROM credentials WHERE user_id=? AND account=?",
                    (user_id, account)).fetchone()
    return (vault.decrypt(row[0]), vault.decrypt(row[1])) if row else None


def save_session(c, user_id, account, token, now=None):
    """The daily session token of a broker that needs one (ICICI), encrypted like the keys."""
    c.execute(
        "INSERT INTO broker_sessions VALUES (?,?,?,?) ON CONFLICT(user_id, account) DO UPDATE SET"
        " token_enc=excluded.token_enc, created_ts=excluded.created_ts",
        (user_id, account, vault.encrypt(token), int(now or time.time())))
    c.commit()


def load_session(c, user_id, account):
    """(token, created_ts), or None if the user has not logged in or the session was cleared."""
    row = c.execute("SELECT token_enc, created_ts FROM broker_sessions WHERE user_id=? AND account=?",
                    (user_id, account)).fetchone()
    return (vault.decrypt(row[0]), row[1]) if row else None


def clear_session(c, user_id, account):
    c.execute("DELETE FROM broker_sessions WHERE user_id=? AND account=?", (user_id, account))
    c.commit()


def load_credentials(c, user_id):
    """{account: (key, secret)} for the accounts this user has connected."""
    rows = c.execute("SELECT account, api_key_enc, api_secret_enc FROM credentials WHERE user_id=?",
                     (user_id,)).fetchall()
    return {acct: (vault.decrypt(k), vault.decrypt(s)) for acct, k, s in rows}


def connected_accounts(c, user_id):
    return [r[0] for r in c.execute("SELECT account FROM credentials WHERE user_id=? ORDER BY account",
                                    (user_id,))]


def save_ntfy_topic(c, user_id, topic):
    enc = vault.encrypt(topic) if topic else None
    c.execute(
        "INSERT INTO user_settings VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET"
        " ntfy_topic_enc=excluded.ntfy_topic_enc, updated_ts=excluded.updated_ts",
        (user_id, enc, int(time.time())))
    c.commit()


def load_ntfy_topic(c, user_id):
    row = c.execute("SELECT ntfy_topic_enc FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
    return vault.decrypt(row[0]) if row and row[0] else None


def active_user_ids(c):
    return [r[0] for r in c.execute("SELECT DISTINCT c.user_id FROM credentials c"
                                    " JOIN users u ON u.id=c.user_id WHERE u.is_disabled=0"
                                    " ORDER BY c.user_id")]
