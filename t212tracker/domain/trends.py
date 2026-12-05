"""Market trends: which themes a headline is about, how it reads, which holdings a theme touches,
and the overall market mood. Pure logic: no database, no network.

The playbook lines describe how markets have usually reacted to each kind of news over many
cycles. They are context for reading the headlines, not advice to buy or sell."""
import re

from t212tracker.domain.instruments import NAMES

# Each theme: the words that put a headline in it, a Google News search that finds more of it,
# how markets usually react, and the sector tags of holdings most exposed to it.
THEMES = [
    {
        "key": "war", "title": "War & geopolitics",
        "words": r"wars?|warfare|invasion|invade[sd]?|missiles?|air ?strikes?|drone strikes?|military|troops|"
                 r"ceasefire|truce|nato|geopolitic\w*|sanctions?|conflict|hostilities|nuclear",
        "query": "war OR invasion OR missile OR sanctions OR ceasefire stock market",
        "playbook": "Fear trade: money runs to defence, oil, gold and the US dollar; airlines, travel and richly "
                    "valued growth stocks are sold first. Ceasefire or peace talks usually reverse it within days.",
        "exposed": {"defence", "aerospace", "travel", "energy"},
    },
    {
        "key": "rates", "title": "Interest rates & central banks",
        "words": r"fed|federal reserve|fomc|powell|rate cuts?|rate hikes?|interest rates?|central banks?|ecb|"
                 r"lagarde|bank of england|boe|bank of japan|boj|treasury yields?|bond yields?|10-year yield",
        "query": "\"Federal Reserve\" OR ECB OR \"Bank of England\" interest rates markets",
        "playbook": "Lower rates or falling bond yields lift growth tech, fintech and housing; talk of higher-for-longer "
                    "hits them hardest. When the US 10-year yield jumps, high-valuation stocks usually fall.",
        "exposed": {"growth", "fintech", "housing", "finance"},
    },
    {
        "key": "inflation", "title": "Inflation, jobs & growth data",
        "words": r"inflation|cpi|pce|consumer prices|payrolls?|jobs report|jobless|unemployment|labou?r market|"
                 r"wages|gdp|recession|stagflation|retail sales|consumer confidence",
        "query": "inflation OR CPI OR \"jobs report\" OR recession markets",
        "playbook": "Hot inflation or jobs numbers mean fewer rate cuts, so growth stocks dip. Weak numbers bring cuts "
                    "closer but raise recession fears, which hurts consumer and cyclical names.",
        "exposed": {"growth", "consumer", "housing"},
    },
    {
        "key": "trade", "title": "Tariffs & trade",
        "words": r"tariffs?|trade wars?|trade deal|trade talks|export controls?|export curbs?|export bans?|"
                 r"import duties|customs duties|protectionis\w*|decoupling",
        "query": "tariffs OR \"trade war\" OR \"export controls\" stocks",
        "playbook": "Tariffs and export curbs hit chipmakers and companies that sell to or build in China first. "
                    "Any deal or delay usually sparks a quick relief rally.",
        "exposed": {"china", "semis"},
    },
    {
        "key": "energy", "title": "Oil & energy",
        "words": r"oil|crude|brent|wti|opec\+?|natural gas|lng|energy prices|petrol|gasoline",
        "query": "\"oil prices\" OR OPEC OR crude markets",
        "playbook": "Rising oil helps energy producers and hurts airlines, transport and consumers, and feeds inflation "
                    "worries. Falling oil does the opposite.",
        "exposed": {"travel", "aerospace", "energy"},
    },
    {
        "key": "ai", "title": "AI & chips",
        "words": r"ai|a\.i\.|artificial intelligence|chips?|chipmakers?|semiconductors?|gpus?|data cent(?:er|re)s?|"
                 r"openai|anthropic|nvidia|hyperscalers?|capex",
        "query": "AI stocks OR chipmakers OR semiconductors",
        "playbook": "AI spending news moves chipmakers and cloud names together. Big capex plans lift suppliers such as "
                    "NVIDIA and Broadcom; doubts about AI payback trigger sharp, group-wide sell-offs.",
        "exposed": {"ai", "semis"},
    },
    {
        "key": "regulation", "title": "Regulation, hearings & legal",
        "words": r"congress\w*|senate|senators?|hearing|testif\w*|antitrust|lawsuits?|sued|sues|probes?|probed|"
                 r"investigat\w*|sec|regulators?|regulation|fined|fines?|penalty|subpoena\w*|ftc|doj",
        "query": "congress hearing OR antitrust OR \"SEC probe\" stock",
        "playbook": "Hearings, probes, lawsuits and fines hit the named company hardest, often 5-10% in a day. If no "
                    "penalty follows, the drop is usually recovered within weeks.",
        "exposed": {"bigtech"},
    },
    {
        "key": "earnings", "title": "Earnings & guidance",
        "words": r"earnings|quarterly results|results|revenue|guidance|outlook|forecasts?|profit warning|"
                 r"beats?|misses|missed|eps",
        "query": "earnings guidance shares",
        "playbook": "Guidance moves a stock more than last quarter's numbers: a beat with a weak outlook still falls. "
                    "Big surprises often spread to peers in the same industry.",
        "exposed": set(),
    },
    {
        "key": "crypto", "title": "Crypto",
        "words": r"bitcoin|btc|crypto\w*|ether|ethereum|stablecoins?|coinbase",
        "query": "bitcoin price stocks",
        "playbook": "Bitcoin swings move crypto-linked stocks such as Robinhood, Coinbase and Strategy by more than "
                    "the coins themselves.",
        "exposed": {"crypto"},
    },
    {
        "key": "markets", "title": "Market-wide sell-offs & rallies",
        "words": r"sell-?offs?|rout|plunges?|slump\w*|crash\w*|rally|rallies|rallied|record highs?|all-time highs?|"
                 r"correction|bear market|bull market|volatility|vix|wall street|stock market|s&p 500|nasdaq|"
                 r"dow jones|ftse",
        "query": "\"stock market\" today \"Wall Street\"",
        "playbook": "When everything falls together the selling is driven by fear, not company news. Quality holdings "
                    "tend to recover first; selling into panic locks in the loss.",
        "exposed": {"index", "growth"},
    },
]
for _t in THEMES:
    _t["re"] = re.compile(r"\b(?:" + _t["words"] + r")\b", re.IGNORECASE)
