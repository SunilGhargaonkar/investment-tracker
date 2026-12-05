"""Demo users: made-up holdings priced from another user's tracking. Offline, temp DB only."""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from t212tracker.application import demo  # noqa: E402
from t212tracker.infrastructure import persistence as store  # noqa: E402
from t212tracker.presentation import dashboard  # noqa: E402

NOW = int(time.time())
# a made-up source user's holdings: (account, ticker, qty, price at start, avg)
SOURCE = [("ISA", "AAPL_US_EQ", 4.0, 200.0, 180.0), ("INVEST", "AAPL_US_EQ", 2.5, 200.0, 190.0),
          ("ISA", "NVDA_US_EQ", 12.0, 150.0, 120.0), ("INVEST", "IPOE_US_EQ", 50.0, 12.0, 8.0),
          ("INVEST", "AIR_US_EQ", 3.0, 100.0, 90.0), ("ISA", "PLTR_US_EQ", 20.0, 170.0, 150.0),
          ("INVEST", "XYZ_US_EQ", 7.0, 40.0, 41.0)]


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.c = store.connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        store.migrate(self.c)
        self.src = store.create_user(self.c, "owner_1")
        for step in range(0, 3 * 86400 + 1, 300):   # 3 days of polls every 5 minutes, prices rising 1% a day
            self.poll(NOW - 3 * 86400 + step, 1 + step / 86400 / 100)
        self.c.commit()

    def poll(self, ts, k):
        for acct, ticker, qty, price, avg in SOURCE:
            self.c.execute("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl, avg) VALUES (?,?,?,?,?,?,?,?)",
                           (self.src, ts, acct, ticker, qty, round(price * k, 4), 999.0, avg))

    def test_demo_holds_its_own_quantities_at_the_source_prices(self):
        uid, holdings = demo.create(self.c, "demo_user", self.src)
        self.assertEqual({(s, a) for s, a, _ in holdings},
                         {("AAPL", "ISA"), ("NVDA", "ISA"), ("PLTR", "ISA"), ("SOFI", "INVEST"),
                          ("AIR", "INVEST")})  # not XYZ: it is not a demo stock
        rows = self.c.execute("SELECT ticker, qty, avg, ppl FROM snaps WHERE user_id=?", (uid,)).fetchall()
        source_qty = {q for _, _, q, _, _ in SOURCE}
        self.assertFalse({q for _, q, _, _ in rows} & source_qty)         # nothing copied from the owner's sizes
        self.assertNotIn(999.0, {p for *_, p in rows})                    # nor their profit/loss
        last = self.c.execute("SELECT price FROM snaps WHERE user_id=? AND ticker='NVDA_US_EQ'"
                              " ORDER BY ts DESC LIMIT 1", (uid,)).fetchone()[0]
        self.assertAlmostEqual(last, 150 * 1.03, places=2)                 # today: the source's price
        first = self.c.execute("SELECT price FROM snaps WHERE user_id=? AND ticker='NVDA_US_EQ'"
                               " ORDER BY ts LIMIT 1", (uid,)).fetchone()[0]
        self.assertAlmostEqual(first, 150 * 1.03 * (1 / 1.03) ** demo.SWING, places=2)  # past moves exaggerated
        # every account's newest snapshot holds all of its demo holdings
        page = dashboard.render_page(self.c, uid, NOW)
        for name in ("Apple", "NVIDIA", "SoFi Technologies", "AAR Corp", "Palantir"):
            self.assertIn(name, page)
        self.assertNotIn("XYZ", page)
        self.assertIn("Demo account.", page)
        self.assertNotIn("Demo account.", dashboard.render_page(self.c, self.src, NOW))  # real users: no banner

    def test_history_is_thinned_and_updates_follow_new_polls(self):
        uid, _ = demo.create(self.c, "demo_user", self.src)
        times = [t for (t,) in self.c.execute("SELECT DISTINCT ts FROM snaps WHERE user_id=? ORDER BY ts", (uid,))]
        self.assertLess(len(times), 3 * 86400 / 300)                       # fewer than the source's polls
        self.assertEqual(demo.update(self.c), [])                          # nothing new yet
        self.poll(NOW + 60, 1.05)
        self.assertEqual(demo.update(self.c), [uid])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM snaps WHERE user_id=? AND ts=?",
                                        (uid, NOW + 60)).fetchone()[0], 5)

    def test_totals_land_on_the_wanted_figures_today(self):
        uid, _ = demo.create(self.c, "demo_user", self.src, invested=32500, profit=58493)
        rows = dashboard.load(self.c, uid, NOW)
        profit = sum(r["ppl"] for r in rows)
        invested = sum(r["invested"] for r in rows)
        self.assertAlmostEqual(profit, 58493, delta=5)
        self.assertAlmostEqual(invested, 32500, delta=5)
        self.assertTrue(any(r["ppl"] < 0 for r in rows) or len(rows) < 6)  # losers too, when there are enough stocks
        with self.assertRaises(ValueError):
            demo.create(self.c, "demo_two", self.src, invested=1000, profit=500000)  # +50000% is not credible

    def test_replace_rebuilds_a_demo_but_never_a_real_user(self):
        uid, _ = demo.create(self.c, "demo_user", self.src, invested=1000, profit=1500)
        hash_before = self.c.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()
        uid2, _ = demo.create(self.c, "demo_user", self.src, invested=32500, profit=58493, replace=True)
        self.assertEqual(uid2, uid)
        self.assertEqual(self.c.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone(), hash_before)
        self.assertAlmostEqual(sum(r["ppl"] for r in dashboard.load(self.c, uid, NOW)), 58493, delta=5)
        with self.assertRaises(ValueError):
            demo.create(self.c, "owner_1", self.src, replace=True)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM snaps WHERE user_id=?", (self.src,)).fetchone()[0],
                         len(SOURCE) * (3 * 86400 // 300 + 1))

    def test_news_covers_demo_holdings(self):
        from t212tracker.infrastructure import news_store
        demo.create(self.c, "demo_user", self.src)
        self.assertIn("PLTR_US_EQ", {t for t, _ in news_store.holdings_to_watch(self.c)})

    def test_delete_removes_demo_holdings(self):
        uid, _ = demo.create(self.c, "demo_user", self.src)
        store.delete_user(self.c, uid)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM demo_positions").fetchone()[0], 0)
        self.assertEqual(demo.update(self.c), [])


if __name__ == "__main__":
    unittest.main()
