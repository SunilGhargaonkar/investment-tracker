"""Collect headlines and market levels for the Trends tab. The worker runs refresh() every
NEWS_MINUTES in a background thread, so a slow news site never delays portfolio tracking.

Each run: the general business feeds, one Google News search per theme, Google News for the
holdings that were checked longest ago (each at most once an hour), and the market levels.
A source that fails is skipped and tried again next run."""
import time

from t212tracker.domain import trends
from t212tracker.domain.instruments import symbol
from t212tracker.infrastructure import news_feeds as feeds
from t212tracker.infrastructure import news_store as store

HOLDINGS_PER_RUN = 12      # Google News searches for holdings per run
HOLDING_EVERY = 3600       # search each holding at most this often (seconds)
THEME_EVERY = 30 * 60      # search each theme at most this often; feeds and market levels refresh every run
PAUSE = 2.0                # seconds between Google News requests, to be polite


def _holdings(c):
    """symbol -> (search name, mention regex) for every active user's holdings that have news of their own."""
    out = {}
    for ticker, t212_name in store.holdings_to_watch(c):
        sym = symbol(ticker)
        name = trends.search_name(sym, t212_name)
        if name and sym not in out:
            out[sym] = (name, trends.mention_pattern(sym, name))
    return out


def _store_items(c, items, now, holdings, theme=None, holding=None):
    for it in items:
        themes = trends.themes_of(it["title"])
        if theme and theme not in themes:
            themes.append(theme)  # found by this theme's search
        syms = {s for s, (_, pat) in holdings.items() if pat and pat.search(it["title"])}
        if holding:
            syms.add(holding)  # found by this holding's search
        store.save(c, it, now, themes, trends.tone(it["title"]), sorted(syms))


def _rate_limited(e):
    return getattr(getattr(e, "response", None), "status_code", None) == 429


def _run(c, key, now, job, limited=None):
    """Run one fetch. A failure is recorded and skipped; a 429 sets limited["hit"] so the caller backs off."""
    try:
        job()
        store.mark(c, key, now, True)
        return None
    except Exception as e:  # one broken feed must not stop the others
        store.mark(c, key, now, False, f"{type(e).__name__}: {e}")
        if limited is not None and _rate_limited(e):
            limited["hit"] = True
        return f"{key}: {type(e).__name__}"
    finally:
        c.commit()


def refresh(c, now=None, fetch_feed=feeds.fetch_feed, fetch_quote=feeds.fetch_quote, sleep=time.sleep):
    """One collection run. Returns the list of sources that failed (empty when all worked)."""
    now = now or int(time.time())
    store.init_schema(c)
    if not store.start_run(c, now):
        return ["another news run is in progress"]
    try:
        return _collect(c, now, fetch_feed, fetch_quote, sleep)
    finally:
        store.end_run(c, now)


def _collect(c, now, fetch_feed, fetch_quote, sleep):
    holdings = _holdings(c)
    failed = []
    google = {"hit": False}  # Google News said "too many requests": leave it alone for the rest of this run

    def search(key, url, **kw):
        if google["hit"]:
            return f"{key}: skipped after Google rate limit"
        err = _run(c, key, now, lambda: _store_items(c, fetch_feed(url, "Google News"), now, holdings, **kw), google)
        sleep(PAUSE)
        return err

    for key, url, source in feeds.GENERAL_FEEDS:
        failed.append(_run(c, "feed:" + key, now,
                           lambda: _store_items(c, fetch_feed(url, source), now, holdings)))

    for theme in trends.THEMES:
        if now - store.last_fetch(c, "theme:" + theme["key"]) < THEME_EVERY:
            continue
        failed.append(search("theme:" + theme["key"], feeds.google_news_url(theme["query"]), theme=theme["key"]))

    due = sorted((store.last_fetch(c, "holding:" + s), s) for s in holdings)
    for last, sym in due[:HOLDINGS_PER_RUN]:
        if now - last < HOLDING_EVERY:
            continue
        name = holdings[sym][0]
        failed.append(search("holding:" + sym, feeds.google_news_url(f'"{name}" stock', days=3), holding=sym))

    for sym, _label, _kind in trends.MARKETS:
        def job(sym=sym):
            price, change, when = fetch_quote(sym)
            store.save_quote(c, sym, price, change, when or now)
        failed.append(_run(c, "quote:" + sym, now, job))

    store.prune(c, now)
    c.commit()
    return [f for f in failed if f]
