"""SQL for the tracker's writes and baselines: snapshots, drop alerts, weight alerts,
latest positions and account summaries. Every row is tagged with the user it belongs to."""
import json


def baseline_since(c, uid, acct, ticker, since):
    """Oldest snapshot at or after `since`: the start of a change window."""
    return c.execute(
        "SELECT ts, qty, price, ppl FROM snaps WHERE user_id=? AND account=? AND ticker=? AND ts>=?"
        " ORDER BY ts LIMIT 1",
        (uid, acct, ticker, since),
    ).fetchone()


def last_snapshot_ts(c, uid, acct):
    """Time of the newest snapshot of one account, or None."""
    return c.execute("SELECT MAX(ts) FROM snaps WHERE user_id=? AND account=?", (uid, acct)).fetchone()[0]


def insert_snapshot(c, uid, now, acct, ticker, qty, price, ppl, avg):
    c.execute(
        "INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl, avg) VALUES (?,?,?,?,?,?,?,?)",
        (uid, now, acct, ticker, qty, price, ppl, avg))


def drop_alert_since(c, uid, acct, ticker, since):
    """True if a drop alert for this holding was already sent after `since` (cooldown)."""
    return c.execute(
        "SELECT 1 FROM alerts WHERE user_id=? AND account=? AND ticker=? AND ts>?",
        (uid, acct, ticker, since)).fetchone() is not None


def insert_drop_alert(c, uid, now, acct, ticker):
    c.execute("INSERT INTO alerts(user_id, ts, account, ticker) VALUES (?,?,?,?)", (uid, now, acct, ticker))


def insert_weight_alert(c, uid, day, acct, ticker):
    """True when this weight alert is new today (so a push should go out)."""
    cur = c.execute("INSERT OR IGNORE INTO weight_alerts(user_id, day, account, ticker) VALUES (?,?,?,?)",
                    (uid, day, acct, ticker))
    return cur.rowcount > 0


def replace_positions(c, uid, acct, now, parsed):
    """Latest positions for the dashboard and analytics: replaced on every poll."""
    c.execute("DELETE FROM positions_latest WHERE user_id=? AND account=?", (uid, acct))
    for p in parsed:
        c.execute(
            "INSERT INTO positions_latest(user_id, account, ts, ticker, name, ccy, qty, price, ppl,"
            " value, cost, avg) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, acct, now, p["ticker"], p["name"], p["ccy"], p["qty"], p["price"], p["ppl"],
             p["value"], p["cost"], p["avg"]))


def username_of(c, uid):
    row = c.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
    return row[0] if row else "?"


def last_digest(c, uid):
    """When this user's hourly digest was last handled, or None if never."""
    row = c.execute("SELECT last_ts FROM digest_state WHERE user_id=?", (uid,)).fetchone()
    return row[0] if row else None


def set_last_digest(c, uid, ts):
    c.execute("INSERT INTO digest_state(user_id, last_ts) VALUES (?,?)"
              " ON CONFLICT(user_id) DO UPDATE SET last_ts=excluded.last_ts", (uid, ts))


def insert_account_summary(c, uid, now, acct, s):
    """Cost, value and profit as Trading 212 reports them, plus the raw response."""
    inv = s.get("investments") or {}
    c.execute(
        "INSERT INTO account_summary(user_id, ts, account, currency, cash, invested, value, unrealised)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (uid, now, acct, s.get("currency"), s.get("totalCash"), inv.get("totalCost"),
         inv.get("currentValue"), inv.get("unrealizedProfitLoss")))
    c.execute("INSERT INTO summary_snapshots(user_id, ts, account, raw) VALUES (?,?,?,?)",
              (uid, now, acct, json.dumps(s)))
