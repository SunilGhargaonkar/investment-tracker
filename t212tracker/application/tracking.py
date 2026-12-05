"""Use cases of the tracker: poll each user's accounts, record snapshots, raise alerts
and send the hourly digest. Rules come from the domain, storage from infrastructure."""
import time

from t212tracker import config
from t212tracker.domain import icici as icici_rules
from t212tracker.domain.accounts import INR_ACCOUNTS, INR_SYM
from t212tracker.domain.positions import concentration_alerts, parse_position
from t212tracker.infrastructure import persistence as store
from t212tracker.infrastructure.crypto import VaultError
from t212tracker.infrastructure import tracking_store as repo
from t212tracker.infrastructure import icici as icici_api
from t212tracker.infrastructure import trading212
from t212tracker.infrastructure.notifications import notify

WARNED = set()  # (user, account) pairs already reported, so each warning prints once


def sym_of(acct):
    """Currency symbol for an account: rupees for ICICI, the configured symbol (pounds) otherwise."""
    return INR_SYM if acct in INR_ACCOUNTS else config.SYM


def money(m, sym=None):
    return f"{'+' if m >= 0 else '-'}{sym or config.SYM}{abs(m):,.2f}"


def fetch_parsed(c, user_id, acct, creds):
    """[(raw, parsed position)] for one account, from whichever broker holds it."""
    if acct in INR_ACCOUNTS:
        session = store.load_session(c, user_id, acct)
        if not session:
            raise icici_api.SessionExpired("not logged in to ICICI today. Log in in Settings.")
        raws = icici_api.fetch_holdings(*creds, session[0], exchanges=config.ICICI_EXCHANGES)
        return [(raw, p) for raw in raws if (p := icici_rules.parse_holding(raw))]
    return [(raw, parse_position(raw)) for raw in trading212.fetch_positions(*creds)]


def icici_due(c, user_id, acct, now):
    """ICICI prices only move in Indian market hours, so polls outside them are skipped,
    unless the last snapshot is old (e.g. after a restart) and the dashboard needs data."""
    if not config.ICICI_MARKET_HOURS_ONLY or icici_rules.market_open(now):
        return True
    last = repo.last_snapshot_ts(c, user_id, acct)
    return last is None or now - last > config.ICICI_STALE_SECONDS


def session_expired(c, user_id, acct, now, topic, who, error):
    """The daily ICICI login is missing or has run out: one push a day, never a crash."""
    print(f"{who} {acct} {error}")
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if repo.insert_weight_alert(c, user_id, day, acct, "_session"):  # once-a-day marker
        notify(f"Log in to {acct}",
               f"Your {acct} session has ended, so {acct} holdings are not being tracked. "
               "Open Settings in the tracker and press 'Log in to ICICI'.", topic=topic, who=who)
    c.commit()


def change(c, uid, acct, ticker, qty, price, ppl, now, window):
    """Change vs the oldest snapshot inside the window.
    Returns (pct, money, age_hours) or None if no usable baseline."""
    row = repo.baseline_since(c, uid, acct, ticker, now - window)
    if not row:
        return None
    ts, b_qty, b_price, b_ppl = row
    if abs(b_qty - qty) > 1e-6 or not b_price or now - ts < 60:
        return None  # position size changed (buy/sell) or no real history yet
    return (price / b_price - 1) * 100, ppl - b_ppl, (now - ts) / 3600


def check_weights(c, uid, acct, parsed, now, topic, who=""):
    """Push once per day per holding when it is above MAX_WEIGHT_PCT of the account."""
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    for ticker, w in concentration_alerts(parsed, config.MAX_WEIGHT):
        if repo.insert_weight_alert(c, uid, day, acct, ticker):
            sym = ticker.split("_")[0]
            notify(
                f"{sym} is {w:.0f}% of {acct}",
                f"{sym} is {w:.1f}% of your {acct} holdings (limit {config.MAX_WEIGHT:.0f}%). "
                "Cash is not counted. Consider whether that is what you want.",
                topic=topic, who=who,
            )
    c.commit()


