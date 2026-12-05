#!/usr/bin/env python3
"""Dashboard for one user: profit/loss per holding and for the whole portfolio
(ISA + Invest) over today, 7 days, 30 days, 1 year and all recorded history,
plus each holding hour by hour for a day picked from a calendar.

render_page(conn, user_id) returns the HTML; web.py serves it after login."""
import functools
import html
import json
import math
import os
import sqlite3
import time

from t212tracker.domain import predict, trends
from t212tracker.domain.accounts import INR_ACCOUNTS, INR_SYM
from t212tracker.domain.instruments import ALIASES, NAMES, symbol  # noqa: F401  (re-exported)
from t212tracker.infrastructure import news_store

DB = os.getenv("DB_PATH", "tracker.db")
OUT = os.getenv("DASHBOARD_PATH", "dashboard.html")
SYM = os.getenv("CURRENCY_SYMBOL", "£")
DAY = 86400
HOURLY_DAYS = int(os.getenv("HOURLY_DAYS", "90"))  # days in the hourly view; older ones stay in the database

# US-listed prices and average buy prices are in USD; profit/loss is in GBP.
# Used to turn current value into GBP. Set GBP_PER_USD in .env to update it.
FX_GBP_PER_USD = float(os.getenv("GBP_PER_USD", "0.74"))

PERIODS = [
    ("Today", "today"),
    ("7 days", 7 * DAY),
    ("30 days", 30 * DAY),
    ("1 year", 365 * DAY),
    ("All recorded", None),
]


def esc(s):
    return html.escape(str(s))


def money(v, sym=None):
    return f"{'+' if v >= 0 else '-'}{sym or SYM}{abs(v):,.2f}"


def plain(v, fmt="{:,.2f}"):
    return '<span class="na">n/a</span>' if v is None else fmt.format(v)


def direction(v):
    """Css class and icon for a profit/loss value. Icon keeps meaning without colour."""
    if v is None:
        return "na", ""
    if v > 0:
        return "pos", "▲ "
    if v < 0:
        return "neg", "▼ "
    return "", ""


def pl_cell(v, est=False, sym=None):
    if v is None:
        return '<td class="na">n/a</td>'
    cls, icon = direction(v)
    prefix = "~" if est else ""  # estimate: the position size changed in this period
    return f'<td class="{cls}" title="{"estimated from price move" if est else ""}">{prefix}{icon}{money(v, sym)}</td>'


def period_start(p, now):
    if p == "today":  # local midnight
        t = time.localtime(now)
        return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))
    if p is None:
        return 0
    return now - p


def baseline(c, uid, acct, ticker, start):
    """Last snapshot before the window opens, else the first one inside it."""
    row = c.execute(
        "SELECT ts, qty, ppl, price FROM snaps WHERE user_id=? AND account=? AND ticker=? AND ts<?"
        " ORDER BY ts DESC LIMIT 1",
        (uid, acct, ticker, start),
    ).fetchone()
    if not row:
        row = c.execute(
            "SELECT ts, qty, ppl, price FROM snaps WHERE user_id=? AND account=? AND ticker=? AND ts>=?"
            " ORDER BY ts LIMIT 1",
            (uid, acct, ticker, start),
        ).fetchone()
    return row


def is_gbp(ticker):
    """GBP-listed lines (e.g. VUAGl_EQ) are already in pounds; US lines are in dollars."""
    return "_US_" not in ticker


def load(c, uid, now):
    # Only the newest poll of each account: positions sold since then drop out.
    latest = c.execute(
        "SELECT s.account, s.ticker, s.qty, s.price, s.ppl, s.avg, s.ts FROM snaps s"
        " JOIN (SELECT account, MAX(ts) AS ts FROM snaps WHERE user_id=? GROUP BY account) m"
        " ON s.account = m.account AND s.ts = m.ts AND s.user_id=?",
        (uid, uid),
    ).fetchall()
    holdings = []
    for acct, ticker, qty, price, ppl, avg, ts in latest:
        sym = symbol(ticker)
        periods, estimated = {}, set()
        for label, p in PERIODS:
            base = baseline(c, uid, acct, ticker, period_start(p, now))
            if not base or base[0] == ts:
                periods[label] = None  # no earlier data for this window
            elif abs(base[1] - qty) < 1e-6:
                periods[label] = ppl - base[2]  # exact: same position throughout
            elif base[3]:
                # position was bought or sold: estimate from the price move on today's quantity
                periods[label] = (price - base[3]) * qty
                estimated.add(label)
            else:
                periods[label] = None
        if acct in INR_ACCOUNTS:  # ICICI: prices and profit/loss are both in rupees
            market, ccy = qty * price, INR_SYM
        else:
            gbp_listed = is_gbp(ticker)
            market = qty * price * (1 if gbp_listed else FX_GBP_PER_USD)  # current value, GBP
            ccy = SYM if gbp_listed else "$"
        holdings.append({
            "acct": acct, "ticker": ticker, "sym": sym, "name": NAMES.get(sym, sym), "qty": qty,
            "ccy": ccy, "price": price, "ppl": ppl,
            "avg": avg, "periods": periods, "estimated": estimated,
            "invested": market - ppl,  # cost in the account currency = current value - profit/loss
        })
    return holdings


def history(c, uid, inr=False):
    """Total P&L across all snapshots taken at each poll, thinned to ~400 points.
    Pound accounts by default; inr=True gives the rupee (ICICI) accounts instead."""
    marks = ",".join("?" * len(INR_ACCOUNTS))
    rows = c.execute(
        f"SELECT ts, SUM(ppl) FROM snaps WHERE user_id=? AND account {'' if inr else 'NOT '}IN ({marks})"
        " GROUP BY ts ORDER BY ts", (uid, *INR_ACCOUNTS)
    ).fetchall()
    if len(rows) > 400:
        step = math.ceil(len(rows) / 400)
        thinned = rows[::step]
        if thinned[-1] != rows[-1]:
            thinned.append(rows[-1])
        rows = thinned
    return rows


