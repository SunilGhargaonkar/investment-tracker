"""ICICI Direct: holdings mapping, market hours, the encrypted daily session, polling with the
session expired, the rupee dashboard tab and the Settings login flow. Offline: ICICI is mocked."""
import calendar
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# same set-up as test_users: web.py reads these on import (whichever test module imports it first)
os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "web.db"))
os.environ.setdefault("SECRET_KEY", "test-secret-key-" + "x" * 32)
os.environ.setdefault("T212_MASTER_KEY", __import__(
    "t212tracker.infrastructure.crypto", fromlist=["x"]).generate_key())

from t212tracker.application import tracking  # noqa: E402
from t212tracker.domain import icici  # noqa: E402
from t212tracker.infrastructure import icici as icici_api  # noqa: E402
from t212tracker.infrastructure import persistence as store  # noqa: E402
from t212tracker.presentation import dashboard, worker  # noqa: E402

with open(os.path.join(os.path.dirname(HERE), "fixtures", "icici_holdings.json"), encoding="utf-8") as f:
    RAW = json.load(f)["Success"]


def ist(y, mo, d, h, mi):
    """Unix time of a wall-clock time in India (UTC+5:30)."""
    return calendar.timegm((y, mo, d, h, mi, 0)) - (5 * 3600 + 30 * 60)


OPEN = ist(2026, 12, 7, 10, 0)  # a Monday, mid-morning in Mumbai
PASSWORD = "correct horse battery"


class ParseTests(unittest.TestCase):
    def test_holdings_map_to_the_position_shape_in_rupees(self):
        parsed = icici.parse_holdings(RAW)
        self.assertEqual([p["ticker"] for p in parsed], ["ICIBAN_NSE_EQ", "INFTEC_NSE_EQ"])  # zero quantity dropped
        p = parsed[0]
        self.assertEqual((p["qty"], p["price"], p["avg"], p["ccy"]), (10, 1250.0, 900.5, "INR"))
        self.assertAlmostEqual(p["value"], 12500.0)
        self.assertAlmostEqual(p["cost"], 9005.0)
        self.assertAlmostEqual(p["ppl"], 3495.0)
        self.assertAlmostEqual(parsed[1]["ppl"], 4 * (1650.25 - 1800))

    def test_missing_average_price_keeps_the_row_without_profit(self):
        p = icici.parse_holding({"stock_code": "X", "quantity": "2", "current_market_price": "5"})
        self.assertIsNone(p["avg"])
        self.assertEqual(p["ppl"], 0.0)

    def test_summary_totals(self):
        inv = icici.summary_from(icici.parse_holdings(RAW))["investments"]
        self.assertAlmostEqual(inv["totalCost"], 9005 + 7200)
        self.assertAlmostEqual(inv["currentValue"], 12500 + 6601)
        self.assertAlmostEqual(inv["unrealizedProfitLoss"], inv["currentValue"] - inv["totalCost"])

    def test_market_hours_in_india(self):
        self.assertFalse(icici.market_open(ist(2026, 12, 7, 9, 14)))
        self.assertTrue(icici.market_open(ist(2026, 12, 7, 9, 15)))
        self.assertTrue(icici.market_open(ist(2026, 12, 7, 16, 0)))
        self.assertFalse(icici.market_open(ist(2026, 12, 7, 16, 1)))
        self.assertFalse(icici.market_open(ist(2026, 12, 5, 11, 0)))  # Saturday


