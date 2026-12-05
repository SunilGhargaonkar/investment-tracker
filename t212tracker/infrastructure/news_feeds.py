"""Free public news feeds (RSS/Atom) and market levels. No API keys, nothing to pay for.

Everything fetched here is untrusted text: titles are stored as plain text and escaped when shown,
and only http(s) links are kept."""
import email.utils
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import quote, quote_plus

import requests

UA = "Mozilla/5.0 (compatible; t212-tracker news reader)"
TIMEOUT = 12
MAX_BYTES = 3_000_000  # a feed larger than this is refused
ATOM = "{http://www.w3.org/2005/Atom}"

# General business and economy feeds: (key, url, source shown when the feed does not name one)
GENERAL_FEEDS = [
    ("cnbc-top", "https://www.cnbc.com/id/100003114/device/rss/rss.html", "CNBC"),
    ("cnbc-economy", "https://www.cnbc.com/id/20910258/device/rss/rss.html", "CNBC"),
    ("bbc-business", "https://feeds.bbci.co.uk/news/business/rss.xml", "BBC"),
    ("marketwatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "MarketWatch"),
    ("fed", "https://www.federalreserve.gov/feeds/press_all.xml", "Federal Reserve"),
]


def get(url, accept="application/rss+xml, application/atom+xml, application/xml, text/xml"):
    r = requests.get(url, headers={"User-Agent": UA, "Accept": accept}, timeout=TIMEOUT, stream=True)
    try:
        r.raise_for_status()
        body = r.raw.read(MAX_BYTES + 1, decode_content=True)
    finally:
        r.close()
    if len(body) > MAX_BYTES:
        raise ValueError("response too large")
    return body


def google_news_url(query, days=2):
    return ("https://news.google.com/rss/search?q=" + quote_plus(f"{query} when:{days}d")
            + "&hl=en-GB&gl=GB&ceid=GB:en")


def yahoo_rss_url(sym):
    return "https://feeds.finance.yahoo.com/rss/2.0/headline?s=" + quote(sym) + "&region=US&lang=en-US"


def _text(el, tag):
    found = el.find(tag)
    return (found.text or "").strip() if found is not None and found.text else ""


def _when(value):
    """RSS (RFC 822) or Atom (ISO 8601) date to a Unix time, or None."""
    if not value:
        return None
    try:
        return int(email.utils.parsedate_to_datetime(value).timestamp())
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _clean(title):
    title = html.unescape(re.sub(r"<[^>]+>", "", title or ""))
    return re.sub(r"\s+", " ", title).strip()


def parse_feed(body, default_source):
    """Items of an RSS 2.0 or Atom feed as dicts: title, url, source, ts (ts may be None)."""
    root = ET.fromstring(body)
    items = []
    for it in root.iter("item"):
        source = _text(it, "source") or default_source
        title = _clean(_text(it, "title"))
        if source and title.endswith(" - " + source):  # Google News adds " - Source" to every title
            title = title[: -len(source) - 3].rstrip()
        items.append({"title": title, "url": _text(it, "link"), "source": source, "ts": _when(_text(it, "pubDate"))})
    for it in root.iter(ATOM + "entry"):
        link = it.find(ATOM + "link")
        items.append({
            "title": _clean(_text(it, ATOM + "title")),
            "url": (link.get("href") or "").strip() if link is not None else "",
            "source": default_source,
            "ts": _when(_text(it, ATOM + "published") or _text(it, ATOM + "updated")),
        })
    return [i for i in items if i["title"] and re.match(r"https?://", i["url"])]


def fetch_feed(url, default_source):
    return parse_feed(get(url), default_source)


def fetch_quote(symbol):
    """(price, change % since the previous close, time) from Yahoo Finance's public chart data."""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/" + quote(symbol, safe="") + "?range=5d&interval=1d"
    data = json.loads(get(url, accept="application/json"))["chart"]["result"][0]
    meta = data["meta"]
    price, when = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    stamps = data.get("timestamp") or []
    closes = [(t, c) for t, c in zip(stamps, data["indicators"]["quote"][0].get("close") or []) if c is not None]
    if price is None or not closes:
        raise ValueError(f"no price for {symbol}")
    # the last daily bar is today's while the market is open (or the latest session); compare with the one before
    day = lambda t: datetime.fromtimestamp(t, timezone.utc).date()  # noqa: E731
    prev = [c for t, c in closes if when is None or day(t) < day(when)]
    if not prev:
        raise ValueError(f"no previous close for {symbol}")
    return price, (price / prev[-1] - 1) * 100, when