def load_summary(c, uid):
    """Latest account summary per account, as Trading 212 reports it. Empty if not collected yet."""
    try:
        rows = c.execute(
            "SELECT s.account, s.invested, s.value, s.unrealised FROM account_summary s"
            " JOIN (SELECT account, MAX(ts) AS ts FROM account_summary WHERE user_id=? GROUP BY account) m"
            " ON s.account = m.account AND s.ts = m.ts AND s.user_id=?",
            (uid, uid),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {a: (i, v, u) for a, i, v, u in rows if None not in (i, v, u)}


def account_totals(rows, summary):
    """(invested, current value, unrealised P&L). Uses the Trading 212 summary when present."""
    if summary:
        return summary
    ppl = sum(r["ppl"] for r in rows)
    invested = sum(r["invested"] for r in rows)
    return invested, invested + ppl, ppl


def totals(rows):
    out = {}
    for label, _ in PERIODS:
        vals = [r["periods"][label] for r in rows if r["periods"][label] is not None]
        missing = len(rows) - len(vals)
        out[label] = (sum(vals) if vals else None, missing)
    return out


def nice_ticks(lo, hi, n=4):
    raw = (hi - lo) / n or 1
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    t = math.ceil(lo / step) * step
    ticks = []
    while t <= hi + 1e-9:
        ticks.append(round(t, 10))
        t += step
    return ticks


def compact(v, sym=None):
    sign, sym = "-" if v < 0 else "", sym or SYM
    a = abs(v)
    return f"{sign}{sym}{a / 1000:g}K" if a >= 1000 else f"{sign}{sym}{a:,.0f}"


def line_svg(points, sym=None, chart_id="pl-chart"):
    sym = sym or SYM
    if len(points) < 2 or points[-1][0] == points[0][0]:
        return '<p class="note">Not enough history for a chart yet. It fills in as the tracker runs.</p>'
    W, H, L, R, T, B = 900, 280, 64, 24, 16, 30
    x0, x1 = points[0][0], points[-1][0]
    ys = [v for _, v in points]
    lo, hi = min(min(ys), 0), max(max(ys), 0)
    pad = (hi - lo) * 0.08 or 1
    lo, hi = lo - pad, hi + pad

    def X(t):
        return L + (t - x0) / (x1 - x0) * (W - L - R)

    def Y(v):
        return T + (hi - v) / (hi - lo) * (H - T - B)

    out = []
    for tv in nice_ticks(lo, hi):
        y = Y(tv)
        out.append(f'<line class="grid" x1="{L}" x2="{W - R}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(f'<text class="axis" x="{L - 8}" y="{y + 4:.1f}" text-anchor="end">{compact(tv, sym)}</text>')
    y0 = Y(0)
    out.append(f'<line class="base" x1="{L}" x2="{W - R}" y1="{y0:.1f}" y2="{y0:.1f}"/>')
    pts = " ".join(f"{X(t):.1f},{Y(v):.1f}" for t, v in points)
    out.append(f'<polygon class="area" points="{X(x0):.1f},{y0:.1f} {pts} {X(x1):.1f},{y0:.1f}"/>')
    out.append(f'<polyline class="line" points="{pts}"/>')
    out.append(
        f'<circle class="dot" cx="{X(x1):.1f}" cy="{Y(points[-1][1]):.1f}" r="5">'
        f'<title>{money(points[-1][1], sym)}</title></circle>'
    )
    for t, anchor in ((x0, "start"), (x1, "end")):
        when = time.strftime("%d %b %H:%M", time.localtime(t))
        out.append(f'<text class="axis" x="{X(t):.1f}" y="{H - 8}" text-anchor="{anchor}">{when}</text>')
    # pointer for CHART_JS: hidden until the mouse (or a finger) moves over the chart
    out.append(f'<g class="cursor"><line class="cursor-line" x1="0" x2="0" y1="{T}" y2="{H - B}"/>'
               f'<circle class="cursor-dot" r="5" cx="0" cy="0"/></g>')
    svg = (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Total profit or loss over time">'
           + "".join(out) + "</svg>")
    # each point as [time, P&L, x, y] in chart units, so the script needs no chart maths of its own
    data = json.dumps([[t, round(v, 2), round(X(t), 1), round(Y(v), 1)] for t, v in points],
                      separators=(",", ":"))
    return (f'<div class="chart" id="{chart_id}" data-sym="{esc(sym)}">{svg}'
            f'<div class="tip" aria-hidden="true"></div>'
            f'<script type="application/json" class="chart-data">{data}</script></div>')


def bars_svg(items):
    """Horizontal bars around a zero line. items: (name, symbol, value)."""
    W, row, top, labelW, plotL, plotR = 900, 26, 8, 190, 270, 820
    vals = [v for _, _, v in items]
    vmin, vmax = min(min(vals), 0), max(max(vals), 0)
    span = (vmax - vmin) or 1

    def X(v):
        return plotL + (v - vmin) / span * (plotR - plotL)

    H = top + row * len(items) + 8
    zero = X(0)
    out = [f'<line class="base" x1="{zero:.1f}" x2="{zero:.1f}" y1="{top}" y2="{H - 8}"/>']
    for i, (name, sym, v) in enumerate(items):
        y, bh = top + i * row, row - 8
        x1 = X(v)
        r = min(4, abs(x1 - zero) / 2, bh / 2)  # 4px rounded data-end, square at the zero line
        if v >= 0:
            d = (f"M{zero:.1f},{y} H{x1 - r:.1f} A{r:.1f},{r:.1f} 0 0 1 {x1:.1f},{y + r:.1f}"
                 f" V{y + bh - r:.1f} A{r:.1f},{r:.1f} 0 0 1 {x1 - r:.1f},{y + bh} H{zero:.1f} Z")
            tx, anchor, cls, bar = x1 + 6, "start", "val-pos", "bar-pos"
        else:
            d = (f"M{zero:.1f},{y} H{x1 + r:.1f} A{r:.1f},{r:.1f} 0 0 0 {x1:.1f},{y + r:.1f}"
                 f" V{y + bh - r:.1f} A{r:.1f},{r:.1f} 0 0 0 {x1 + r:.1f},{y + bh} H{zero:.1f} Z")
            tx, anchor, cls, bar = x1 - 6, "end", "val-neg", "bar-neg"
        out.append(
            f'<g><title>{esc(name)} [{esc(sym)}]: {money(v)}</title>'
            f'<path class="{bar}" d="{d}"/>'
            f'<text class="nm" x="0" y="{y + bh - 2}">{esc(name)} '
            f'<tspan class="sym">[{esc(sym)}]</tspan></text>'
            f'<text class="{cls}" x="{tx:.1f}" y="{y + bh - 2}" text-anchor="{anchor}">{money(v)}</text></g>'
        )
    return f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Profit or loss per fund">' + "".join(out) + "</svg>"


def tile(label, v, sub="", signed=True, sym=None):
    cls, icon = direction(v) if signed else ("", "")
    if v is None:
        value = "n/a"
    elif signed:
        value = f"{icon}{money(v, sym)}"
    else:
        value = f"{sym or SYM}{v:,.2f}"
    return (f'<div class="tile"><div class="label">{esc(label)}</div>'
            f'<div class="value {cls}">{value}</div><div class="sub">{sub}</div></div>')


def summary_table(groups, tot, sym=None):
    """groups: name -> holdings rows. tot: name -> (invested, value, unrealised)."""
    SYM_ = sym or SYM
    head = "".join(f"<th>{esc(name)}</th>" for name in groups)
    body = []
    body.append('<tr><td class="name">Invested (cost)</td>'
                + "".join(f"<td>{SYM_}{tot[n][0]:,.2f}</td>" for n in groups) + "</tr>")
    body.append('<tr><td class="name">Current value</td>'
                + "".join(f"<td>{SYM_}{tot[n][1]:,.2f}</td>" for n in groups) + "</tr>")
    body.append('<tr><td class="name">Total P&amp;L (since purchase)</td>'
                + "".join(pl_cell(tot[n][2], sym=sym) for n in groups) + "</tr>")
    for label, _ in PERIODS:
        cells = []
        for rows in groups.values():
            v, missing = totals(rows)[label]
            cell = pl_cell(v, sym=sym)
            if missing and v is not None:
                cell = cell.replace("</td>", f' <small>({missing} n/a)</small></td>')
            cells.append(cell)
        body.append(f'<tr><td class="name">{label}</td>' + "".join(cells) + "</tr>")
    return (f'<table><thead><tr><th class="name"></th>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


def holdings_table(rows, sym=None):
    head = (
        '<tr><th class="name">Fund</th><th>Symbol</th><th>Qty</th><th>Avg price</th>'
        "<th>Price</th><th>Invested</th><th>Total P&amp;L</th>"
        + "".join(f"<th>{label}</th>" for label, _ in PERIODS) + "</tr>"
    )
    body = []
    for r in sorted(rows, key=lambda r: r["ppl"], reverse=True):
        body.append(
            f'<tr><td class="name">{esc(r["name"])}</td><td><code>{esc(r["sym"])}</code></td>'
            f'<td>{plain(r["qty"], "{:,.4f}")}</td>'
            f'<td>{"n/a" if r["avg"] is None else r["ccy"] + format(r["avg"], ",.2f")}</td>'
            f'<td>{r["ccy"]}{r["price"]:,.2f}</td><td>{sym or SYM}{r["invested"]:,.2f}</td>'
            + pl_cell(r["ppl"], sym=sym)
            + "".join(pl_cell(r["periods"][label], label in r["estimated"], sym) for label, _ in PERIODS)
            + "</tr>"
        )
    return f'<table><thead>{head}</thead><tbody>{"".join(body)}</tbody></table>'


def gain_loss_table(groups, holdings):
    """Money gained and lost since purchase, per account and combined."""
    sets = {**groups, "ISA + Invest": holdings}
    head = "".join(f"<th>{esc(name)}</th>" for name in sets)

    def row(label, value):
        cells = "".join(pl_cell(value(rows)) for rows in sets.values())
        return f'<tr><td class="name">{label}</td>{cells}</tr>'

    body = (
        row("Net profit / loss", lambda rows: sum(r["ppl"] for r in rows))
        + row("Money gained (holdings in profit)", lambda rows: sum(r["ppl"] for r in rows if r["ppl"] > 0))
        + row("Money lost (holdings in loss)", lambda rows: sum(r["ppl"] for r in rows if r["ppl"] < 0))
    )
    return (f'<table><thead><tr><th class="name"></th>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table>")


def movers(holdings):
    """Combine each symbol across accounts; top 10 gainers and losers, or all if few."""
    by_sym = {}
    for r in holdings:
        item = by_sym.setdefault(r["sym"], [r["name"], r["sym"], 0.0])
        item[2] += r["ppl"]
    items = sorted((tuple(i) for i in by_sym.values()), key=lambda i: i[2], reverse=True)
    if len(items) > 20:
        items = items[:10] + items[-10:]
    return items


def refresh_hourly(c, uid):
    """Keep this user's snaps_hourly current: the last snapshot of each holding in each local hour.
    Only hours with snapshots since the previous run are rebuilt."""
    since = c.execute("SELECT MAX(ts) FROM snaps_hourly WHERE user_id=?", (uid,)).fetchone()[0] or 0
    # SQLite takes the bare columns (qty, price, ppl) from the row holding MAX(ts)
    c.execute(
        "INSERT OR REPLACE INTO snaps_hourly(user_id, account, ticker, hour, ts, qty, price, ppl)"
        " SELECT user_id, account, ticker, strftime('%Y-%m-%d %H', ts, 'unixepoch', 'localtime') AS h,"
        " MAX(ts), qty, price, ppl FROM snaps WHERE user_id=? AND ts >= ?"
        " GROUP BY account, ticker, h",
        (uid, since),
    )
    c.commit()


@functools.lru_cache(maxsize=None)
def hour_start(hour):
    return int(time.mktime(time.strptime(hour, "%Y-%m-%d %H")))


def hourly_changes(c, uid, first_day):
    """Profit/loss per holding per local hour, from first_day ("YYYY-MM-DD") onwards.

    Returns day -> (account, symbol) -> {"v": {hour: money}, "e": [hours], "g": {hour: since}}.
    Each hour is the change from the last snapshot before it to the last one inside it.
    "e": the position was bought or sold, so the figure is estimated from the price move.
    "g": the tracker was not running in the previous hour; the figure covers the gap too."""
    # start a day early so the first hour of first_day has a baseline
    before = time.strftime("%Y-%m-%d", time.localtime(hour_start(first_day + " 00") - DAY))
    rows = c.execute(
        "SELECT account, ticker, hour, ts, qty, price, ppl FROM snaps_hourly"
        " WHERE user_id=? AND hour >= ? ORDER BY account, ticker, hour",
        (uid, before),
    ).fetchall()
    days, prev = {}, None
    for row in rows:
        acct, ticker, hour, ts, qty, price, ppl = row
        if acct in INR_ACCOUNTS:
            continue  # rupee accounts have their own tab; the hourly view is in pounds
        if not prev or prev[:2] != (acct, ticker):
            prev = row
            continue
        p_ts, p_qty, p_price, p_ppl = prev[3:]
        prev = row
        day, hh = hour.split(" ")
        if day < first_day:
            continue
        est = abs(qty - p_qty) > 1e-6
        if not est:
            v = ppl - p_ppl
        elif p_price:
            v = (price - p_price) * qty * (1 if is_gbp(ticker) else FX_GBP_PER_USD)
        else:
            continue
        sym = symbol(ticker)
        cell = days.setdefault(day, {}).setdefault((acct, sym), {"v": {}, "e": [], "g": {}})
        h = int(hh)
        cell["v"][h] = cell["v"].get(h, 0.0) + v
        if est:
            cell["e"].append(h)
        if p_ts < hour_start(hour) - 3600:
            cell["g"][h] = time.strftime("%d %b %H:%M", time.localtime(p_ts))
    return days


def hourly_data(c, uid, now):
    """JSON-ready data for the hourly section: the last HOURLY_DAYS days."""
    refresh_hourly(c, uid)
    first_day = time.strftime("%Y-%m-%d", time.localtime(now - (HOURLY_DAYS - 1) * DAY))
    days = {
        day: [
            {"a": acct, "s": sym, "n": NAMES.get(sym, sym),
             "v": {h: round(v, 2) for h, v in cell["v"].items()}, "e": cell["e"], "g": cell["g"]}
            for (acct, sym), cell in cells.items()
        ]
        for day, cells in hourly_changes(c, uid, first_day).items()
    }
    return {
        "days": days, "sym": SYM, "keep": HOURLY_DAYS,
        "accounts": sorted({r["a"] for rows in days.values() for r in rows}),
        "today": time.strftime("%Y-%m-%d", time.localtime(now)),
    }


CSS = """
:root {
  color-scheme: light;
  --page: #f9f9f7; --surface: #fcfcfb; --ink: #0b0b0b; --ink2: #52514e; --muted: #898781;
  --grid: #e1e0d9; --base: #c3c2b7; --line: rgba(11,11,11,0.10);
  --series: #2a78d6; --good: #0ca30c; --bad: #d03b3b; --good-text: #006300; --bad-text: #d03b3b;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --page: #0d0d0d; --surface: #1a1a19; --ink: #f0efec; --ink2: #c3c2b7; --muted: #898781;
    --grid: #2c2c2a; --base: #383835; --line: rgba(255,255,255,0.10);
    --series: #3987e5; --good: #0ca30c; --bad: #d03b3b; --good-text: #0ca30c; --bad-text: #e66767;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 32px 20px; background: var(--page); color: var(--ink);
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif; font-size: 14px;
}
.wrap { max-width: 1080px; margin: 0 auto; }
h1 { font-size: 24px; margin: 0; font-weight: 600; }
.meta { color: var(--ink2); font-size: 13px; margin-top: 4px; }
.card, .hero, .tile {
  background: var(--surface); border: 1px solid var(--line); border-radius: 12px;
}
.hero { padding: 24px 28px; margin-top: 20px; }
.label { color: var(--ink2); font-size: 13px; }
.hero .value { font-size: 52px; font-weight: 600; line-height: 1.1; margin: 6px 0; }
.sub { color: var(--muted); font-size: 13px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; margin-top: 12px; }
.tile { padding: 14px 16px; }
.tile .value { font-size: 22px; font-weight: 600; margin: 4px 0; font-variant-numeric: tabular-nums; }
.card { padding: 18px 20px; margin-top: 16px; overflow-x: auto; }
.card h2 { font-size: 15px; font-weight: 600; margin: 0 0 12px; }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th { font-weight: 500; color: var(--muted); font-size: 12px; text-align: right; padding: 8px; border-bottom: 1px solid var(--grid); white-space: nowrap; }
td { text-align: right; padding: 8px; border-bottom: 1px solid var(--grid); white-space: nowrap; }
th.name, td.name { text-align: left; }
td.name { font-weight: 500; }
tbody tr:hover { background: var(--page); }
tbody tr:last-child td { border-bottom: none; }
.pos { color: var(--good-text); }
.neg { color: var(--bad-text); }
.na { color: var(--muted); }
small { color: var(--muted); }
code { font-size: 12px; color: var(--ink2); background: var(--page); padding: 1px 6px; border-radius: 4px; }
.note { color: var(--muted); font-size: 12px; margin: 10px 0 0; }
svg { width: 100%; height: auto; display: block; }
svg text { font-size: 12px; fill: var(--ink2); }
svg .axis { fill: var(--muted); }
svg .nm { fill: var(--ink); font-size: 12px; }
svg .sym { fill: var(--muted); }
svg .grid { stroke: var(--grid); stroke-width: 1; }
svg .base { stroke: var(--base); stroke-width: 1; }
svg .line { fill: none; stroke: var(--series); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
svg .area { fill: var(--series); opacity: 0.1; }
svg .dot { fill: var(--series); stroke: var(--surface); stroke-width: 2; }
svg .bar-pos { fill: var(--good); }
svg .bar-neg { fill: var(--bad); }
svg .val-pos { fill: var(--good-text); font-variant-numeric: tabular-nums; }
svg .val-neg { fill: var(--bad-text); font-variant-numeric: tabular-nums; }
.controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 4px; }
.controls input, .controls select, .controls button {
  font: inherit; color: var(--ink); background: var(--surface); border: 1px solid var(--line);
  border-radius: 8px; padding: 6px 10px;
}
.controls button { cursor: pointer; }
.controls button:disabled { color: var(--muted); cursor: default; }
.controls label { color: var(--ink2); font-size: 13px; margin-left: 8px; }
.day-title { font-size: 16px; font-weight: 600; margin: 14px 0 0; }
.empty { color: var(--muted); padding: 16px 0; }
h3 { font-size: 13px; font-weight: 600; color: var(--ink2); margin: 20px 0 8px; }
#h-table th.name, #h-table td.name { position: sticky; left: 0; background: var(--surface); }
#h-table tr.group td { text-align: left; color: var(--ink2); font-size: 12px; font-weight: 600; padding-top: 16px; }
#h-table tfoot td { border-top: 1px solid var(--base); font-weight: 600; }
#h-table .total { border-left: 1px solid var(--grid); font-weight: 600; }
#h-table td.cell { font-size: 13px; }
.mark { color: var(--muted); }
.tabs { display: flex; gap: 4px; margin-top: 20px; border-bottom: 1px solid var(--grid); overflow-x: auto; }
.tabs button {
  font: inherit; font-size: 14px; color: var(--ink2); background: none; border: none;
  border-bottom: 2px solid transparent; margin-bottom: -1px; padding: 10px 14px; cursor: pointer; white-space: nowrap;
}
.tabs button:hover { color: var(--ink); }
.tabs button[aria-selected="true"] { color: var(--ink); border-bottom-color: var(--series); font-weight: 600; }
.tabs button:focus-visible { outline: 2px solid var(--series); outline-offset: -2px; border-radius: 6px; }
[role="tabpanel"][hidden] { display: none; }
.chart { position: relative; }
.chart svg { touch-action: pan-y; cursor: crosshair; }
svg .cursor { display: none; }
.chart.active svg .cursor { display: inline; }
svg .cursor-line { stroke: var(--ink2); stroke-width: 1; stroke-dasharray: 3 3; }
svg .cursor-dot { fill: var(--series); stroke: var(--surface); stroke-width: 2; }
.tip {
  display: none; position: absolute; top: 4px; left: 0; pointer-events: none; white-space: nowrap;
  background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px;
  font-size: 12px; box-shadow: 0 2px 8px rgba(0,0,0,0.12); font-variant-numeric: tabular-nums;
}
.chart.active .tip { display: block; }
.tip .when { font-weight: 600; color: var(--ink); margin-bottom: 2px; }
.tip .row { color: var(--ink2); }
.tile .value.small { font-size: 18px; }
.demo-banner { margin-top: 14px; padding: 10px 14px; border: 1px solid var(--series); border-radius: 10px;
  background: color-mix(in srgb, var(--series) 8%, var(--surface)); color: var(--ink); font-size: 13px; }
.mood { padding: 4px 0 14px; }
.mood .value { font-size: 22px; font-weight: 600; margin: 2px 0 4px; }
.advice { color: var(--ink2); }
.badge { display: inline-block; font-size: 11px; color: var(--ink2); background: var(--page); border: 1px solid var(--line);
  border-radius: 999px; padding: 1px 8px; margin-left: 6px; white-space: nowrap; }
.badge.warn, .badge.hot { color: var(--bad-text); border-color: var(--bad-text); }
.badge.warm { color: var(--ink); border-color: var(--base); }
.holding-news, .theme { padding: 12px 0; border-bottom: 1px solid var(--grid); }
.holding-news:last-of-type, .theme:last-of-type { border-bottom: none; }
.hn-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 6px; }
.hn-head .move { color: var(--ink2); font-variant-numeric: tabular-nums; margin-left: 4px; }
.playbook { margin: 6px 0 4px; color: var(--ink2); line-height: 1.45; }
.exposed { margin: 4px 0; font-size: 13px; }
.market-strip { grid-template-columns: repeat(auto-fit, minmax(108px, 1fr)); gap: 8px; }
.market-strip .tile { padding: 10px 12px; }
.market-strip .label { font-size: 12px; }
.market-strip .value.small { font-size: 16px; }
.market-strip .sub { font-size: 12px; }
.trend-cols { display: grid; grid-template-columns: 1fr; gap: 16px; align-items: start; margin-top: 16px; }
.trend-cols > .card { margin-top: 0; min-width: 0; }
@media (min-width: 900px) { .trend-cols { grid-template-columns: 1fr 1fr; } }
.trend-cols .playbook { font-size: 13px; }
details.more summary { cursor: pointer; color: var(--series); font-size: 12px; margin: 4px 0 0 16px; list-style: none; }
details.more summary::-webkit-details-marker { display: none; }
details.more summary::before { content: "+ "; }
details.more[open] summary::before { content: "− "; }
ul.news { list-style: none; padding: 0; margin: 6px 0 0; }
ul.news li { padding: 3px 0; line-height: 1.4; white-space: normal; }
ul.news a { color: var(--ink); text-decoration: none; border-bottom: 1px solid var(--base); }
ul.news a:hover { border-bottom-color: var(--series); }
.tone { display: inline-block; width: 16px; color: var(--muted); font-size: 11px; }
.tone.pos { color: var(--good-text); } .tone.neg { color: var(--bad-text); }
.src { color: var(--muted); font-size: 12px; white-space: nowrap; }
.call { padding: 12px 0; border-bottom: 1px solid var(--grid); }
.call:last-of-type { border-bottom: none; }
.action { display: inline-block; min-width: 46px; text-align: center; font-size: 12px; font-weight: 600;
  border: 1px solid var(--base); border-radius: 6px; padding: 1px 8px; margin-right: 4px; color: var(--ink2); }
.action.pos { color: var(--good-text); border-color: var(--good-text); }
.action.neg { color: var(--bad-text); border-color: var(--bad-text); }
.action.warn { color: var(--ink); border-color: var(--ink2); background: var(--page); }
.why { margin: 6px 0 2px; line-height: 1.45; white-space: normal; }
.facts { margin: 0; color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; white-space: normal; }
ul.stance { margin: 8px 0 0; padding-left: 18px; line-height: 1.5; color: var(--ink2); }
"""

TABS_JS = r"""
(() => {
// the chosen tab lives in the URL (#tab=...), next to the hourly date, so the minute reload keeps it
const tabs = [...document.querySelectorAll('.tabs [role="tab"]')];
const ids = tabs.map(t => t.dataset.tab);
const current = () => {
  const t = new URLSearchParams(location.hash.slice(1)).get("tab");
  return ids.includes(t) ? t : ids[0];
};
function show(id, focus) {
  for (const t of tabs) {
    const on = t.dataset.tab === id;
    t.setAttribute("aria-selected", on);
    t.tabIndex = on ? 0 : -1;
    document.getElementById("panel-" + t.dataset.tab).hidden = !on;
    if (on && focus) t.focus();
  }
}
function choose(id, focus) {
  const p = new URLSearchParams(location.hash.slice(1));
  p.set("tab", id);
  history.replaceState(null, "", "#" + p);
  show(id, focus);
}
tabs.forEach((t, i) => {
  t.addEventListener("click", () => choose(t.dataset.tab));
  t.addEventListener("keydown", e => {
    const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (d) { e.preventDefault(); choose(ids[(i + d + ids.length) % ids.length], true); }
  });
});
window.addEventListener("hashchange", () => show(current()));
show(current());
})();
"""

DETAILS_JS = r"""
(() => {
// "N more headlines" stay open across the once-a-minute reload (this browser tab only)
const KEY = "t212-open";
let open = [];
try { open = JSON.parse(sessionStorage.getItem(KEY) || "[]"); } catch (e) {}
document.querySelectorAll("details[data-key]").forEach(d => {
  if (open.includes(d.dataset.key)) d.open = true;
  d.addEventListener("toggle", () => {
    open = open.filter(k => k !== d.dataset.key);
    if (d.open) open.push(d.dataset.key);
    try { sessionStorage.setItem(KEY, JSON.stringify(open)); } catch (e) {}
  });
});
})();
"""

CHART_JS = r"""
(() => {
// Pointer on "Total profit / loss over time": shows date, P&L and the change on that day while the mouse moves.
for (const box of document.querySelectorAll(".chart[data-sym]")) chart(box);
function chart(box) {
const pts = JSON.parse(box.querySelector(".chart-data").textContent);  // [time, P&L, x, y]
const svg = box.querySelector("svg"), tip = box.querySelector(".tip");
const line = svg.querySelector(".cursor-line"), dot = svg.querySelector(".cursor-dot");
const W = svg.viewBox.baseVal.width;
const fmt = new Intl.NumberFormat("en-GB", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const money = v => (v >= 0 ? "+" : "-") + box.dataset.sym + fmt.format(Math.abs(v));
const cls = v => v > 0 ? "pos" : v < 0 ? "neg" : "";
const icon = v => v > 0 ? "▲ " : v < 0 ? "▼ " : "";
const day = t => new Date(t * 1000).toDateString();
const when = t => new Date(t * 1000).toLocaleString("en-GB",
  {weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"});

function nearest(x) {  // points are in time order, so x only grows
  let lo = 0, hi = pts.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (pts[mid][2] < x) lo = mid; else hi = mid; }
  return x - pts[lo][2] <= pts[hi][2] - x ? lo : hi;
}
function previousDayEnd(i) {  // last point before the hovered point's day
  const d = day(pts[i][0]);
  for (let j = i - 1; j >= 0; j--) if (day(pts[j][0]) !== d) return pts[j][1];
  return null;
}
function row(label, v) {
  const r = document.createElement("div"), s = document.createElement("span");
  r.className = "row";
  s.className = cls(v);
  s.textContent = icon(v) + money(v);
  r.append(label + " ", s);
  return r;
}
function move(e) {
  const r = svg.getBoundingClientRect();
  const i = nearest((e.clientX - r.left) / r.width * W);
  const [t, v, x, y] = pts[i];
  line.setAttribute("x1", x); line.setAttribute("x2", x);
  dot.setAttribute("cx", x); dot.setAttribute("cy", y);
  const head = document.createElement("div");
  head.className = "when";
  head.textContent = when(t);
  const parts = [head, row("Total P&L", v)];
  const before = previousDayEnd(i);
  if (before !== null) parts.push(row("Change that day", v - before));
  tip.replaceChildren(...parts);
  box.classList.add("active");
  const px = x / W * r.width, w = tip.offsetWidth;
  tip.style.left = Math.max(0, Math.min(r.width - w, px + (px > r.width / 2 ? -w - 12 : 12))) + "px";
}
svg.addEventListener("pointermove", move);
svg.addEventListener("pointerdown", move);
svg.addEventListener("pointerleave", () => box.classList.remove("active"));
}
})();
"""

HOURLY_JS = r"""
(() => {
const $ = id => document.getElementById(id);
const days = Object.keys(HOURLY.days).sort();
const fmt = new Intl.NumberFormat("en-GB", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const money = v => (v >= 0 ? "+" : "-") + HOURLY.sym + fmt.format(Math.abs(v));
const cls = v => v > 0 ? "pos" : v < 0 ? "neg" : "";
const icon = v => v > 0 ? "▲ " : v < 0 ? "▼ " : "";
const hh = h => String(h).padStart(2, "0") + ":00";
const span = h => `${hh(h)}–${hh((h + 1) % 24)}`;
const sum = a => a.reduce((s, x) => s + x, 0);

function el(tag, className, text) {  // names go in as text, never as HTML
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;
  return e;
}

// chosen day and account live in the URL, so the once-a-minute reload keeps them
function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  return {date: p.get("date") || days[days.length - 1] || HOURLY.today, acct: p.get("acct") || "all"};
}
let state = readHash();

function setState(patch) {
  state = {...state, ...patch};
  const p = new URLSearchParams(location.hash.slice(1));  // keep #tab=... and anything else
  for (const [k, v] of Object.entries(state)) p.set(k, v);
  history.replaceState(null, "", "#" + p);
  render();
}

function tile(label, value, sub) {
  const t = el("div", "tile");
  t.append(el("div", "label", label),
           el("div", "value " + (value === null ? "" : cls(value)), value === null ? "n/a" : icon(value) + money(value)),
           el("div", "sub", sub));
  return t;
}

function niceTicks(lo, hi, n = 4) {
  const raw = (hi - lo) / n || 1, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  const out = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi + 1e-9; t += step) out.push(+t.toFixed(10));
  return out;
}

function compact(v) {
  const a = Math.abs(v), s = v < 0 ? "-" : "";
  return a >= 1000 ? `${s}${HOURLY.sym}${+(a / 1000).toFixed(2)}K` : `${s}${HOURLY.sym}${Math.round(a)}`;
}

function chart(hours, perHour, running) {
  const NS = "http://www.w3.org/2000/svg";
  const W = 900, H = 220, L = 64, R = 16, T = 16, B = 30;
  const svg = document.createElementNS(NS, "svg");
  const add = (parent, tag, attrs, text) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    parent.append(e);
    return e;
  };
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Net profit or loss per hour");
  const vals = hours.map(h => perHour[h]);
  let lo = Math.min(...vals, 0), hi = Math.max(...vals, 0);
  const pad = (hi - lo) * 0.08 || 1;
  lo -= pad; hi += pad;
  const Y = v => T + (hi - v) / (hi - lo) * (H - T - B);
  const band = (W - L - R) / hours.length, bw = Math.min(band - 2, 40), y0 = Y(0);
  for (const tv of niceTicks(lo, hi)) {
    add(svg, "line", {class: "grid", x1: L, x2: W - R, y1: Y(tv), y2: Y(tv)});
    add(svg, "text", {class: "axis", x: L - 8, y: Y(tv) + 4, "text-anchor": "end"}, compact(tv));
  }
  hours.forEach((h, i) => {
    const v = perHour[h], cx = L + band * (i + 0.5), x = cx - bw / 2, y1 = Y(v);
    const r = Math.min(4, Math.abs(y1 - y0) / 2, bw / 2);  // 4px rounded data-end, square at zero
    const d = v >= 0
      ? `M${x},${y0} V${y1 + r} A${r},${r} 0 0 1 ${x + r},${y1} H${x + bw - r} A${r},${r} 0 0 1 ${x + bw},${y1 + r} V${y0} Z`
      : `M${x},${y0} V${y1 - r} A${r},${r} 0 0 0 ${x + r},${y1} H${x + bw - r} A${r},${r} 0 0 0 ${x + bw},${y1 - r} V${y0} Z`;
    const g = add(svg, "g", {});
    add(g, "title", {}, `${span(h)}: ${money(v)} (day so far ${money(running[h])})`);
    add(g, "rect", {x: L + band * i, y: T, width: band, height: H - T - B, fill: "transparent"});  // hover target
    add(g, "path", {class: v >= 0 ? "bar-pos" : "bar-neg", d});
    if (band >= 30 || i % 2 === 0) add(svg, "text", {class: "axis", x: cx, y: H - 10, "text-anchor": "middle"}, hh(h));
  });
  add(svg, "line", {class: "base", x1: L, x2: W - R, y1: y0, y2: y0});
  return svg;
}

function cellTitle(r, h, v) {
  let t = `${r.n} [${r.s}] ${r.a}, ${span(h)}: ${money(v)}`;
  if (r.e.includes(h)) t += "\nEstimated: the position was bought or sold in this hour.";
  if (r.g[h]) t += `\nIncludes the change since ${r.g[h]} (tracker was not running in between).`;
  return t;
}

function table(rows, hours, perHour, running, net) {
  const maxAbs = Math.max(...rows.flatMap(r => Object.values(r.v).map(Math.abs)), 0.01);
  const thead = el("thead"), hr = el("tr");
  hr.append(el("th", "name", "Stock"), el("th", "", "Account"));
  hours.forEach(h => hr.append(el("th", "", hh(h))));
  hr.append(el("th", "total", "Day total"));
  thead.append(hr);

  const tbody = el("tbody");
  const group = (label, list) => {
    if (!list.length) return;
    const tr = el("tr", "group");
    const td = el("td", "", `${label} (${list.length}) · ${money(sum(list.map(r => r.total)))}`);
    td.colSpan = hours.length + 3;
    tr.append(td);
    tbody.append(tr);
    for (const r of list) {
      const tr = el("tr"), name = el("td", "name", r.n + " ");
      name.append(el("code", "", r.s));
      tr.append(name, el("td", "", r.a));
      for (const h of hours) {
        const v = r.v[h];
        if (v === undefined) { tr.append(el("td", "na", "–")); continue; }
        const td = el("td", "cell " + cls(v), (r.e.includes(h) ? "~" : "") + money(v));
        if (r.g[h]) td.append(el("span", "mark", "*"));
        td.title = cellTitle(r, h, v);
        if (v) {  // tint grows with the size of the move, relative to the biggest cell that day
          const pct = Math.round(4 + 16 * Math.abs(v) / maxAbs);
          td.style.background = `color-mix(in srgb, var(${v > 0 ? "--good" : "--bad"}) ${pct}%, transparent)`;
        }
        tr.append(td);
      }
      tr.append(el("td", "total " + cls(r.total), icon(r.total) + money(r.total)));
      tbody.append(tr);
    }
  };
  group("Gaining", rows.filter(r => r.total > 0));
  group("Losing", rows.filter(r => r.total < 0));
  group("No change", rows.filter(r => r.total === 0));

  const tfoot = el("tfoot");
  const foot = (label, vals) => {
    const tr = el("tr"), td = el("td", "name", label);
    td.colSpan = 2;
    tr.append(td);
    hours.forEach(h => tr.append(el("td", "cell " + cls(vals[h]), money(vals[h]))));
    tr.append(el("td", "total " + cls(net), icon(net) + money(net)));
    tfoot.append(tr);
  };
  foot("All stocks, per hour", perHour);
  foot("Running total for the day", running);
  const t = el("table");
  t.append(thead, tbody, tfoot);
  return t;
}

function render() {
  const any = days.length > 0;
  $("h-date").value = state.date;
  if (any) { $("h-date").min = days[0]; $("h-date").max = days[days.length - 1]; }
  $("h-prev").disabled = !any || state.date <= days[0];
  $("h-next").disabled = !any || state.date >= days[days.length - 1];
  $("h-acct").value = state.acct;
  $("h-day").textContent = new Date(state.date + "T12:00").toLocaleDateString("en-GB",
    {weekday: "long", day: "numeric", month: "long", year: "numeric"});

  const rows = (HOURLY.days[state.date] || [])
    .filter(r => state.acct === "all" || r.a === state.acct)
    .map(r => ({...r, total: Math.round(sum(Object.values(r.v)) * 100) / 100}))  // drop float noise
    .sort((a, b) => b.total - a.total);
  $("h-body").hidden = !rows.length;
  $("h-empty").hidden = !!rows.length;
  if (!rows.length) {
    $("h-empty").textContent = any
      ? `No snapshots on this day: the tracker was not running, or the day is more than ${HOURLY.keep} days ago. Pick another date.`
      : "No hourly data yet. It fills in as the tracker runs.";
    return;
  }

  const recorded = [...new Set(rows.flatMap(r => Object.keys(r.v).map(Number)))].sort((a, b) => a - b);
  const hours = recorded.filter(h => rows.some(r => r.v[h]));  // hide hours where nothing moved
  const perHour = {}, running = {};
  let acc = 0;
  for (const h of hours) {
    perHour[h] = sum(rows.map(r => r.v[h] || 0));
    running[h] = acc += perHour[h];
  }
  const up = rows.filter(r => r.total > 0), down = rows.filter(r => r.total < 0).reverse();
  const net = sum(rows.map(r => r.total));
  const plural = n => `${n} stock${n === 1 ? "" : "s"}`;
  $("h-tiles").replaceChildren(
    tile("Net for the day", net,
         state.date === HOURLY.today ? `so far, up to ${hh((recorded[recorded.length - 1] + 1) % 24)}` : "whole day"),
    tile("Gained", sum(up.map(r => r.total)), `${plural(up.length)} up`),
    tile("Lost", sum(down.map(r => r.total)), `${plural(down.length)} down`),
    tile("Best stock", up.length ? up[0].total : null, up.length ? `${up[0].n} (${up[0].a})` : "none up"),
    tile("Worst stock", down.length ? down[0].total : null, down.length ? `${down[0].n} (${down[0].a})` : "none down"),
  );
  if (!hours.length) {
    $("h-chart").replaceChildren(el("p", "empty", "No price moves on this day."));
    $("h-table").replaceChildren();
    return;
  }
  $("h-chart").replaceChildren(chart(hours, perHour, running));
  $("h-table").replaceChildren(table(rows, hours, perHour, running, net));
}

$("h-date").addEventListener("change", e => e.target.value && setState({date: e.target.value}));
$("h-acct").addEventListener("change", e => setState({acct: e.target.value}));
const step = dir => {  // jump to the previous/next day that has data
  const next = dir > 0 ? days.find(d => d > state.date) : days.filter(d => d < state.date).pop();
  if (next) setState({date: next});
};
$("h-prev").addEventListener("click", () => step(-1));
$("h-next").addEventListener("click", () => step(1));
$("h-latest").addEventListener("click", () => setState({date: days[days.length - 1] || HOURLY.today}));
window.addEventListener("hashchange", () => { state = readHash(); render(); });
for (const a of HOURLY.accounts) $("h-acct").append(new Option(a, a));
render();
})();
"""


def hourly_section(data):
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return f"""<div class="card" id="hourly"><h2>Hourly profit / loss by stock</h2>
<div class="controls">
  <button id="h-prev" type="button" aria-label="Previous day">← Prev</button>
  <input id="h-date" type="date" aria-label="Day">
  <button id="h-next" type="button" aria-label="Next day">Next →</button>
  <button id="h-latest" type="button">Latest</button>
  <label for="h-acct">Account</label>
  <select id="h-acct"><option value="all">ISA + Invest</option></select>
</div>
<div class="day-title" id="h-day"></div>
<p class="empty" id="h-empty" hidden></p>
<div id="h-body">
<div class="tiles" id="h-tiles"></div>
<h3>Net profit / loss per hour</h3><div id="h-chart"></div>
<h3>Each stock, hour by hour</h3><div id="h-table"></div>
</div>
<p class="note">Hours are local time; hours where no stock moved are hidden. Each hour is the change in profit/loss from the end of the previous
hour to the end of this one. Gainers first, then losers, sorted by day total. "~" means the position
was bought or sold in that hour, so the figure is estimated from the price move. "*" means the tracker
was not running in the hour before, so the figure includes the change over that gap. Profit from
selling a holding (realised) is not included. Hover a bar or cell for details.</p>
<script>const HOURLY = {payload};{HOURLY_JS}</script></div>"""


TREND_HOLDING_DAYS = 3   # headlines about a holding shown from this many days back
TREND_THEME_HOURS = 48   # themes are ranked by headlines from this many hours back
BIG_MOVE = 5.0           # a 24h price move this large (in %) is flagged


def news_version(c):
    return news_store.version(c)


def ago(seconds):
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m ago"
    if seconds < 2 * DAY:
        return f"{seconds // 3600}h ago"
    return f"{seconds // DAY}d ago"


def pct(v):
    return '<span class="na">n/a</span>' if v is None else f'<span class="{direction(v)[0]}">{v:+.1f}%</span>'


def price_move(c, uid, acct, ticker, price, now, seconds):
    """Price change in % against the last snapshot at least `seconds` old, or None."""
    row = c.execute("SELECT price FROM snaps WHERE user_id=? AND account=? AND ticker=? AND ts<=? AND price>0"
                    " ORDER BY ts DESC LIMIT 1", (uid, acct, ticker, now - seconds)).fetchone()
    return (price / row[0] - 1) * 100 if row and price else None


def headline(url, title, source, ts, tone_, now):
    if not url.startswith(("https://", "http://")):
        return ""
    mark = {1: '<span class="tone pos" title="Headline reads positive">▲</span>',
            -1: '<span class="tone neg" title="Headline reads negative">▼</span>'}.get(tone_, '<span class="tone">•</span>')
    return (f'<li>{mark}<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(title)}</a>'
            f' <span class="src">{esc(source)} · {ago(max(0, now - ts))}</span></li>')


def headline_list(items, now, key, show=1):
    """The best `show` headlines, the rest folded under "N more headlines" (kept open across reloads by key).
    items: (url, title, source, ts, tone)."""
    lis = [h for h in (headline(*i, now) for i in items) if h]
    if not lis:
        return ""
    out = '<ul class="news">' + "".join(lis[:show]) + "</ul>"
    more = len(lis) - show
    if more > 0:
        out += (f'<details class="more" data-key="{esc(key)}"><summary>{more} more headline{"s" if more != 1 else ""}'
                f'</summary><ul class="news">{"".join(lis[show:])}</ul></details>')
    return out


def market_tile(sym, label, kind, q):
    if not q:
        return f'<div class="tile"><div class="label">{esc(label)}</div><div class="value na">n/a</div></div>'
    price, change, _ = q
    shown = {"yield": f"{price:.2f}%", "fx": f"{price:.4f}", "usd": f"${price:,.2f}"}.get(kind, f"{price:,.2f}")
    if sym == "^VIX":  # for the fear gauge, up is bad news
        cls = "neg" if change > 0 else "pos" if change < 0 else ""
        sub = f'<span class="{cls}">{change:+.1f}%</span>'
    else:
        sub = pct(change)
    return (f'<div class="tile"><div class="label">{esc(label)}</div>'
            f'<div class="value small">{shown}</div><div class="sub">{sub} today</div></div>')


def trends_section(c, uid, holdings, now):
    """Trends tab: market mood, the user's holdings in the news, and the themes moving markets."""
    quotes = news_store.quotes(c)
    updated = news_store.last_update(c)
    if not updated:
        return ('<div class="card"><h2>Trends</h2><p class="note">No market news collected yet. The tracker fetches '
                'headlines every 10 minutes; the owner can run <code>sudo t212-manage refresh-news</code> to fetch '
                'them now.</p></div>')

    # 1. market mood
    m = trends.mood({s: (q[0], q[1]) for s, q in quotes.items()})
    tiles = "".join(market_tile(s, label, kind, quotes.get(s)) for s, label, kind in trends.MARKETS)
    mood_html = ""
    if m:
        label, cls, what, means = m
        mood_html = (f'<div class="mood"><div class="value {cls}">{esc(label)}</div>'
                     f'<div>{esc(what)}</div><p class="note advice">{esc(means)}</p></div>')
    spx = quotes.get("^GSPC", (None, None, None))[1]

    # 2. the user's holdings: biggest movers first, with the headlines about them
    by_sym = {}
    for r in holdings:
        if r["sym"] not in by_sym and trends.search_name(r["sym"]) is not None:
            by_sym[r["sym"]] = r
    news_by = news_store.for_symbols(c, list(by_sym), now - TREND_HOLDING_DAYS * DAY)
    rows = []
    for sym, r in by_sym.items():
        d1 = price_move(c, uid, r["acct"], r["ticker"], r["price"], now, DAY)
        d5 = price_move(c, uid, r["acct"], r["ticker"], r["price"], now, 5 * DAY)
        items = sorted((i for i in news_by.get(sym, []) if not trends.is_junk(i[1])),
                       key=lambda i: (trends.quality(i[2], i[1]), -i[3]))
        if items or (d1 is not None and abs(d1) >= 3):
            rows.append((abs(d1 or 0), sym, r, d1, d5, items))
    rows.sort(key=lambda x: (-x[0], -len(x[5])))
    cards = []
    for _, sym, r, d1, d5, items in rows[:12]:
        badges = []
        if d1 is not None and abs(d1) >= BIG_MOVE:
            badges.append('<span class="badge warn">Big move</span>')
        if d1 is not None and spx is not None and abs(d1) >= 2:
            badges.append('<span class="badge">Moved with the market</span>' if abs(d1 - spx) < 1.5 and d1 * spx > 0
                          else '<span class="badge">Company-specific move</span>')
        news_html = (headline_list(items[:3], now, "h:" + sym) if items else
                     '<p class="note">No headlines about it in the last 3 days. A move without news is often '
                     'the market or its sector moving, not the company.</p>')
        cards.append(f'<div class="holding-news"><div class="hn-head"><strong>{esc(r["name"])}</strong> '
                     f'<code>{esc(sym)}</code> <span class="move">24h {pct(d1)} · 5d {pct(d5)}</span> '
                     f'{"".join(badges)}</div>{news_html}</div>')
    holdings_html = "".join(cards) or '<p class="note">No headlines about your holdings in the last 3 days.</p>'

    # 3. themes, hottest first, with the user's exposed holdings
    recent = news_store.recent(c, now - TREND_THEME_HOURS * 3600)
    mine = list(by_sym)
    names = {s: r["name"] for s, r in by_sym.items()}
    linked = news_store.for_symbols(c, mine, now - TREND_THEME_HOURS * 3600)
    url_syms = {}
    for s, items in linked.items():
        for i in items:
            url_syms.setdefault(i[0], set()).add(s)
    theme_cards = []
    counts = {t["key"]: [n for n in recent if t["key"] in n[4].split(",")] for t in trends.THEMES}
    for t in sorted(trends.THEMES, key=lambda t: -len(counts[t["key"]])):
        items = [n for n in counts[t["key"]] if not trends.is_junk(n[1])]
        if not items:
            continue
        heat = len(items)
        # established sources first, preferring stories about the user's holdings, then the newest
        items = sorted(items, key=lambda n: (trends.quality(n[2], n[1]), n[0] not in url_syms, -n[3]))[:4]
        named = {s for n in items for s in url_syms.get(n[0], ())}  # named in the headlines shown
        exposed = sorted(set(trends.exposed_holdings(t["key"], mine)) | named, key=lambda s: (s not in named, names[s]))
        level = "hot" if heat >= 25 else "warm" if heat >= 8 else ""
        shown = ", ".join(names[s] for s in exposed[:8]) + (f" and {len(exposed) - 8} more" if len(exposed) > 8 else "")
        exp = (f'<p class="exposed"><strong>Your holdings exposed:</strong> {esc(shown)}</p>' if exposed else "")
        theme_cards.append(
            f'<div class="theme"><div class="hn-head"><strong>{esc(t["title"])}</strong>'
            f' <span class="badge {level}">{heat} headline{"s" if heat != 1 else ""} in {TREND_THEME_HOURS}h</span></div>'
            f'<p class="playbook">{esc(t["playbook"])}</p>{exp}'
            + headline_list([(u, ti, so, ts, to) for u, ti, so, ts, _th, to in items], now, "t:" + t["key"])
            + "</div>")
    themes_html = "".join(theme_cards) or '<p class="note">No market themes in the news in the last 48 hours.</p>'

    return f"""<div class="card"><h2>Market mood</h2>{mood_html}<div class="tiles market-strip">{tiles}</div>
<p class="note">Levels from Yahoo Finance, change since the previous close. A rising VIX means investors expect bigger
swings and is shown in red.</p></div>
<div class="trend-cols">
<div class="card"><h2>Your holdings in the news</h2>{holdings_html}
<p class="note">Biggest 24-hour price moves first. "Company-specific" means it moved differently from the S&amp;P 500,
so look for news about the company itself.</p></div>
<div class="card"><h2>Themes moving markets</h2>{themes_html}</div>
</div>
<p class="note">Headlines from free public sources: Google News, CNBC, BBC, MarketWatch and the Federal Reserve.
They are grouped by keywords, not read by a person, and ▲/▼ only reflects the words in the headline. The notes on how
markets usually react are general patterns, not advice to buy or sell. News updated
{time.strftime('%d %b %H:%M', time.localtime(updated))}.</p>"""


PREDICT_DAYS = 130  # calendar days of daily closes for trends (about 90 trading days)
ACTION_CLS = {predict.ADD: "pos", predict.SELL: "neg", predict.TRIM: "warn", predict.HOLD: ""}


def daily_closes(c, uid, since_day):
    """ticker -> [last price of each weekday], oldest first, from the hourly table."""
    rows = c.execute(
        "SELECT ticker, substr(hour, 1, 10) AS d, price, MAX(hour) FROM snaps_hourly"
        " WHERE user_id=? AND hour >= ? AND price > 0 AND strftime('%w', substr(hour, 1, 10)) NOT IN ('0', '6')"
        " GROUP BY ticker, d ORDER BY ticker, d", (uid, since_day)).fetchall()
    out = {}
    for ticker, _d, price, _h in rows:
        out.setdefault(ticker, []).append(price)
    return out


def predict_calls(c, uid, holdings, now):
    """[(holding summary, call)] for each holding (accounts combined), plus the portfolio stance."""
    refresh_hourly(c, uid)
    closes = daily_closes(c, uid, time.strftime("%Y-%m-%d", time.localtime(now - PREDICT_DAYS * DAY)))
    by_sym = {}
    for r in holdings:
        h = by_sym.setdefault(r["sym"], {"sym": r["sym"], "name": r["name"], "ticker": r["ticker"],
                                         "value": 0.0, "invested": 0.0, "ppl": 0.0, "accts": []})
        h["value"] += r["invested"] + r["ppl"]
        h["invested"] += r["invested"]
        h["ppl"] += r["ppl"]
        h["accts"].append(r["acct"])
    total = sum(max(h["value"], 0) for h in by_sym.values()) or 1

    quotes = news_store.quotes(c)
    m = trends.mood({s: (q[0], q[1]) for s, q in quotes.items()})
    mood = m[1] if m else ""
    theme_stats = {}
    for _u, title, _s, _ts, themes, tone_ in news_store.recent(c, now - TREND_THEME_HOURS * 3600):
        if trends.is_junk(title):
            continue
        for k in filter(None, themes.split(",")):
            n, net = theme_stats.get(k, (0, 0))
            theme_stats[k] = (n + 1, net + tone_)
    news_by = news_store.for_symbols(c, list(by_sym), now - TREND_HOLDING_DAYS * DAY)

    out, sectors = [], {}
    for sym, h in by_sym.items():
        fund = "index" in trends.SECTORS.get(sym, set())
        h["weight"] = max(h["value"], 0) / total
        h["gain"] = h["ppl"] / h["invested"] if h["invested"] > 0 else None
        tones = [i[4] for i in news_by.get(sym, []) if not trends.is_junk(i[1])]
        call = predict.assess({"sym": sym, "fund": fund, "weight": h["weight"], "gain": h["gain"],
                               "closes": closes.get(h["ticker"], []), "tones": tones,
                               "themes": predict.theme_pressure(sym, theme_stats)}, mood)
        out.append((h, call))
        for tag in trends.SECTORS.get(sym, set()):
            sectors[tag] = sectors.get(tag, 0) + h["weight"]
    out.sort(key=lambda x: (predict.ORDER[x[1]["action"]], -abs(x[1]["score"]), -x[0]["weight"]))
    weights = sorted((h["weight"] for h, _ in out), reverse=True)
    return out, predict.stance(mood, [c_["action"] for _, c_ in out], weights, sectors), m


def predict_card(h, call):
    s = call["stats"]
    facts = [f'{h["weight"] * 100:.1f}% of portfolio']
    if h["gain"] is not None:
        facts.append(f'{h["gain"] * 100:+.0f}% on cost')
    if s.get("r21") is not None:
        facts.append(f'1 month {s["r21"] * 100:+.1f}%')
    if s.get("dd") is not None:
        facts.append(f'{s["dd"] * 100:+.0f}% from 3-month high')
    if s.get("vol") is not None:
        facts.append(f'volatility {s["vol"] * 100:.0f}%/yr')
    sig = "".join(
        f'<li><span class="tone {"pos" if p > 0 else "neg" if p < 0 else ""}">{"▲" if p > 0 else "▼" if p < 0 else "•"}'
        f'</span>{esc(t[0].upper() + t[1:])}</li>' for p, t in call["signals"])
    action = call["action"]
    return (f'<div class="call"><div class="hn-head"><span class="action {ACTION_CLS[action]}">{esc(action)}</span>'
            f'<strong>{esc(h["name"])}</strong> <code>{esc(h["sym"])}</code>'
            f'<span class="badge" title="How strongly and consistently the signals agree">{esc(call["confidence"])}'
            f' confidence</span></div>'
            f'<p class="why"><strong>Why:</strong> {esc(call["reason"])}</p>'
            f'<p class="facts">{esc(" · ".join(facts))}</p>'
            f'<details class="more" data-key="p:{esc(h["sym"])}"><summary>All signals</summary>'
            f'<ul class="news">{sig}</ul></details></div>')


def predict_section(c, uid, holdings, now):
    """Predict tab: the portfolio stance, then a call with its reason for every holding."""
    calls, (title, advice, notes), m = predict_calls(c, uid, holdings, now)
    groups = [("Consider adding", [predict.ADD]), ("Consider trimming or selling", [predict.TRIM, predict.SELL]),
              ("Hold", [predict.HOLD])]
    cols = []
    for heading, actions in groups:
        cards = [predict_card(h, call) for h, call in calls if call["action"] in actions]
        cols.append(f'<div class="card"><h2>{esc(heading)} <span class="badge">{len(cards)}</span></h2>'
                    + ("".join(cards) or '<p class="note">None today.</p>') + "</div>")
    mood_line = f'<p class="note">Market today: {esc(m[0])}. {esc(m[2])}</p>' if m else ""
    return f"""<div class="card"><h2>Analyst view</h2>
<div class="mood"><div class="value">{esc(title)}</div><div>{esc(advice)}</div></div>
<ul class="stance">{"".join(f"<li>{esc(n)}</li>" for n in notes)}</ul>{mood_line}</div>
<div class="trend-cols">{cols[0]}{cols[1]}</div>
{cols[2]}
<div class="card"><h2>How these calls are made</h2><ul class="stance">
<li><strong>Risk first.</strong> No single stock above {predict.MAX_WEIGHT * 100:.0f}% of the money; a larger one is
trimmed, however good it looks. Index funds may be larger.</li>
<li><strong>Trend.</strong> Add to holdings above their 20- and 50-day average prices; be slow with those below.
Don't chase a stock that jumped in a few days; a pullback within an uptrend is the better entry.</li>
<li><strong>News.</strong> Several upbeat or downbeat headlines about the company, and hot market themes it is
exposed to (Trends tab), tilt the call.</li>
<li><strong>Discipline.</strong> Bank part of a gain above {predict.BIG_GAIN * 100:.0f}% once momentum fades; review a
loss beyond {-predict.DEEP_LOSS * 100:.0f}% that is still falling instead of waiting for it to come back.</li>
<li><strong>Sell needs company evidence.</strong> A falling price or gloomy market themes alone give a Hold
(don't add until it turns); a Sell also needs downbeat news about the company itself, or a deep loss that is still
falling. Index funds are never sold.</li>
<li><strong>Confidence</strong> is how strongly and how consistently the signals point the same way, and needs at
least {predict.MIN_DAYS} trading days of prices.</li></ul>
<p class="note">These are automatic rules applied to prices recorded by this tracker and to headline wording. They do
not know company fundamentals, valuations or your plans and tax position, and markets often do the opposite. This
is not financial advice; decide for yourself or with a regulated adviser.</p></div>"""


def is_demo(c, uid):
    try:
        return c.execute("SELECT 1 FROM demo_positions WHERE user_id=? LIMIT 1", (uid,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


DEMO_BANNER = ('<div class="demo-banner" role="note"><strong>Demo account.</strong> The holdings, amounts and '
               'profit/loss shown here are made up for demonstration and are not real. Headlines on the Trends tab '
               'are real news.</div>')


def india_section(c, uid, rows, summ):
    """The "India ₹" tab: ICICI holdings in rupees, with their own totals. Never mixed with pounds."""
    sym = INR_SYM
    groups = {}
    for r in rows:
        groups.setdefault(r["acct"], []).append(r)
    tot = {name: account_totals(g, summ.get(name)) for name, g in groups.items()}
    invested, value, total_ppl = (sum(t[i] for t in tot.values()) for i in range(3))
    combined = totals(rows)
    hero_cls, hero_icon = direction(total_ppl)
    hero_sub = (f"{total_ppl / invested * 100:+.1f}% on {sym}{invested:,.2f} invested"
                if invested else "Invested amount not available yet")
    tiles = "".join([
        tile("Current value", value, "ICICI Direct", signed=False, sym=sym),
        tile("Invested", invested, "cost of holdings", signed=False, sym=sym),
        tile("Today", combined["Today"][0], "since local midnight", sym=sym),
        tile("Last 7 days", combined["7 days"][0], sym=sym),
        tile("Last 30 days", combined["30 days"][0], sym=sym),
        tile("Last year", combined["1 year"][0], sym=sym),
    ])
    accounts = "".join(
        f'<div class="card"><h2>{esc(name)} holdings</h2>{holdings_table(g, sym)}'
        f'<p class="note">Prices from ICICI Direct, in rupees. Sorted by total profit or loss. "~" means the '
        f'position was bought or sold in that period, so the figure is estimated from the price move.</p></div>'
        for name, g in sorted(groups.items()))
    return f"""<section class="hero">
  <div class="label">Total profit / loss since purchase, ICICI Direct</div>
  <div class="value {hero_cls}">{hero_icon}{money(total_ppl, sym)}</div>
  <div class="sub">{hero_sub}</div>
</section>
<div class="tiles">{tiles}</div>
<div class="card"><h2>Profit / loss by period</h2>{summary_table(groups, tot, sym)}
<p class="note">Shown in rupees and never added to the pound totals on the other tabs. ICICI is checked
during Indian market hours (09:15 to 16:00 IST, Monday to Friday).</p></div>
<div class="card"><h2>Total profit / loss over time, ICICI Direct</h2>
{line_svg(history(c, uid, inr=True), sym, "pl-chart-inr")}</div>
{accounts}"""


def render_page(c, uid, now=None):
    """The whole dashboard for one user as an HTML string, or None if they have no snapshots yet."""
    now = now or int(time.time())
    everything = load(c, uid, now)
    if not everything:
        return None
    holdings = [r for r in everything if r["acct"] not in INR_ACCOUNTS]  # pounds: every tab but India
    india = [r for r in everything if r["acct"] in INR_ACCOUNTS]
    india_html = india_section(c, uid, india, load_summary(c, uid)) if india else ""
    if not holdings:
        return render_india_only(c, uid, now, india_html)
    first = c.execute("SELECT MIN(ts) FROM snaps WHERE user_id=?", (uid,)).fetchone()[0]
    points = history(c, uid)

    groups = {}
    for r in holdings:
        groups.setdefault(r["acct"], []).append(r)
    summ = load_summary(c, uid)
    tot = {name: account_totals(rows, summ.get(name)) for name, rows in groups.items()}
    tot["ISA + Invest"] = tuple(sum(t[i] for t in tot.values()) for i in range(3))
    summary = summary_table({**groups, "ISA + Invest": holdings}, tot)

    combined = totals(holdings)
    invested, value, total_ppl = tot["ISA + Invest"]
    hero_sub = (f"{total_ppl / invested * 100:+.1f}% on {SYM}{invested:,.2f} invested"
                if invested else "Invested amount not available yet")
    hero_cls, hero_icon = direction(total_ppl)

    tiles = "".join([
        tile("Current value", value, "ISA + Invest", signed=False),
        tile("Invested", invested, "cost of holdings", signed=False),
        tile("Today", combined["Today"][0], "since local midnight"),
        tile("Last 7 days", combined["7 days"][0]),
        tile("Last 30 days", combined["30 days"][0]),
        tile("Last year", combined["1 year"][0]),
    ])

    accounts = "".join(
        f'<div class="card"><h2>{esc(name)} holdings</h2>{holdings_table(rows)}'
        f'<p class="note">Sorted by total profit or loss. "~" means the position was bought or sold '
        f"in that period, so the figure is estimated from the price move. \"n/a\" means there is no "
        f"earlier data yet.</p></div>"
        for name, rows in sorted(groups.items(), key=lambda g: (g[0] != "INVEST", g[0] != "ISA", g[0]))
    )
    try:
        hourly = hourly_section(hourly_data(c, uid, now))
    except sqlite3.Error as e:  # e.g. database busy; the rest of the dashboard still renders
        hourly = f'<div class="card"><h2>Hourly profit / loss by stock</h2><p class="note">Not available: {esc(e)}</p></div>'
    try:
        trends_html = trends_section(c, uid, holdings, now)
    except sqlite3.Error as e:
        trends_html = f'<div class="card"><h2>Trends</h2><p class="note">Not available: {esc(e)}</p></div>'
    try:
        predict_html = predict_section(c, uid, holdings, now)
    except sqlite3.Error as e:
        predict_html = f'<div class="card"><h2>Predict</h2><p class="note">Not available: {esc(e)}</p></div>'
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<script>setTimeout(() => location.reload(), 60000);  // reload keeps the #date=... chosen below</script>
<title>Trading 212 tracker</title><style>{CSS}</style></head>
<body><div class="wrap">
<h1>Trading 212 tracker</h1>
<div class="meta">Updated {time.strftime('%d %b %Y %H:%M', time.localtime(now))}
 · history since {time.strftime('%d %b %Y %H:%M', time.localtime(first))}
 · refreshes every minute · P&amp;L from Trading 212, shown in {esc(SYM)}</div>
{DEMO_BANNER if is_demo(c, uid) else ""}

<div class="tabs" role="tablist" aria-label="Dashboard sections">
  <button type="button" role="tab" id="tab-overview" data-tab="overview" aria-controls="panel-overview" aria-selected="true">Overview</button>
  <button type="button" role="tab" id="tab-hourly" data-tab="hourly" aria-controls="panel-hourly" aria-selected="false" tabindex="-1">Hourly</button>
  <button type="button" role="tab" id="tab-movers" data-tab="movers" aria-controls="panel-movers" aria-selected="false" tabindex="-1">Biggest movers</button>
  <button type="button" role="tab" id="tab-holdings" data-tab="holdings" aria-controls="panel-holdings" aria-selected="false" tabindex="-1">Holdings</button>
  <button type="button" role="tab" id="tab-trends" data-tab="trends" aria-controls="panel-trends" aria-selected="false" tabindex="-1">Trends</button>
  <button type="button" role="tab" id="tab-predict" data-tab="predict" aria-controls="panel-predict" aria-selected="false" tabindex="-1">Predict</button>
{INDIA_TAB if india_html else ""}
</div>

<div role="tabpanel" id="panel-overview" aria-labelledby="tab-overview">
<section class="hero">
  <div class="label">Total profit / loss since purchase, ISA + Invest</div>
  <div class="value {hero_cls}">{hero_icon}{money(total_ppl)}</div>
  <div class="sub">{hero_sub}</div>
</section>
<div class="tiles">{tiles}</div>

<div class="card"><h2>Profit / loss by period</h2>{summary}
<p class="note">Periods longer than your recorded history show "n/a" or a partial figure.</p></div>

<div class="card"><h2>Total profit / loss over time, ISA + Invest</h2>{line_svg(points)}
<p class="note">Move the mouse over the chart (or drag a finger) to see the date, the total and how much it changed
that day. A sale also lowers this line, because its profit is then realised and no longer counted here.</p></div>
</div>

<div role="tabpanel" id="panel-hourly" aria-labelledby="tab-hourly" hidden>
{hourly}
</div>

<div role="tabpanel" id="panel-movers" aria-labelledby="tab-movers" hidden>
<div class="card"><h2>Biggest movers since purchase, ISA + Invest combined</h2>
<div style="margin-bottom:16px">{gain_loss_table(groups, holdings)}</div>{bars_svg(movers(holdings))}</div>
</div>

<div role="tabpanel" id="panel-holdings" aria-labelledby="tab-holdings" hidden>
{accounts}
</div>

<div role="tabpanel" id="panel-trends" aria-labelledby="tab-trends" hidden>
{trends_html}
</div>

<div role="tabpanel" id="panel-predict" aria-labelledby="tab-predict" hidden>
{predict_html}
</div>
{india_panel(india_html, hidden=True)}
</div>
<script>{TABS_JS}{CHART_JS}{DETAILS_JS}</script>
</body></html>
"""
    return page


INDIA_TAB = ('<button type="button" role="tab" id="tab-india" data-tab="india" aria-controls="panel-india"'
             ' aria-selected="false" tabindex="-1">India ₹</button>')


def india_panel(india_html, hidden):
    if not india_html:
        return ""
    attr = " hidden" if hidden else ""
    return f'<div role="tabpanel" id="panel-india" aria-labelledby="tab-india"{attr}>\n{india_html}\n</div>'


def render_india_only(c, uid, now, india_html):
    """A user who has connected only ICICI Direct: the rupee tab on its own."""
    first = c.execute("SELECT MIN(ts) FROM snaps WHERE user_id=?", (uid,)).fetchone()[0]
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<script>setTimeout(() => location.reload(), 60000);</script>
<title>Investment tracker</title><style>{CSS}</style></head>
<body><div class="wrap">
<h1>Investment tracker</h1>
<div class="meta">Updated {time.strftime('%d %b %Y %H:%M', time.localtime(now))}
 · history since {time.strftime('%d %b %Y %H:%M', time.localtime(first))}
 · refreshes every minute · P&amp;L from ICICI Direct, shown in {INR_SYM}</div>
<div class="tabs" role="tablist" aria-label="Dashboard sections">
{INDIA_TAB.replace('aria-selected="false" tabindex="-1"', 'aria-selected="true"')}
</div>
{india_panel(india_html, hidden=False)}
</div>
<script>{TABS_JS}{CHART_JS}</script>
</body></html>
"""
