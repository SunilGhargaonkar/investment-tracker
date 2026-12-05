"""Predict tab: the call rules on made-up price series, and the rendered tab. Offline, temp DB only."""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from t212tracker.domain import predict  # noqa: E402
from t212tracker.infrastructure import persistence as store  # noqa: E402
from t212tracker.presentation import dashboard  # noqa: E402

UP = [100 * 1.004 ** i for i in range(80)]      # steady climb, about +37% over 80 days
DOWN = [100 * 0.995 ** i for i in range(80)]    # steady fall


def call(closes, **kw):
    h = {"sym": "XYZ", "weight": 0.05, "gain": 0.2, "closes": closes, "tones": [], "themes": []}
    h.update(kw)
    return predict.assess(h)


class RuleTests(unittest.TestCase):
    def test_uptrend_with_good_news_is_an_add_with_a_reason(self):
        c = call([100 * 1.008 ** i for i in range(80)], tones=[1, 1, 1, 0])
        self.assertEqual(c["action"], predict.ADD)
        self.assertIn("Uptrend", c["reason"])
        self.assertTrue(c["reason"].endswith("."))
        self.assertEqual(c["confidence"], "High")

    def test_downtrend_with_bad_news_and_deep_loss_is_a_sell(self):
        c = call(DOWN, gain=-0.4, tones=[-1, -1, -1])
        self.assertEqual(c["action"], predict.SELL)
        self.assertIn("Downtrend", c["reason"])

    def test_falling_price_alone_is_a_hold_not_a_sell(self):
        c = call([100 * 0.99 ** i for i in range(80)])
        self.assertEqual(c["action"], predict.HOLD)
        self.assertIn("no bad news", c["reason"])

    def test_no_profit_taking_call_before_the_trend_is_known(self):
        self.assertEqual(call(DOWN[:6], gain=3.0)["action"], predict.HOLD)

    def test_concentration_overrides_a_good_story(self):
        c = call(UP, weight=0.25, tones=[1, 1, 1])
        self.assertEqual(c["action"], predict.HOLD)        # strong: not sold, but not added to either
        self.assertIn("25% of your portfolio", c["reason"])
        self.assertEqual(call(DOWN, weight=0.25)["action"], predict.TRIM)

    def test_big_winner_losing_momentum_is_trimmed(self):
        c = call(DOWN, gain=3.0)
        self.assertEqual(c["action"], predict.TRIM)
        self.assertIn("bank part of the gain", c["reason"])

    def test_index_fund_is_never_sold(self):
        c = call(DOWN, sym="VUAGl", fund=True, gain=-0.4, tones=[-1, -1, -1])
        self.assertIn(c["action"], (predict.HOLD, predict.ADD))

    def test_no_firm_call_without_enough_history(self):
        c = call(UP[:10], tones=[1, 1, 1])
        self.assertEqual((c["action"], c["confidence"]), (predict.HOLD, "Low"))

    def test_chasing_a_spike_is_discouraged(self):
        spike = UP[:-5] + [UP[-6] * f for f in (1.05, 1.1, 1.15, 1.2, 1.25)]
        self.assertTrue(any("don't chase" in t for _, t in call(spike)["signals"]))

    def test_theme_pressure_respects_who_benefits(self):
        stats = {"war": (20, -10)}
        self.assertEqual(predict.theme_pressure("AIR", stats)[0][1], 1)   # defence: war news helps
        self.assertEqual(predict.theme_pressure("UBER", stats)[0][1], -1)  # travel: war news hurts
        self.assertEqual(predict.theme_pressure("NFLX", stats), [])        # not exposed
        self.assertEqual(predict.theme_pressure("AIR", {"war": (3, -3)}), [])  # not hot enough
        self.assertEqual(predict.theme_pressure("VUAGl", {"markets": (300, -100)}), [])  # market-wide, not the stock

    def test_a_few_bad_headlines_among_many_do_not_count(self):
        signals = [t for _, t in call(UP, tones=[-1] * 10 + [0] * 50)["signals"]]
        self.assertFalse(any("news negative" in t for t in signals))


class PageTests(unittest.TestCase):
    def test_predict_tab_renders_a_call_and_reason_per_holding(self):
        c = store.connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        store.migrate(c)
        uid = store.create_user(c, "user_1")
        now = int(time.time())
        for d in range(60, -1, -1):
            ts = now - d * 86400
            for acct, ticker, qty, price, avg in (("ISA", "NVDA_US_EQ", 10, 100 * 1.01 ** (60 - d), 80),
                                                  ("INVEST", "UBER_US_EQ", 5, 90 * 0.99 ** (60 - d), 100)):
                c.execute("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl, avg)"
                          " VALUES (?,?,?,?,?,?,?,?)", (uid, ts, acct, ticker, qty, price, (price - avg) * qty * 0.74, avg))
        c.commit()
        page = dashboard.render_page(c, uid, now)
        self.assertIn('data-tab="predict"', page)
        self.assertIn("Analyst view", page)
        self.assertEqual(page.count('class="call"'), 2)
        self.assertEqual(page.count("<strong>Why:</strong>"), 2)
        self.assertIn("not financial advice", page)


if __name__ == "__main__":
    unittest.main()