THEME_BY_KEY = {t["key"]: t for t in THEMES}

# What each holding is exposed to. Symbols not listed only match by name in headlines.
SECTORS = {
    "AAPL": {"bigtech", "china", "consumer"}, "AMD": {"semis", "ai", "china", "growth"},
    "AMZN": {"bigtech", "ai", "consumer"}, "ANT": {"ai", "growth"}, "AVGO": {"semis", "ai", "china"},
    "BLK": {"finance"}, "CRSP": {"growth"}, "CRWD": {"growth"}, "DUOL": {"growth", "consumer"},
    "FB": {"bigtech", "ai"}, "GOOGL": {"bigtech", "ai"}, "HOOD": {"fintech", "crypto", "growth"},
    "HWM": {"aerospace", "defence"}, "AIR": {"aerospace", "defence"}, "LUNR": {"space", "defence", "growth"},
    "MSFT": {"bigtech", "ai"}, "MSTR": {"crypto"}, "NBIS": {"ai", "growth"}, "NET": {"growth", "ai"},
    "NFLX": {"consumer"}, "NVDA": {"semis", "ai", "china", "growth"}, "OPEN": {"housing", "growth"},
    "OPENL": {"housing", "growth"}, "OPENW": {"housing", "growth"}, "OPENZ": {"housing", "growth"},
    "PLTR": {"ai", "growth", "defence"}, "RGTI": {"growth"}, "RKLB": {"space", "defence", "growth"},
    "SHOP": {"growth", "consumer"}, "SOFI": {"fintech", "growth"}, "UBER": {"travel", "consumer"},
    "VRT": {"ai"}, "VUAGl": {"index"}, "VXUSl": {"index"}, "WDC": {"semis", "ai"},
}

# Symbols that are also everyday words: only their company name counts as a mention.
WORD_SYMBOLS = {"AIR", "ALL", "ANT", "ARE", "CAN", "FOR", "HOOD", "IT", "NET", "NOW", "ON", "OPEN", "SHOP", "SO"}

_POS = re.compile(r"\b(?:surg\w*|soar\w*|jump\w*|rall(?:y|ies|ied)|gains?|gained|rises?|rising|rose|climb\w*|beats?|"
                  r"record|upgrade[sd]?|boost\w*|strong\w*|rebound\w*|outperform\w*|tops|higher)\b", re.IGNORECASE)
_NEG = re.compile(r"\b(?:plung\w*|slump\w*|tumbl\w*|sinks?|sank|falls?|fell|drops?|dropped|slid(?:e|es)?|crash\w*|"
                  r"misses|missed|downgrade[sd]?|warn\w*|probes?|lawsuits?|sued|fears?|concerns?|weak\w*|losses|"
                  r"sell-?offs?|lower|layoffs?|recession|slashe[sd]|cuts? (?:jobs|outlook|forecast|guidance))\b",
                  re.IGNORECASE)


def themes_of(title):
    """Theme keys a headline belongs to, in THEMES order."""
    return [t["key"] for t in THEMES if t["re"].search(title or "")]


def tone(title):
    """+1 if a headline reads positive, -1 if negative, 0 if mixed or neutral. Word counting only."""
    pos, neg = len(_POS.findall(title or "")), len(_NEG.findall(title or ""))
    return (pos > neg) - (neg > pos)


