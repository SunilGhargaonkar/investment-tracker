"""Instrument names and symbols. Pure data and logic: no database, no network."""

# The API still reports some holdings under their old SPAC/merger codes. Quantities
# match the renamed holding in the Trading 212 app, so these are the same positions.
ALIASES = {
    "YNDX": "NBIS", "VACQ": "RKLB", "IPOB": "OPEN", "IPOE": "SOFI",
    "ARNC": "HWM", "IPAX": "LUNR", "SNII": "RGTI",
}

# Fund names by symbol (after alias). Unknown symbols show the symbol only.
NAMES = {
    "AAPL": "Apple", "AMD": "AMD", "AMZN": "Amazon", "AVGO": "Broadcom",
    "BLK": "BlackRock", "CRSP": "CRISPR Therapeutics", "CRWD": "CrowdStrike",
    "DUOL": "Duolingo", "FB": "Meta Platforms", "GOOGL": "Alphabet",
    "HOOD": "Robinhood", "MSFT": "Microsoft", "MSTR": "Strategy (MicroStrategy)",
    "NET": "Cloudflare", "NFLX": "Netflix", "NVDA": "NVIDIA", "PLTR": "Palantir",
    "SHOP": "Shopify", "UBER": "Uber", "VRT": "Vertiv", "WDC": "Western Digital",
    "AIR": "AAR Corp", "NBIS": "Nebius Group", "RKLB": "Rocket Lab", "OPEN": "Opendoor Technologies",
    "SOFI": "SoFi Technologies", "HWM": "Howmet Aerospace", "LUNR": "Intuitive Machines",
    "RGTI": "Rigetti Computing", "OPENL": "Opendoor warrants (L)", "OPENW": "Opendoor warrants (W)",
    "OPENZ": "Opendoor warrants (Z)", "VUAGl": "Vanguard S&P 500 UCITS ETF (Acc)",
    "VXUSl": "Vanguard FTSE All-World ex-US", "ANT": "Anthropic",
}


def symbol(ticker):
    """Trading 212 ticker (e.g. AIR_US_EQ, VUAGl_EQ) to the symbol used across the app (AIR, VUAGl)."""
    sym = ticker.split("_")[0]
    return ALIASES.get(sym, sym)
