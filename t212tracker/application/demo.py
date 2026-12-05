"""Demo users: a made-up portfolio for showing the app, priced live from a real user's tracked prices.

Only market prices are taken from the source user. The demo's holdings, quantities and buy prices are
its own, so nothing about the source user's portfolio (what they hold in what size, cost, profit)
shows on the demo dashboard. A demo user has no Trading 212 keys; the worker writes a new demo
snapshot whenever the source user is polled."""
import os

from t212tracker.domain.instruments import symbol
from t212tracker.infrastructure import persistence as store

FX_GBP_PER_USD = float(os.getenv("GBP_PER_USD", "0.74"))
BACKFILL_STEP = 15 * 60   # history before the demo existed: one snapshot every 15 minutes
MAX_HOLDINGS = 25
INVESTED = 32500          # GBP: what the demo portfolio cost, at the moment it is created
PROFIT = 58493            # GBP: its total profit/loss at that moment

# (symbol, account, share of the portfolio's value, value / cost). Well-known names and smaller companies;
# most are long-held winners, a few are under water, as in a real portfolio.
PLAN = [
    ("VUAGl", "ISA", 12, 1.55), ("AAPL", "ISA", 7, 2.4), ("MSFT", "ISA", 6, 1.9), ("NVDA", "ISA", 10, 5.5),
    ("GOOGL", "ISA", 5, 2.2), ("PLTR", "ISA", 8, 7.0), ("AVGO", "ISA", 6, 4.0), ("FB", "ISA", 4, 0.92),
    ("NFLX", "ISA", 3, 0.85), ("BLK", "ISA", 3, 1.35), ("VXUSl", "ISA", 3, 1.1), ("WDC", "ISA", 2, 2.8),
    ("SHOP", "ISA", 3, 1.6),
    ("AMZN", "INVEST", 5, 1.8), ("DUOL", "INVEST", 2, 0.72), ("NET", "INVEST", 3, 3.1), ("AIR", "INVEST", 2, 1.25),
    ("HOOD", "INVEST", 3, 3.6), ("UBER", "INVEST", 2, 0.94), ("CRWD", "INVEST", 3, 1.7), ("SOFI", "INVEST", 2, 2.5),
    ("NBIS", "INVEST", 2, 0.68), ("ANT", "INVEST", 4, 2.9),
]
BIG_WINNER = 2.5  # value / cost at or above this: scaled separately so the totals land exactly
SWING = 3.0       # past price moves are exaggerated this many times, so a month of history shows clear ups and
                  # downs; today's price (and so today's totals) is unchanged, and live updates use real prices


def _swing(price, today):
    """A past price, its distance from today's price exaggerated SWING times (on a ratio scale, so never <= 0)."""
    return today * (price / today) ** SWING


def _fx(ticker):
    return 1.0 if "_US_" not in ticker else FX_GBP_PER_USD  # GBP-listed lines are already in pounds


def _price_series(c, source, ticker):
    """[(ts, price)] for one instrument from the source user's snapshots, oldest first (any account)."""
    return c.execute("SELECT ts, MAX(price) FROM snaps WHERE user_id=? AND ticker=? AND price>0"
                     " GROUP BY ts ORDER BY ts", (source, ticker)).fetchall()


def _source_tickers(c, source):
    """symbol -> Trading 212 ticker for what the source user tracks now."""
    rows = c.execute("SELECT DISTINCT ticker FROM snaps WHERE user_id=? AND ts >="
                     " (SELECT MAX(ts) FROM snaps WHERE user_id=?) - 86400", (source, source)).fetchall()
    return {symbol(t): t for (t,) in rows}


def _snap_rows(uid, positions, ts, prices):
    """Snapshot rows for the demo at one time, from the latest price of each instrument at or before ts."""
    out = []
    for acct, ticker, qty, avg in positions:
        price = prices.get(ticker)
        if price:
            ppl = (price - avg) * qty * _fx(ticker)
            out.append((uid, ts, acct, ticker, qty, price, round(ppl, 2), avg))
    return out


def _insert(c, rows):
    c.executemany("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl, avg) VALUES (?,?,?,?,?,?,?,?)",
                  rows)


def _scales(chosen, value, cost):
    """Two multipliers, for the big winners and for the rest, so the holdings add up to the wanted
    value and cost exactly."""
    va = sum(w for _, _, w, r in chosen if r >= BIG_WINNER)
    ca = sum(w / r for _, _, w, r in chosen if r >= BIG_WINNER)
    vb = sum(w for _, _, w, r in chosen if r < BIG_WINNER)
    cb = sum(w / r for _, _, w, r in chosen if r < BIG_WINNER)
    det = va * cb - vb * ca
    if not det:
        raise ValueError("The demo stocks cannot reach that profit; try other figures.")
    a, b = (value * cb - vb * cost) / det, (va * cost - value * ca) / det
    if a < 0 or b < 0:
        raise ValueError(f"A return of {value / cost * 100 - 100:+.0f}% is outside what the demo stocks can show; "
                         "try other figures.")
    return a, b