def search_name(sym, t212_name=None):
    """Name to search the news for, or None for holdings that have no news of their own (funds, warrants)."""
    if "index" in SECTORS.get(sym, set()):
        return None
    name = NAMES.get(sym) or t212_name or sym
    if "warrant" in name.lower() or (t212_name and "warrant" in t212_name.lower()):
        return None
    name = re.sub(r"\s*\((?:class [a-z]|acc|dist)\)", "", name, flags=re.IGNORECASE)
    return name.split(" - ")[0].strip() or None


def mention_pattern(sym, name):
    """Regex that finds a holding in a headline: its name, or its symbol when that is not a common word."""
    parts = []
    if name:
        base = re.sub(r"\b(?:inc|corp|corporation|plc|ltd|holdings|group|technologies|markets|co)\b\.?", "",
                      name, flags=re.IGNORECASE).strip(" ,.")
        if len(base) >= 3:
            parts.append(r"(?i:\b" + re.escape(base) + r"\b)")
    if sym and len(sym) >= 3 and sym.upper() == sym and sym not in WORD_SYMBOLS:
        parts.append(r"\b" + re.escape(sym) + r"\b")
    return re.compile("|".join(parts)) if parts else None


# Established newsrooms come first; price-ticker pages and prediction sites are not news.
TRUSTED_SOURCES = re.compile(
    r"reuters|bloomberg|cnbc|financial times|\bft\b|wall street journal|wsj|\bbbc\b|marketwatch|barron|"
    r"associated press|ap news|guardian|economist|yahoo finance|investor's business daily|morningstar|"
    r"motley fool|seeking alpha|business insider|fortune|axios|nikkei|federal reserve|cnn|techcrunch|"
    r"the information|sky news|the times|telegraph|this is money", re.IGNORECASE)
_JUNK = re.compile(r"price (?:prediction|forecast|today|chart)|live price|tokeni[sz]ed|marketcap|"
                   r"funding, investors|stock forecasts?\b", re.IGNORECASE)
_CLICKBAIT = re.compile(r"should you buy|buy now|millionaire|could soar|is it time to|before it'?s too late|"
                        r"\bno-brainer\b|\bto buy (?:in|this|and hold)", re.IGNORECASE)


def is_junk(title):
    return bool(_JUNK.search(title or ""))


def quality(source, title):
    """Sort key for headlines: 0 established newsroom, 1 other, 2 clickbait."""
    if _CLICKBAIT.search(title or ""):
        return 2
    return 0 if TRUSTED_SOURCES.search(source or "") else 1


def exposed_holdings(theme_key, symbols):
    """Holdings (symbols) whose sectors are exposed to a theme."""
    tags = THEME_BY_KEY[theme_key]["exposed"]
    return [s for s in symbols if SECTORS.get(s, set()) & tags]


# Market levels shown on the Trends tab: (Yahoo Finance symbol, label, kind)
MARKETS = [
    ("^GSPC", "S&P 500", "index"), ("^IXIC", "Nasdaq", "index"), ("^FTSE", "FTSE 100", "index"),
    ("^VIX", "VIX fear gauge", "index"), ("^TNX", "US 10-yr yield", "yield"), ("GC=F", "Gold", "usd"),
    ("BZ=F", "Brent oil", "usd"), ("GBPUSD=X", "GBP/USD", "fx"), ("BTC-USD", "Bitcoin", "usd"),
]


def mood(quotes):
    """(label, css class, one line on what the market is doing, what that usually means for holders).
    quotes: Yahoo symbol -> (price, change %). None when the S&P 500 is not known yet."""
    spx = quotes.get("^GSPC", (None, None))[1]
    if spx is None:
        return None
    vix_level, vix = quotes.get("^VIX", (None, None))
    gold = quotes.get("GC=F", (None, None))[1]
    facts = [f"S&P 500 {spx:+.1f}%"]
    if vix is not None:
        facts.append(f"VIX {vix:+.0f}%")
    if gold is not None:
        facts.append(f"gold {gold:+.1f}%")
    facts = ", ".join(facts)
    if spx <= -1 or (vix is not None and vix >= 10 and spx < 0) or (vix_level is not None and vix_level >= 25):
        return ("Risk-off: fearful", "neg", f"{facts}. Investors are moving to safety.",
                "Fear days are rarely the best day to sell good companies. First check whether your holding fell "
                "with the market or on its own news.")
    if spx >= 0.7 and (vix is None or vix < 0):
        return ("Risk-on: confident", "pos", f"{facts}. Buyers are in control.",
                "Broad rallies lift weak names too. It is a better moment to trim a holding that has grown too "
                "large than to chase what already jumped.")
    if abs(spx) < 0.3:
        return ("Calm", "", f"{facts}. A quiet day for the market as a whole.",
                "On quiet days company news such as earnings and guidance drives the biggest moves.")
    return ("Mixed", "", f"{facts}. Money is moving between sectors rather than leaving the market.",
            "Rotation days reward patience: sector moves often reverse within a week.")
