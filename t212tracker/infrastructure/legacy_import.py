"""Merge a database from the single-user days (or any other tracker.db) into one user.

Time-series rows are copied only where they are older than the target's first row for that
user, so rows that already exist are never duplicated and running the import twice is harmless.
Owner trade-history tables have their own keys and are copied with INSERT OR IGNORE."""
import sqlite3

from t212tracker.infrastructure import persistence as store

TIME_TABLES = ("snaps", "account_summary", "alerts", "summary_snapshots")
HISTORY_TABLES = ("orders_hist", "fills", "dividends", "cash_tx", "sync_state")


def _columns(c, table):
    return [r[1] for r in c.execute(f"PRAGMA table_info({table})")]


def _tables(c):
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def import_into_user(target, src_path, uid):
    """Returns {table: rows copied}. `target` is a connection to the live database."""
    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)  # never writes to the source
    try:
        src_tables = _tables(src)
        counts = {}
        for table in TIME_TABLES:
            if table not in src_tables or table not in _tables(target):
                continue
            first = target.execute(f"SELECT MIN(ts) FROM {table} WHERE user_id=?", (uid,)).fetchone()[0]
            cols = [c for c in _columns(src, table) if c in _columns(target, table) and c != "user_id"]
            where, params = ("WHERE ts < ?", (first,)) if first is not None else ("", ())
            rows = src.execute(f"SELECT {', '.join(cols)} FROM {table} {where}", params).fetchall()
            if rows:
                marks = ", ".join("?" * (len(cols) + 1))
                target.executemany(
                    f"INSERT INTO {table}({', '.join(cols)}, user_id) VALUES ({marks})",
                    [tuple(r) + (uid,) for r in rows])
            counts[table] = len(rows)
        for table in HISTORY_TABLES:
            if table not in src_tables or table not in _tables(target):
                continue
            cols = [c for c in _columns(src, table) if c in _columns(target, table)]
            rows = src.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
            if rows:
                marks = ", ".join("?" * len(cols))
                target.executemany(f"INSERT OR IGNORE INTO {table}({', '.join(cols)}) VALUES ({marks})", rows)
            counts[table] = len(rows)
        # the hourly cache only moves forward, so drop it and let the next build rebuild every hour
        target.execute("DELETE FROM snaps_hourly WHERE user_id=?", (uid,))
        target.commit()
        return counts
    finally:
        src.close()