def is_demo(c, uid):
    return c.execute("SELECT 1 FROM demo_positions WHERE user_id=? LIMIT 1", (uid,)).fetchone() is not None


def create(c, username, source, invested=INVESTED, profit=PROFIT, replace=False):
    """Create a demo user (or rebuild an existing demo user's portfolio, keeping its login) whose holdings
    cost `invested` and show `profit` at today's prices, with history back to the source's first snapshot.
    Returns (user id, [(symbol, account, qty)])."""
    available = _source_tickers(c, source)
    chosen = [p for p in PLAN if p[0] in available][:MAX_HOLDINGS]
    if len(chosen) < 3:
        raise ValueError("The source user tracks too few of the demo stocks; pick a user with more holdings.")
    a, b = _scales(chosen, invested + profit, invested)
    series = {available[sym]: _price_series(c, source, available[sym]) for sym, *_ in chosen}
    positions = []
    for sym, acct, weight, ratio in chosen:
        ticker = available[sym]
        price = series[ticker][-1][1]
        value = weight * (a if ratio >= BIG_WINNER else b)              # GBP today
        qty = round(value / (price * _fx(ticker)), 4)
        positions.append((acct, ticker, qty, round(price / ratio, 4)))  # buy price: today's price / (value / cost)

    existing = store.get_user(c, username)
    if replace:
        if not existing or not is_demo(c, existing[0]):
            raise ValueError(f"{username} is not a demo user; only demo users can be rebuilt.")
        uid = existing[0]
        for table in ("snaps", "snaps_hourly", "demo_positions"):
            c.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
    else:
        uid = store.create_user(c, username)
    c.executemany("INSERT INTO demo_positions(user_id, account, ticker, qty, avg, source_user_id) VALUES (?,?,?,?,?,?)",
                  [(uid, acct, t, q, avg, source) for acct, t, q, avg in positions])

    # history: walk all instruments forward together so every demo snapshot has the same time per account.
    # An instrument tracked from a later date starts at its first known price, so the line does not jump.
    times = sorted({ts for s in series.values() for ts, _ in s})
    today = {t: s[-1][1] for t, s in series.items()}
    idx, last_written = {t: 0 for t in series}, None
    prices = {t: _swing(s[0][1], today[t]) for t, s in series.items()}
    for ts in times:
        for t, s in series.items():
            while idx[t] < len(s) and s[idx[t]][0] <= ts:
                prices[t] = _swing(s[idx[t]][1], today[t])
                idx[t] += 1
        if last_written is None or ts - last_written >= BACKFILL_STEP or ts == times[-1]:
            _insert(c, _snap_rows(uid, positions, ts, prices))
            last_written = ts
    c.commit()
    return uid, [(symbol(t), a, q) for a, t, q, _ in positions]


def update(c):
    """Add a demo snapshot for every demo user whose source user has been polled since. Returns updated user ids."""
    updated = []
    for uid, source in c.execute("SELECT DISTINCT user_id, source_user_id FROM demo_positions").fetchall():
        latest = c.execute("SELECT MAX(ts) FROM snaps WHERE user_id=?", (source,)).fetchone()[0]
        mine = c.execute("SELECT MAX(ts) FROM snaps WHERE user_id=?", (uid,)).fetchone()[0]
        if latest is None or (mine is not None and latest <= mine):
            continue
        positions = c.execute("SELECT account, ticker, qty, avg FROM demo_positions WHERE user_id=?", (uid,)).fetchall()
        # prices from the source's newest poll; if it no longer tracks one, keep the demo's last price for it
        prices = dict(c.execute("SELECT ticker, MAX(price) FROM snaps WHERE ts=? AND user_id=? AND price>0"
                                " GROUP BY ticker", (latest, source)).fetchall())
        for acct, ticker, _, _ in positions:
            if not prices.get(ticker):
                row = c.execute("SELECT price FROM snaps WHERE user_id=? AND account=? AND ticker=?"
                                " ORDER BY ts DESC LIMIT 1", (uid, acct, ticker)).fetchone()
                if row:
                    prices[ticker] = row[0]
        _insert(c, _snap_rows(uid, positions, latest, prices))
        updated.append(uid)
    c.commit()
    return updated