class PollTests(unittest.TestCase):
    def setUp(self):
        self.c = worker.init_db(os.path.join(tempfile.mkdtemp(), "i.db"))
        self.uid = store.create_user(self.c, "icici_1")
        store.save_credentials(self.c, self.uid, "ICICI", "app-key-0001", "secret-0001")
        store.save_ntfy_topic(self.c, self.uid, "icicitopic12345")

    def poll(self, now, holdings=RAW, error=None):
        kw = {"side_effect": error} if error else {"return_value": holdings}
        with mock.patch.object(icici_api, "fetch_holdings", **kw) as fetch, \
             mock.patch("t212tracker.application.tracking.notify") as notify:
            tracking.poll_user(self.c, self.uid, now)
        return fetch, notify

    def test_session_is_stored_encrypted(self):
        store.save_session(self.c, self.uid, "ICICI", "day-token-123", now=OPEN)
        raw = self.c.execute("SELECT token_enc FROM broker_sessions").fetchone()[0]
        self.assertNotIn("day-token-123", raw)
        self.assertEqual(store.load_session(self.c, self.uid, "ICICI"), ("day-token-123", OPEN))
        store.delete_credentials(self.c, self.uid, "ICICI")  # removing the account drops the session too
        self.assertIsNone(store.load_session(self.c, self.uid, "ICICI"))

    def test_poll_records_rupee_snapshots_and_summary(self):
        store.save_session(self.c, self.uid, "ICICI", "day-token-123")
        fetch, _ = self.poll(OPEN)
        self.assertEqual(fetch.call_args.args[:3], ("app-key-0001", "secret-0001", "day-token-123"))
        snaps = self.c.execute("SELECT account, ticker, ppl FROM snaps ORDER BY ticker").fetchall()
        self.assertEqual(snaps[0][:2], ("ICICI", "ICIBAN_NSE_EQ"))
        self.assertAlmostEqual(snaps[0][2], 3495.0)
        cur, value = self.c.execute("SELECT currency, value FROM account_summary").fetchone()
        self.assertEqual(cur, "INR")
        self.assertAlmostEqual(value, 12500 + 6601)

    def test_digest_lines_are_in_rupees(self):
        lines = tracking.account_digest("ICICI", [("ICIBAN", 1250, (1.0, 50.0, 1), None, 0)])
        self.assertIn("ICICI last hour: +₹50.00", lines)

    def test_outside_market_hours_recent_data_is_not_polled_again(self):
        store.save_session(self.c, self.uid, "ICICI", "day-token-123")
        self.poll(ist(2026, 12, 7, 15, 50))  # last poll of the trading day
        evening = ist(2026, 12, 7, 17, 0)
        fetch, _ = self.poll(evening)
        self.assertFalse(fetch.called)
        fetch, _ = self.poll(evening + 7 * 3600)  # data older than 6 hours: one refresh
        self.assertTrue(fetch.called)

    def test_expired_session_pushes_once_a_day_and_does_not_crash(self):
        store.save_session(self.c, self.uid, "ICICI", "old-token-999")
        err = icici_api.SessionExpired("Session key is expired.")
        _, first = self.poll(OPEN, error=err)
        _, second = self.poll(OPEN + 60, error=err)
        self.assertEqual(first.call_count, 1)
        self.assertIn("Log in to ICICI", first.call_args.args[0])
        self.assertFalse(second.called)
        _, next_day = self.poll(OPEN + 86400, error=err)  # the hourly update is due too
        titles = [call.args[0] for call in next_day.call_args_list]
        self.assertEqual(titles.count("Log in to ICICI"), 1)

    def test_no_session_yet_counts_as_expired(self):
        fetch, notify = self.poll(OPEN)
        self.assertFalse(fetch.called)
        self.assertEqual(notify.call_count, 1)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.c = worker.init_db(os.path.join(tempfile.mkdtemp(), "d.db"))
        self.uid = store.create_user(self.c, "dash_1")

    def snap(self, acct, ticker, qty, price, ppl, ts=OPEN):
        self.c.execute("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl, avg) VALUES (?,?,?,?,?,?,?,?)",
                       (self.uid, ts, acct, ticker, qty, price, ppl, None))
        self.c.commit()

    def test_rupees_get_their_own_tab_and_stay_out_of_the_pound_totals(self):
        self.snap("ISA", "VUAGl_EQ", 1, 100.0, 10.0)
        self.snap("ICICI", "ICIBAN_NSE_EQ", 10, 1250.0, 3495.0)
        html = dashboard.render_page(self.c, self.uid, now=OPEN + 60)
        self.assertIn('id="tab-india"', html)
        self.assertIn("▲ +£10.00", html)       # pound hero: ISA only
        self.assertIn("▲ +₹3,495.00", html)    # rupee hero
        self.assertIn("₹1,250.00", html)       # price in rupees
        self.assertNotIn("£3,5", html)         # rupees never summed into pounds

    def test_pound_only_users_see_no_india_tab(self):
        self.snap("ISA", "VUAGl_EQ", 1, 100.0, 10.0)
        self.assertNotIn("tab-india", dashboard.render_page(self.c, self.uid, now=OPEN + 60))

    def test_icici_only_user_gets_the_rupee_tab_alone(self):
        self.snap("ICICI", "ICIBAN_NSE_EQ", 10, 1250.0, 3495.0)
        html = dashboard.render_page(self.c, self.uid, now=OPEN + 60)
        self.assertIn('id="panel-india"', html)
        self.assertNotIn('id="tab-overview"', html)


class WebLoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from t212tracker.presentation import web
        cls.web = web
        web.app.config["TESTING"] = True
        c = store.connect(web.DB)
        cls.uid = store.create_user(c, "icici_web", PASSWORD)
        store.save_credentials(c, cls.uid, "ICICI", "app-key-web1", "secret-web1")
        c.close()

    def setUp(self):
        c = store.connect(self.web.DB)
        store.clear_session(c, self.uid, "ICICI")
        c.close()
        self.client = self.web.app.test_client()
        with self.client.session_transaction() as s:
            s["csrf"] = "token-1"
        self.client.post("/login", data={"username": "icici_web", "password": PASSWORD, "csrf": "token-1"})
        with self.client.session_transaction() as s:
            s["csrf"] = "token-1"

    def saved(self):
        c = store.connect(self.web.DB)
        try:
            return store.load_session(c, self.uid, "ICICI")
        finally:
            c.close()

    def test_settings_shows_the_icici_card(self):
        html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Log in to ICICI", html)
        self.assertIn("/icici/callback", html)

    def test_login_button_redirects_to_icici_and_callback_saves_the_token(self):
        r = self.client.post("/settings", data={"csrf": "token-1", "action": "icici_login"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].startswith("https://api.icicidirect.com/apiuser/login?api_key=app-key-web1"))
        with mock.patch.object(icici_api, "check_session") as check:
            r = self.client.get("/icici/callback?apisession=48291573")
        check.assert_called_once_with("app-key-web1", "48291573")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.saved()[0], "48291573")

    def test_callback_without_starting_the_login_is_refused(self):
        with mock.patch.object(icici_api, "check_session"):
            self.client.get("/icici/callback?apisession=48291573")
        self.assertIsNone(self.saved())

    def test_cross_site_post_becomes_a_get(self):
        r = self.web.app.test_client().post("/icici/callback", data={"apisession": "48291573"})
        self.assertEqual(r.status_code, 303)
        self.assertIn("/icici/callback?apisession=48291573", r.headers["Location"])

    def test_rejected_token_is_not_saved(self):
        self.client.post("/settings", data={"csrf": "token-1", "action": "icici_login"})
        with mock.patch.object(icici_api, "check_session", side_effect=icici_api.SessionExpired("bad")):
            self.client.get("/icici/callback?apisession=48291573")
        self.assertIsNone(self.saved())

    def test_pasted_token_is_saved(self):
        with mock.patch.object(icici_api, "check_session"):
            self.client.post("/settings", data={"csrf": "token-1", "action": "icici_token", "token": "77712345"})
        self.assertEqual(self.saved()[0], "77712345")

    def test_login_redirect_is_allowed_by_the_content_security_policy(self):
        csp = self.client.get("/settings").headers["Content-Security-Policy"]
        self.assertIn("form-action 'self' https://api.icicidirect.com", csp)


class ClientTests(unittest.TestCase):
    """The HTTP client against canned Breeze responses."""

    def resp(self, body, status=200):
        r = mock.Mock(status_code=status)
        r.json.return_value = body
        return r

    def setUp(self):
        icici_api._sessions.clear()

    def test_signed_holdings_call(self):
        calls = [self.resp({"Success": {"session_token": "dXNlcjprZXk="}, "Status": 200, "Error": None}),
                 self.resp({"Success": RAW, "Status": 200, "Error": None})]
        with mock.patch.object(icici_api.requests, "get", side_effect=calls) as get:
            rows = icici_api.fetch_holdings("app", "sec", "tok")
        self.assertEqual(len(rows), 3)
        headers = get.call_args.kwargs["headers"]
        self.assertEqual(headers["X-SessionToken"], "dXNlcjprZXk=")
        self.assertTrue(headers["X-Checksum"].startswith("token "))
        self.assertEqual(get.call_args.kwargs["timeout"], icici_api.TIMEOUT)
        self.assertEqual(json.loads(get.call_args.kwargs["data"]), {"exchange_code": "NSE"})

    def test_invalid_session_raises_session_expired(self):
        with mock.patch.object(icici_api.requests, "get",
                               return_value=self.resp({"Success": None, "Status": 500, "Error": "Invalid session."})):
            with self.assertRaises(icici_api.SessionExpired):
                icici_api.fetch_holdings("app", "sec", "tok")

    def test_no_holdings_is_an_empty_list(self):
        calls = [self.resp({"Success": {"session_token": "dXNlcjprZXk="}, "Status": 200, "Error": None}),
                 self.resp({"Success": None, "Status": 500, "Error": "No Data Found"})]
        with mock.patch.object(icici_api.requests, "get", side_effect=calls):
            self.assertEqual(icici_api.fetch_holdings("app", "sec", "tok"), [])


if __name__ == "__main__":
    unittest.main()
