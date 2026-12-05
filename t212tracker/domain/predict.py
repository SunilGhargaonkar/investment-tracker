"""Predict tab: an Add / Hold / Trim / Sell call for each holding, with the short reason behind it.
Pure logic: no database, no network.

The rules follow how a long-serving portfolio manager reviews a book, in this order:
  1. Risk first. No single stock should be able to sink the portfolio: a position above
     MAX_WEIGHT of the money is trimmed, whatever its story.
  2. Trend. Add to what is going up (price above its 20- and 50-day averages), be slow to add to
     what is going down. Do not chase a stock that jumped in a few days; buy pullbacks in an uptrend.
  3. News. Several upbeat or downbeat headlines about the company, and hot market themes the
     company is exposed to, tilt the call.
  4. Discipline. Bank part of a very large gain once momentum fades; review a deep loss that is
     still falling instead of hoping it comes back.
A Sell needs evidence about the company itself, not just a falling price or gloomy market themes:
downbeat news about it, or a deep loss that is still falling. Otherwise weakness is a Hold (don't add
until it turns), because good companies dip with the market and recover.
Index funds are the core of a portfolio and are only ever Added to or Held.

These are rules applied to prices and headline words, not a forecast anyone can rely on."""
import math
from statistics import mean, pstdev

from t212tracker.domain import trends

ADD, HOLD, TRIM, SELL = "Add", "Hold", "Trim", "Sell"
ORDER = {ADD: 0, TRIM: 1, SELL: 2, HOLD: 3}

MAX_WEIGHT = 0.15         # one stock above this share of the portfolio: trim
MAX_WEIGHT_FUND = 0.60    # a diversified fund can be much larger
NO_ADD_WEIGHT = 0.10      # at or above this, a strong stock is held rather than added to
BIG_GAIN = 1.5            # +150% on cost: start banking some profit once the trend fades
DEEP_LOSS = -0.30         # -30% on cost and still falling: question the reason for owning it
HIGH_VOL = 0.60           # annualised volatility above 60%: keep the position small
MIN_DAYS = 20             # trading days of prices needed for a trend
HOT_THEME = 8             # a theme with this many headlines in 48h counts as moving markets
# themes where bad-sounding headlines help these holdings (war news lifts defence, oil spikes lift energy)
BENEFITS = {"war": {"defence"}, "energy": {"energy"}}
# market-wide sell-offs and rallies are not about any one company: the daily stance covers them,
# and selling a single stock because the whole market is fearful locks in the loss
NOT_STOCK_THEMES = {"markets"}
NEWS_SHARE = 0.25         # at least this share of a holding's headlines must lean one way to count


def stats(closes):
    """Price statistics from daily closes (oldest first; the last one is today's price)."""
    p = closes[-1]

    def ret(n):
        return p / closes[-1 - n] - 1 if len(closes) > n and closes[-1 - n] else None

    window = closes[-63:]  # about three months
    rets = [math.log(b / a) for a, b in zip(window, window[1:]) if a > 0 and b > 0]
    return {
        "price": p, "days": len(closes), "r5": ret(5), "r21": ret(21), "r63": ret(63),
        "sma20": mean(closes[-20:]) if len(closes) >= 20 else None,
        "sma50": mean(closes[-50:]) if len(closes) >= 50 else None,
        "dd": p / max(window) - 1 if window and max(window) else None,
        "vol": pstdev(rets) * math.sqrt(252) if len(rets) >= 10 else None,
    }


