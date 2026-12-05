"""Trends tab: feed parsing, headline themes and tone, news collection and the rendered tab.
Offline: network calls are replaced with fakes, temp DB only."""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from t212tracker.application import news  # noqa: E402
from t212tracker.domain import trends  # noqa: E402
from t212tracker.infrastructure import news_feeds as feeds  # noqa: E402
from t212tracker.infrastructure import news_store  # noqa: E402
from t212tracker.infrastructure import persistence as store  # noqa: E402
from t212tracker.presentation import dashboard  # noqa: E402

NOW = int(time.time())

GOOGLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>x</title>
<item><title>Nvidia shares tumble 10% after CEO grilled at Congress hearing - Reuters</title>
<link>https://news.google.com/rss/articles/abc</link><pubDate>Fri, 04 Dec 2026 15:00:00 GMT</pubDate>
<source url="https://www.reuters.com">Reuters</source></item>
<item><title>Bad link item</title><link>javascript:alert(1)</link></item>
<item><title>Oil jumps as missile strikes raise fears of wider war &amp; sanctions</title>
<link>https://example.com/oil</link><pubDate>Fri, 04 Dec 2026 12:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Fed holds interest rates steady</title><link href="https://fed.example/1"/>
<updated>2026-12-04T19:00:00Z</updated></entry></feed>"""


class ParseTests(unittest.TestCase):
    def test_rss_items_drop_source_suffix_and_bad_links(self):
        items = feeds.parse_feed(GOOGLE_RSS, "Google News")
        self.assertEqual([i["title"] for i in items],
                         ["Nvidia shares tumble 10% after CEO grilled at Congress hearing",
                          "Oil jumps as missile strikes raise fears of wider war & sanctions"])
        self.assertEqual(items[0]["source"], "Reuters")
        self.assertEqual(items[1]["source"], "Google News")
        self.assertIsInstance(items[0]["ts"], int)

    def test_atom_entries(self):
        (item,) = feeds.parse_feed(ATOM, "Federal Reserve")
        self.assertEqual((item["title"], item["url"], item["source"]),
                         ("Fed holds interest rates steady", "https://fed.example/1", "Federal Reserve"))


class RuleTests(unittest.TestCase):
    def test_themes(self):
        self.assertIn("war", trends.themes_of("Oil jumps as missile strikes raise fears of wider war"))
        self.assertIn("energy", trends.themes_of("Oil jumps as missile strikes raise fears of wider war"))
        self.assertIn("regulation", trends.themes_of("Nvidia CEO grilled at Congress hearing"))
        self.assertIn("rates", trends.themes_of("Fed signals rate cuts next year"))
        self.assertNotIn("war", trends.themes_of("Opendoor warrants expire worthless"))

    def test_tone(self):
        self.assertEqual(trends.tone("Nvidia shares tumble 10% after hearing"), -1)
        self.assertEqual(trends.tone("Palantir soars to record high"), 1)
        self.assertEqual(trends.tone("Apple holds annual meeting"), 0)

    def test_mentions_use_names_not_common_word_symbols(self):
        air = trends.mention_pattern("AIR", trends.search_name("AIR", "AAR"))
        self.assertTrue(air.search("AAR Corp wins Navy contract"))
        self.assertFalse(air.search("Air travel demand slows"))
        nvda = trends.mention_pattern("NVDA", trends.search_name("NVDA", "Nvidia"))
        self.assertTrue(nvda.search("NVDA falls premarket"))
        self.assertTrue(nvda.search("Why NVIDIA stock fell today"))

    def test_search_name_skips_funds_and_warrants(self):
        self.assertIsNone(trends.search_name("VUAGl", "Vanguard S&P 500 (Acc)"))
        self.assertIsNone(trends.search_name("OPENL", "Opendoor Technologies - Series A Warrant"))
        self.assertEqual(trends.search_name("ANT", "Anthropic"), "Anthropic")
        self.assertEqual(trends.search_name("XYZ", "Example Corp (Class A)"), "Example Corp")

    def test_junk_and_source_quality(self):
        self.assertTrue(trends.is_junk("Apple Tokenized Stock (Robinhood) price today, AAPL to USD live price"))
        self.assertTrue(trends.is_junk("Advanced Micro Devices, Inc. (AMD) Stock Forecasts"))
        self.assertFalse(trends.is_junk("Nvidia CEO told House lawmakers he couldn't recall key details"))
        self.assertEqual(trends.quality("Reuters", "Fed holds rates"), 0)
        self.assertEqual(trends.quality("Kalkine Media", "Duolingo faces securities suit"), 1)
        self.assertEqual(trends.quality("The Motley Fool", "Should You Buy Nvidia Stock Now?"), 2)

    def test_mood(self):
        self.assertEqual(trends.mood({"^GSPC": (1, -1.8), "^VIX": (28, 20)})[0], "Risk-off: fearful")
        self.assertEqual(trends.mood({"^GSPC": (1, 1.1), "^VIX": (14, -6)})[0], "Risk-on: confident")
        self.assertEqual(trends.mood({"^GSPC": (1, 0.1)})[0], "Calm")
        self.assertIsNone(trends.mood({}))


class CollectAndRenderTests(unittest.TestCase):
    def setUp(self):
        self.c = store.connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        store.migrate(self.c)
        self.uid = store.create_user(self.c, "trend_user")
        for ticker, name, price in (("NVDA_US_EQ", "Nvidia", 90.0), ("AIR_US_EQ", "AAR", 113.0),
                                    ("VUAGl_EQ", "Vanguard S&P 500 (Acc)", 109.0)):
            self.c.execute("INSERT INTO positions_latest(user_id, account, ts, ticker, name, qty, price)"
                           " VALUES (?,?,?,?,?,?,?)", (self.uid, "INVEST", NOW, ticker, name, 1, price))
            for t, p in ((NOW - 2 * 86400, price / 0.9 if ticker.startswith("NVDA") else price), (NOW - 60, price)):
                self.c.execute("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl, avg)"
                               " VALUES (?,?,?,?,?,?,?,?)", (self.uid, t, "INVEST", ticker, 1, p, 0, p))
        self.c.commit()
        self.fetched = []

    def fake_feed(self, url, source):
        self.fetched.append(url)
        if "fed" in url:
            raise ConnectionError("down")
        return feeds.parse_feed(GOOGLE_RSS, source)

    def refresh(self, now=NOW):
        return news.refresh(self.c, now, fetch_feed=self.fake_feed,
                            fetch_quote=lambda s: (5000.0, -1.5 if s == "^GSPC" else 2.0, now), sleep=lambda _: None)

    def test_refresh_stores_each_story_once_links_holdings_and_survives_failures(self):
        failed = self.refresh()
        self.assertEqual(failed, ["feed:fed: ConnectionError"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM news").fetchone()[0], 2)  # same 2 stories everywhere
        linked = news_store.for_symbols(self.c, ["NVDA", "AIR"], NOW - 30 * 86400)
        self.assertEqual(len(linked["NVDA"]), 2)   # mentioned by name, and found by its own search
        self.assertEqual(len(linked["AIR"]), 2)    # found by its own search only
        searched = [u for u in self.fetched if "when%3A3d" in u]
        self.assertEqual(len(searched), 2)          # NVDA and AIR; the index fund has no news search
        themes = self.c.execute("SELECT themes FROM news WHERE title LIKE 'Oil%'").fetchone()[0].split(",")
        self.assertTrue({"war", "energy"} <= set(themes))
        self.assertEqual(len(news_store.quotes(self.c)), len(trends.MARKETS))

        self.fetched.clear()
        self.refresh(NOW + 600)                     # holdings were searched 10 minutes ago: not again yet
        self.assertFalse([u for u in self.fetched if "when%3A3d" in u])

    def test_only_one_run_at_a_time(self):
        news_store.init_schema(self.c)
        self.assertTrue(news_store.start_run(self.c, NOW))
        self.assertEqual(self.refresh(), ["another news run is in progress"])
        self.assertEqual(self.fetched, [])
        news_store.end_run(self.c, NOW)
        self.assertEqual(self.refresh(), ["feed:fed: ConnectionError"])
        # a run that died without finishing does not block forever
        news_store.start_run(self.c, NOW)
        self.assertTrue(news_store.start_run(self.c, NOW + 16 * 60))

    def test_google_rate_limit_stops_further_google_requests_this_run(self):
        import requests
        resp = requests.Response()
        resp.status_code = 429

        def limited(url, source):
            self.fetched.append(url)
            if "news.google.com" in url:
                raise requests.HTTPError("429", response=resp)
            return feeds.parse_feed(GOOGLE_RSS, source)

        failed = news.refresh(self.c, NOW, fetch_feed=limited, fetch_quote=lambda s: (1.0, 0.0, NOW),
                              sleep=lambda _: None)
        self.assertEqual(len([u for u in self.fetched if "news.google.com" in u]), 1)
        self.assertTrue(any("skipped after Google rate limit" in f for f in failed))

    def test_same_story_saved_twice_is_stored_once(self):
        news_store.init_schema(self.c)
        item = {"title": "Fed holds rates", "url": "https://a.example/1", "source": "Reuters", "ts": NOW}
        other = dict(item, url="https://b.example/2")
        self.assertEqual(news_store.save(self.c, item, NOW, ["rates"]), "https://a.example/1")
        self.assertEqual(news_store.save(self.c, other, NOW, ["markets"], symbols=["NVDA"]), "https://a.example/1")
        self.assertEqual(self.c.execute("SELECT COUNT(*), themes FROM news").fetchone(), (1, "markets,rates"))

    def test_trends_tab_renders_escaped_headlines_and_exposure(self):
        self.refresh()
        self.c.execute("UPDATE news SET title='<script>x</script> Nvidia falls', ts=? WHERE title LIKE 'Nvidia%'", (NOW,))
        self.c.execute("UPDATE news SET ts=? WHERE title LIKE 'Oil%'", (NOW - 3600,))
        self.c.commit()
        page = dashboard.render_page(self.c, self.uid, NOW)
        panel = page[page.index('id="panel-trends"'):]
        self.assertIn("Risk-off: fearful", panel)
        self.assertIn("Your holdings in the news", panel)
        self.assertIn("&lt;script&gt;x&lt;/script&gt; Nvidia falls", panel)
        self.assertNotIn("<script>x</script>", page)
        self.assertIn('rel="noopener noreferrer"', panel)
        self.assertIn("Big move", panel)            # NVDA down 10% in 24h
        self.assertIn("War &amp; geopolitics", panel)
        self.assertIn("Your holdings exposed:</strong> AAR Corp", panel)

    def test_tab_without_news_explains_how_to_fill_it(self):
        page = dashboard.render_page(self.c, self.uid, NOW)
        self.assertIn("No market news collected yet", page)
        self.assertIn('id="tab-trends"', page)


if __name__ == "__main__":
    unittest.main()