def poll_account(c, acct, creds, now, user_id=1, topic=None, who=None):
    who = who or f"[user {user_id}]"
    sym = sym_of(acct)
    rows = []
    parsed = []
    for raw, p in fetch_parsed(c, user_id, acct, creds):
        parsed.append(p)
        t = p["ticker"]
        qty, price, ppl = p["qty"], p["price"], p["ppl"]
        if p["avg"] is None and (user_id, acct) not in WARNED:
            WARNED.add((user_id, acct))
            print(f"{who} {acct} no average price in API response, position keys: {sorted(raw)}")
        h1 = change(c, user_id, acct, t, qty, price, ppl, now, 3600)
        d1 = change(c, user_id, acct, t, qty, price, ppl, now, 86400)
        rows.append((t.split("_")[0], price, h1, d1, ppl))
        repo.insert_snapshot(c, user_id, now, acct, t, qty, price, ppl, p["avg"])

        if d1 and d1[0] <= -config.DROP_PCT and not repo.drop_alert_since(c, user_id, acct, t, now - config.COOLDOWN):
            repo.insert_drop_alert(c, user_id, now, acct, t)
            last_hour = money(h1[1], sym) if h1 else "n/a (not enough history yet)"
            notify(
                f"{t.split('_')[0]} down {abs(d1[0]):.1f}% ({acct})",
                f"{t.split('_')[0]} in your {acct} is down {abs(d1[0]):.1f}% "
                f"over the last {d1[2]:.1f}h ({money(d1[1], sym)}).\n"
                f"Last hour: {last_hour}.\n"
                f"Have a look at it and decide whether to hold or withdraw.",
                urgent=True, topic=topic, who=who,
            )
    c.commit()

    # latest positions for the dashboard and analytics, then the concentration check
    repo.replace_positions(c, user_id, acct, now, parsed)
    if acct in INR_ACCOUNTS:  # ICICI has no summary endpoint: totals come from the holdings
        repo.insert_account_summary(c, user_id, now, acct, icici_rules.summary_from(parsed))
    c.commit()
    check_weights(c, user_id, acct, parsed, now, topic, who=who)

    # console table
    print(f"\n{who} {acct} {time.strftime('%H:%M:%S')}")
    print(f"{'Fund':<10}{'Price':>10}{'1h %':>8}{'1h '+sym:>11}{'24h %':>8}{'24h '+sym:>12}")
    cash = lambda v: money(v, sym)  # noqa: E731
    for n, price, h1, d1, _ in sorted(rows, key=lambda r: (r[3] or (0, 0, 0))[0]):
        f = lambda x, i, fmt: fmt(x[i]) if x else "-"
        print(
            f"{n:<10}{price:>10,.2f}{f(h1,0,lambda v:f'{v:+.1f}'):>8}"
            f"{f(h1,1,cash):>11}{f(d1,0,lambda v:f'{v:+.1f}'):>8}{f(d1,1,cash):>12}"
        )
    return rows


def save_summary(c, user_id, acct, creds, now):
    s = trading212.fetch_summary(*creds)
    inv = s.get("investments") or {}
    if "totalCost" not in inv and (user_id, acct) not in WARNED:
        WARNED.add((user_id, acct))
        print(f"[user {user_id} {acct}] unexpected summary response, keys: {sorted(s)} / {sorted(inv)}")
    repo.insert_account_summary(c, user_id, now, acct, s)  # raw copy kept too: field names are not confirmed
    c.commit()


def account_digest(acct, rows):
    """Lines of the digest for one account: money gained or lost in the last hour and 24 hours,
    in the account's own currency (rupees are never added to pounds)."""
    sym = sym_of(acct)
    money_ = lambda v: money(v, sym)  # noqa: E731
    hs = [r[2] for r in rows if r[2]]
    ds = [r[3] for r in rows if r[3]]
    worst = sorted((r for r in rows if r[2]), key=lambda r: r[2][1])[:3]
    lines = [
        f"{acct} last hour: {money_(sum(h[1] for h in hs))}",
        f"{acct} last 24h: {money_(sum(d[1] for d in ds))}",
    ]
    if worst:
        lines.append("Weakest 1h: " + ", ".join(f"{r[0]} {money_(r[2][1])}" for r in worst))
    return lines


def send_digest_if_due(c, user_id, now, topic, lines, who=""):
    """One push per user per DIGEST_SECONDS, on the user's own timer. The timer only moves
    when the digest is sent, so a failed poll cannot skip an hour."""
    last = repo.last_digest(c, user_id)
    if last is None:  # first time: start the clock, first digest one interval later
        repo.set_last_digest(c, user_id, now)
        c.commit()
        return
    if now - last < config.DIGEST_SECONDS or not lines:
        return
    notify("Hourly update", "\n".join(lines), topic=topic, who=who)
    repo.set_last_digest(c, user_id, now)
    c.commit()


def poll_user(c, user_id, now):
    """Poll every connected account of one user, then send that user's digest.
    Returns False if their secrets cannot be read."""
    who = f"[user {user_id} {repo.username_of(c, user_id)}]"
    try:
        creds = store.load_credentials(c, user_id)
        topic = store.load_ntfy_topic(c, user_id)
    except VaultError as e:
        print(f"{who} {e}")
        return False
    lines = []
    for acct, cred in creds.items():
        if acct in INR_ACCOUNTS and not icici_due(c, user_id, acct, now):
            continue  # Indian markets are shut: nothing has moved
        try:
            rows = poll_account(c, acct, cred, now, user_id=user_id, topic=topic, who=who)
            lines.extend(account_digest(acct, rows))
        except icici_api.SessionExpired as e:
            session_expired(c, user_id, acct, now, topic, who, e)
            lines.append(f"{acct}: log in again in Settings to keep tracking it")
            continue
        except Exception as e:  # keep running through network/API hiccups
            print(f"{who} {acct} error: {e}")
            lines.append(f"{acct}: could not read your holdings this hour ({str(e)[:80]})")
        if acct in INR_ACCOUNTS:
            continue  # its summary was saved with the holdings
        try:
            save_summary(c, user_id, acct, cred, now)
        except Exception as e:
            print(f"{who} {acct} summary error: {e}")
    send_digest_if_due(c, user_id, now, topic, lines, who=who)
    return True