def theme_pressure(sym, theme_stats):
    """[(theme title, +1 helps / -1 hurts, headline count)] for hot themes this holding is exposed to.
    theme_stats: theme key -> (headline count, net tone = upbeat minus downbeat headlines)."""
    tags = trends.SECTORS.get(sym, set())
    out = []
    for t in trends.THEMES:
        count, net = theme_stats.get(t["key"], (0, 0))
        if t["key"] in NOT_STOCK_THEMES or count < HOT_THEME or not tags & t["exposed"] or abs(net) < max(3, count // 5):
            continue
        sign = 1 if net > 0 else -1
        if tags & BENEFITS.get(t["key"], set()):
            sign = -sign  # bad news for the world is business for this one
        out.append((t["title"], sign, count))
    return out


def _pct(v):
    return f"{v * 100:+.0f}%"


def assess(h, mood=""):
    """One holding's call. h: sym, fund (bool), weight (0-1), gain (profit / cost), closes (daily, oldest
    first), tones (tone of each recent headline about it: -1/0/+1), themes (from theme_pressure).
    mood: "pos" (risk-on), "neg" (risk-off) or "".
    Returns {action, confidence, reason, signals: [(points, text)], stats}."""
    fund = h.get("fund", False)
    s = stats(h["closes"]) if h["closes"] else {"days": 0}
    sig = []  # (points, text): positive supports buying, negative supports selling
    confirmed = None  # company-specific reason to sell beyond the price: its own bad news, a deep loss

    # 2. trend
    trend = 0
    if s.get("sma20"):
        p, a20, a50 = s["price"], s["sma20"], s.get("sma50")
        both = "20- and 50-day" if a50 else "20-day"
        if p > a20 and (a50 is None or a20 > a50):
            trend = 1
            sig.append((1 if fund else 2, f"uptrend: price above its {both} average"))
        elif p < a20 and (a50 is None or a20 < a50):
            trend = -1
            sig.append((-1 if fund else -2, f"downtrend: price below its {both} average"))
        else:
            sig.append((0, "trend unclear: price and averages crossing"))
        if s["r21"] is not None and abs(s["r21"]) >= 0.15:
            sig.append((1 if s["r21"] > 0 else -1, f"{_pct(s['r21'])} in a month"))
        if s["r5"] is not None and s["r5"] >= 0.12:
            sig.append((-1, f"jumped {_pct(s['r5'])} in 5 days: wait for a pullback, don't chase"))
        dd, long_up = s["dd"], (a50 and p > a50) or (s["r63"] or 0) > 0
        if dd is not None and dd <= -0.12 and long_up and trend >= 0:
            sig.append((1, f"{_pct(dd)} from its 3-month high while the longer trend holds: a better entry"))
        elif dd is not None and dd <= -0.30 and trend < 0:
            sig.append((-1, f"{_pct(dd)} from its 3-month high and still falling"))
    if fund:
        sig.append((1, "diversified core fund: keep adding steadily"))

    # 3. news and themes
    tones = h.get("tones", [])
    up, down = tones.count(1), tones.count(-1)
    lean = max(3, NEWS_SHARE * len(tones))
    if up >= lean and up >= 2 * down:
        sig.append((1, f"news upbeat: {up} of {len(tones)} recent headlines positive"))
    elif down >= lean and down >= 2 * up:
        confirmed = f"news negative: {down} of {len(tones)} recent headlines downbeat"
        sig.append((-1, confirmed))
    themes = h.get("themes", [])
    if themes:
        net = sum(sign for _, sign, _ in themes)
        title, sign, count = max(themes, key=lambda t: (t[1] == (1 if net > 0 else -1), t[2]))
        if net:
            text = f"{'helped' if sign > 0 else 'hurt'} by a hot market theme: {title} ({count} headlines)"
            sig.append((1 if net > 0 else -1, text))

    # 4. discipline and risk notes
    gain, weight, vol = h.get("gain"), h.get("weight", 0), s.get("vol")
    if gain is not None and gain <= DEEP_LOSS and trend < 0 and not fund:
        text = f"{_pct(gain)} on cost and still falling: check the reason you bought it still holds"
        sig.append((-1, text))
        confirmed = confirmed or text
    if vol is not None and vol >= HIGH_VOL and not fund:
        sig.append((0, f"very volatile ({vol * 100:.0f}% a year): keep it a small position"))
    if mood == "neg":
        sig.append((0, "market fearful today: act in stages, not all at once"))

    score = sum(pts for pts, _ in sig)
    action = ADD if score >= 3 else SELL if score <= -3 else HOLD
    lead = None

    # 1. risk overrides
    limit = MAX_WEIGHT_FUND if fund else MAX_WEIGHT
    if weight >= limit:
        lead = f"{weight * 100:.0f}% of your portfolio, above the {limit * 100:.0f}% one holding should be"
        action = HOLD if action == ADD else TRIM
    elif gain is not None and gain >= BIG_GAIN and s.get("sma20") and trend <= 0 and not fund and action != SELL:
        lead = f"up {_pct(gain)} on cost and momentum fading: bank part of the gain"
        action = TRIM
    elif action == ADD and weight >= NO_ADD_WEIGHT and not fund:
        lead = f"strong, but already {weight * 100:.0f}% of your portfolio: no need to add"
        action = HOLD
    elif action == ADD and vol is not None and vol >= HIGH_VOL and weight >= 0.05:
        lead = f"strong, but very volatile and already {weight * 100:.0f}% of your portfolio"
        action = HOLD
    if fund and action == SELL:
        action = HOLD
        lead = "index funds follow the whole market: hold through dips rather than sell"
    elif action == SELL and not confirmed:
        action = HOLD
        weak = [t for p, t in sorted(sig, key=lambda x: x[0]) if p < 0][:2]
        lead = "; ".join(weak) + ", but no bad news about the company itself: hold, and don't add until it turns"
    if s["days"] < MIN_DAYS and action in (ADD, SELL):
        action = HOLD
        lead = f"only {s['days']} days of prices so far: too early for a firm call"

    # confidence: how strongly and how consistently the signals point one way
    moves = [p for p, _ in sig if p]
    agree = sum(1 for p in moves if (p > 0) == (score > 0)) / len(moves) if moves and score else 0
    if s["days"] < MIN_DAYS:
        confidence = "Low"
    elif abs(score) >= 4 and agree >= 0.75 and s["days"] >= 50:
        confidence = "High"
    elif abs(score) >= 2 or lead:
        confidence = "Medium"
    else:
        confidence = "Low"

    return {"action": action, "confidence": confidence, "score": score, "stats": s,
            "signals": sorted(sig, key=lambda x: -abs(x[0])), "reason": _reason(action, lead, sig, confirmed)}


def _reason(action, lead, sig, confirmed=None):
    """One short sentence: what decided the call."""
    pros = [t for p, t in sorted(sig, key=lambda x: -x[0]) if p > 0]
    cons = [t for p, t in sorted(sig, key=lambda x: x[0]) if p < 0]
    if action == ADD:
        parts = pros[:2]
    elif action == SELL:  # the main weakness plus what confirms it is more than a dip
        parts = [cons[0]] + ([confirmed] if confirmed and confirmed != cons[0] else cons[1:2])
    elif action == TRIM:
        parts = [lead] + cons[:1]
    else:  # HOLD
        if lead:
            parts = [lead]
        elif pros and cons:
            parts = [pros[0], "but " + cons[0]]
        else:
            parts = (pros or cons)[:1] or ["no strong signal either way: let it run"]
    text = "; ".join(p for p in parts if p)
    return text[0].upper() + text[1:] + "."


def stance(mood, calls, weights, sector_weights):
    """(title, advice) for the whole portfolio. calls: list of actions; weights: sorted, largest first;
    sector_weights: tag -> share of the portfolio."""
    title, advice = {
        "neg": ("Defensive", "The market is fearful. Do not sell good companies into panic; add only to the "
                             "strongest names, in small steps, and keep some cash for better prices."),
        "pos": ("Constructive, with discipline", "Buyers are in control. Use the strength to trim what has grown "
                                                 "too large rather than chase what already jumped."),
    }.get(mood, ("Neutral", "No market-wide signal today. Let the calls on each holding below guide you, and "
                            "rebalance slowly."))
    notes = []
    top3 = sum(weights[:3])
    if top3 >= 0.5:
        notes.append(f"Your 3 largest holdings are {top3 * 100:.0f}% of the money: one bad quarter for them "
                     "moves the whole portfolio.")
    labels = {"ai": "AI", "semis": "chips", "growth": "high-growth stocks", "bigtech": "big tech",
              "crypto": "crypto-linked stocks", "fintech": "fintech"}
    for tag, w in sorted(sector_weights.items(), key=lambda x: -x[1]):
        if tag in labels and w >= 0.4:
            notes.append(f"{w * 100:.0f}% of the money rides on {labels[tag]}; these tend to fall together.")
            break
    n = {a: calls.count(a) for a in ORDER}
    notes.append(f"{n[ADD]} to add, {n[HOLD]} to hold, {n[TRIM]} to trim, {n[SELL]} to sell.")
    return title, advice, notes
