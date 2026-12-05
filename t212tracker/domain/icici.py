"""ICICI Direct holdings as the Breeze API reports them. Pure logic: no database, no network.

Breeze returns numbers as strings and its field names are not all confirmed, so each value
is looked up under a few names, the way AVG_KEYS does for Trading 212."""
import time

IST = 5 * 3600 + 30 * 60  # India has no daylight saving time
# 09:15 to 16:00 IST, Monday to Friday. Trading stops at 15:30; the extra half hour picks up the
# closing price, which the exchanges publish shortly after.
OPEN_MINUTE, CLOSE_MINUTE = 9 * 60 + 15, 16 * 60

QTY_KEYS = ("quantity", "qty")
AVG_KEYS = ("average_price", "avg_price", "averagePrice")
PRICE_KEYS = ("current_market_price", "ltp", "last_traded_price", "market_price")
CODE_KEYS = ("stock_code", "stockCode")
NAME_KEYS = ("company_name", "stock_name")


def _num(raw, keys):
    for k in keys:
        v = raw.get(k)
        if v not in (None, ""):
            try:
                return float(str(v).replace(",", ""))
            except ValueError:
                continue
    return None


def _text(raw, keys):
    return next((str(raw[k]).strip() for k in keys if raw.get(k)), None)


def parse_holding(raw):
    """One Breeze portfolio holding as the dict parse_position returns, all money in INR.
    Returns None when the row has no stock code, no quantity or no price."""
    code = _text(raw, CODE_KEYS)
    qty, price, avg = _num(raw, QTY_KEYS), _num(raw, PRICE_KEYS), _num(raw, AVG_KEYS)
    if not code or not qty or price is None:
        return None
    exchange = (_text(raw, ("exchange_code",)) or "NSE").upper()
    value = qty * price
    cost = qty * avg if avg is not None else None
    return {
        "ticker": f"{code}_{exchange}_EQ", "name": _text(raw, NAME_KEYS) or code, "ccy": "INR",
        "qty": qty, "price": price, "avg": avg, "value": value, "cost": cost,
        "ppl": value - cost if cost is not None else 0.0,
    }


def parse_holdings(raws):
    """Parsed holdings; a stock held on both NSE and BSE stays as two lines, as Breeze reports it."""
    return [p for p in (parse_holding(r) for r in raws) if p]


def summary_from(parsed):
    """Account totals from the holdings, shaped like the Trading 212 summary so the same
    storage code can save them. ICICI has no cash figure here."""
    cost = sum(p["cost"] or 0.0 for p in parsed)
    value = sum(p["value"] for p in parsed)
    return {"currency": "INR", "totalCash": None,
            "investments": {"totalCost": cost, "currentValue": value, "unrealizedProfitLoss": value - cost}}


def market_open(now):
    """True from 09:15 to 16:00 IST on weekdays. Exchange holidays are not known here."""
    t = time.gmtime(now + IST)
    minute = t.tm_hour * 60 + t.tm_min
    return t.tm_wday < 5 and OPEN_MINUTE <= minute <= CLOSE_MINUTE
