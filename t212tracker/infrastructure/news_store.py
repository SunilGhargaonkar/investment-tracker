"""Stored headlines and market levels for the Trends tab. Shared by all users: news is public,
and each user's page only picks out the headlines about their own holdings."""
import re
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS news(
  url TEXT PRIMARY KEY, title_key TEXT NOT NULL UNIQUE, title TEXT NOT NULL, source TEXT,
  ts INTEGER NOT NULL, fetched_ts INTEGER NOT NULL, themes TEXT NOT NULL DEFAULT '', tone INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS i_news_ts ON news(ts);
CREATE TABLE IF NOT EXISTS news_symbols(url TEXT NOT NULL, symbol TEXT NOT NULL, PRIMARY KEY(url, symbol));
CREATE INDEX IF NOT EXISTS i_news_symbols ON news_symbols(symbol);
CREATE TABLE IF NOT EXISTS news_fetch(key TEXT PRIMARY KEY, ts INTEGER NOT NULL, ok INTEGER NOT NULL, note TEXT);
CREATE TABLE IF NOT EXISTS market_quotes(symbol TEXT PRIMARY KEY, price REAL, change_pct REAL, ts INTEGER NOT NULL);
"""


def init_schema(c):
    c.executescript(SCHEMA)
    c.commit()


def title_key(title):
    """The same story often comes from several feeds with different links; match it by its words."""
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()[:140]


def save(c, item, now, themes=(), tone=0, symbols=()):
    """Store one headline (once per story) and link it to holdings. Returns the stored story's url."""
    key = title_key(item["title"])
    ts = min(item["ts"] or now, now)  # no dates in the future
    # INSERT OR IGNORE: another run may have stored the same story a moment ago
    c.execute("INSERT OR IGNORE INTO news(url, title_key, title, source, ts, fetched_ts, themes, tone)"
              " VALUES (?,?,?,?,?,?,?,?)",
              (item["url"], key, item["title"][:300], (item["source"] or "")[:80], ts, now, ",".join(themes), tone))
    url, old = c.execute("SELECT url, themes FROM news WHERE title_key=? OR url=? LIMIT 1", (key, item["url"])).fetchone()
    merged = sorted(set(filter(None, old.split(","))) | set(themes))
    if merged != sorted(filter(None, old.split(","))):
        c.execute("UPDATE news SET themes=? WHERE url=?", (",".join(merged), url))
    for s in symbols:
        c.execute("INSERT OR IGNORE INTO news_symbols(url, symbol) VALUES (?,?)", (url, s))
    return url


def mark(c, key, now, ok, note=""):
    c.execute("INSERT OR REPLACE INTO news_fetch(key, ts, ok, note) VALUES (?,?,?,?)", (key, now, 1 if ok else 0, note[:200]))


def start_run(c, now, stale=15 * 60):
    """Only one collection run at a time (the worker thread and t212-manage refresh-news share the database).
    Returns False if another run started less than `stale` seconds ago and has not finished."""
    c.execute("INSERT OR IGNORE INTO news_fetch(key, ts, ok, note) VALUES ('run', 0, 1, '')")
    got = c.execute("UPDATE news_fetch SET ts=?, ok=0, note='running' WHERE key='run' AND (ok=1 OR ts < ?)",
                    (now, now - stale)).rowcount
    c.commit()
    return got == 1


def end_run(c, now):
    c.execute("UPDATE news_fetch SET ok=1, note='done' WHERE key='run'")
    c.commit()


def last_fetch(c, key):
    row = c.execute("SELECT ts FROM news_fetch WHERE key=?", (key,)).fetchone()
    return row[0] if row else 0


def save_quote(c, symbol, price, change_pct, ts):
    c.execute("INSERT OR REPLACE INTO market_quotes(symbol, price, change_pct, ts) VALUES (?,?,?,?)",
              (symbol, price, change_pct, ts))


def prune(c, now, keep_days=7):
    cutoff = now - keep_days * 86400
    c.execute("DELETE FROM news_symbols WHERE url IN (SELECT url FROM news WHERE ts < ?)", (cutoff,))
    c.execute("DELETE FROM news WHERE ts < ?", (cutoff,))


def holdings_to_watch(c):
    """(ticker, Trading 212 name) of every active user's current holdings, demo users' holdings included."""
    try:
        rows = c.execute(
            "SELECT DISTINCT p.ticker, p.name FROM positions_latest p JOIN users u ON u.id = p.user_id"
            " WHERE u.is_disabled = 0 AND p.qty > 0").fetchall()
    except sqlite3.OperationalError:
        return []
    try:
        rows += c.execute("SELECT DISTINCT ticker, NULL FROM demo_positions").fetchall()
    except sqlite3.OperationalError:
        pass
    return rows


# ---- reads for the dashboard: an empty result if the news tables do not exist yet ----

def version(c):
    """Changes whenever new headlines or levels arrive, so cached pages know to re-render."""
    try:
        return c.execute("SELECT MAX(ts) FROM news_fetch").fetchone()[0] or 0
    except sqlite3.OperationalError:
        return 0


def recent(c, since):
    try:
        return c.execute("SELECT url, title, source, ts, themes, tone FROM news WHERE ts >= ? ORDER BY ts DESC",
                         (since,)).fetchall()
    except sqlite3.OperationalError:
        return []


def for_symbols(c, symbols, since):
    """symbol -> [(url, title, source, ts, tone)], newest first."""
    out = {s: [] for s in symbols}
    if not symbols:
        return out
    try:
        rows = c.execute(
            "SELECT s.symbol, n.url, n.title, n.source, n.ts, n.tone FROM news_symbols s JOIN news n ON n.url = s.url"
            f" WHERE n.ts >= ? AND s.symbol IN ({','.join('?' * len(symbols))}) ORDER BY n.ts DESC",
            (since, *symbols)).fetchall()
    except sqlite3.OperationalError:
        return out
    for sym, *rest in rows:
        out[sym].append(tuple(rest))
    return out


def quotes(c):
    """Yahoo symbol -> (price, change %, time)."""
    try:
        return {s: (p, ch, ts) for s, p, ch, ts in c.execute("SELECT symbol, price, change_pct, ts FROM market_quotes")}
    except sqlite3.OperationalError:
        return {}


def last_update(c):
    try:
        return c.execute("SELECT MAX(ts) FROM news_fetch WHERE ok = 1 AND key != 'run'").fetchone()[0]
    except sqlite3.OperationalError:
        return None
