"""Positions as Trading 212 reports them, and the rule for concentration alerts."""
AVG_KEYS = ("averagePricePaid", "averagePrice")  # API field names to try for average buy price


def parse_position(p):
    """Normalise one position from either shape the API may return.

    Current /equity/positions: ticker and name under `instrument`, money under
    `walletImpact` (account currency). Legacy /equity/portfolio: flat fields, no
    value or cost. `price` is always in the instrument currency."""
    if "instrument" in p:
        inst = p["instrument"]
        wi = p.get("walletImpact") or {}
        return {
            "ticker": inst["ticker"], "name": inst.get("name") or inst["ticker"],
            "ccy": inst.get("currency"), "qty": p["quantity"], "price": p["currentPrice"],
            "ppl": wi.get("unrealizedProfitLoss", 0.0), "value": wi.get("currentValue"),
            "cost": wi.get("totalCost"), "avg": p.get("averagePricePaid"),
        }
    return {
        "ticker": p["ticker"], "name": p["ticker"], "ccy": None, "qty": p["quantity"],
        "price": p["currentPrice"], "ppl": p.get("ppl", 0.0), "value": None, "cost": None,
        "avg": next((p[k] for k in AVG_KEYS if k in p), None),
    }


def concentration_alerts(rows, max_pct):
    """rows: dicts with ticker and value (account currency). Returns [(ticker, weight %)]
    for holdings above max_pct of the invested total (cash excluded)."""
    vals = [(r["ticker"], r.get("value")) for r in rows]
    if any(v is None for _, v in vals):
        return []  # legacy endpoint: no market values, so no weights
    total = sum(v for _, v in vals)
    if total <= 0:
        return []
    return [(t, v / total * 100) for t, v in vals if v / total * 100 > max_pct]
