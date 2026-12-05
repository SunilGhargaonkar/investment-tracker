"""Multi-user app: encryption, migration from the single-user database, isolation between
users, login throttling and the web routes. Offline: temp databases, no Trading 212 calls."""
import os
import re
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# configure before the modules are imported: web.py opens DB_PATH on import
_TMP = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(_TMP, "web.db")
os.environ["SECRET_KEY"] = "test-secret-key-" + "x" * 32

from t212tracker.infrastructure import crypto as vault  # noqa: E402

os.environ["T212_MASTER_KEY"] = vault.generate_key()
vault._fernet = None

from t212tracker.infrastructure import persistence as store  # noqa: E402
from t212tracker.presentation import dashboard  # noqa: E402

PASSWORD = "correct horse battery"


def ts(day, hour, minute=0):
    return int(time.mktime(time.strptime(f"{day} {hour:02d}:{minute:02d}", "%Y-%m-%d %H:%M")))


class VaultTests(unittest.TestCase):
    def test_round_trip(self):
        token = vault.encrypt("secret-value")
        self.assertNotIn("secret-value", token)
        self.assertEqual(vault.decrypt(token), "secret-value")

    def test_wrong_key_is_reported(self):
        token = vault.encrypt("abc")
        other = vault.generate_key()
        old = vault._fernet
        try:
            vault._fernet = vault.Fernet(other.encode())
            with self.assertRaises(vault.VaultError):
                vault.decrypt(token)
        finally:
            vault._fernet = old


class PasswordTests(unittest.TestCase):
    def test_hash_verifies_and_is_salted(self):
        h1, h2 = store.hash_password(PASSWORD), store.hash_password(PASSWORD)
        self.assertNotEqual(h1, h2)
        self.assertTrue(store.verify_password(PASSWORD, h1))
        self.assertFalse(store.verify_password("wrong password!!", h1))
        self.assertFalse(store.verify_password(PASSWORD, "not-a-hash"))

    def test_username_rules(self):
        self.assertTrue(store.valid_username("alice_01"))
        self.assertFalse(store.valid_username("ab"))
        self.assertFalse(store.valid_username("Alice"))
        self.assertFalse(store.valid_username("login"))  # reserved: would clash with /login


class MigrationTests(unittest.TestCase):
    def test_single_user_database_is_upgraded_and_keeps_rows(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        old = sqlite3.connect(path)
        old.executescript("""
            CREATE TABLE snaps(ts INTEGER, account TEXT, ticker TEXT, qty REAL, price REAL, ppl REAL, avg REAL);
            CREATE TABLE alerts(ts INTEGER, account TEXT, ticker TEXT);
            CREATE TABLE account_summary(ts INTEGER, account TEXT, currency TEXT, cash REAL,
              invested REAL, value REAL, unrealised REAL);
            CREATE TABLE summary_snapshots(ts INTEGER, account TEXT, raw TEXT);
            CREATE TABLE positions_latest(account TEXT, ts INTEGER, ticker TEXT, name TEXT, ccy TEXT,
              qty REAL, price REAL, ppl REAL, value REAL, cost REAL, avg REAL, PRIMARY KEY(account, ticker));
            CREATE TABLE weight_alerts(day TEXT, account TEXT, ticker TEXT, PRIMARY KEY(day, account, ticker));
            INSERT INTO snaps VALUES (1700000000, 'ISA', 'AAPL_US_EQ', 2, 150, 10, 140);
            INSERT INTO weight_alerts VALUES ('2026-11-01', 'ISA', 'AAPL_US_EQ');
        """)
        old.commit()
        old.close()
        c = store.connect(path)
        store.migrate(c)
        self.assertEqual(c.execute("SELECT user_id FROM snaps").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM weight_alerts WHERE user_id=1").fetchone()[0], 1)
        # positions_latest now keys on user too, so two users can hold the same ticker
        c.execute("INSERT INTO positions_latest(user_id, account, ticker) VALUES (1,'ISA','X')")
        c.execute("INSERT INTO positions_latest(user_id, account, ticker) VALUES (2,'ISA','X')")
        c.commit()
        store.migrate(c)  # running it twice changes nothing
        self.assertEqual(c.execute("SELECT COUNT(*) FROM snaps").fetchone()[0], 1)


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.c = store.connect(os.path.join(tempfile.mkdtemp(), "iso.db"))
        store.migrate(self.c)
        self.alice = store.create_user(self.c, "alice_01", PASSWORD)
        self.bob = store.create_user(self.c, "bobby_02", PASSWORD)

    def snap(self, uid, t, ticker, qty, price, ppl):
        self.c.execute("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl, avg)"
                       " VALUES (?,?,?,?,?,?,?,?)", (uid, t, "ISA", ticker, qty, price, ppl, price))
        self.c.commit()

    def test_secrets_are_encrypted_at_rest(self):
        store.save_credentials(self.c, self.alice, "ISA", "KEY-PLAINTEXT-123", "SECRET-PLAINTEXT-456")
        store.save_ntfy_topic(self.c, self.alice, "topic-plaintext-789")
        raw = repr(self.c.execute("SELECT * FROM credentials").fetchall()) + \
            repr(self.c.execute("SELECT * FROM user_settings").fetchall())
        for secret in ("KEY-PLAINTEXT-123", "SECRET-PLAINTEXT-456", "topic-plaintext-789"):
            self.assertNotIn(secret, raw)
        self.assertEqual(store.load_credentials(self.c, self.alice)["ISA"], ("KEY-PLAINTEXT-123", "SECRET-PLAINTEXT-456"))
        self.assertEqual(store.load_ntfy_topic(self.c, self.alice), "topic-plaintext-789")

    def test_user_sees_only_own_holdings(self):
        self.snap(self.alice, ts("2026-11-10", 10), "AAPL_US_EQ", 1, 100, 1.0)
        self.snap(self.alice, ts("2026-11-10", 11), "AAPL_US_EQ", 1, 101, 2.0)
        self.snap(self.bob, ts("2026-11-10", 10), "MSFT_US_EQ", 1, 400, 5.0)
        mine = dashboard.load(self.c, self.bob, ts("2026-11-10", 12))
        self.assertEqual([h["sym"] for h in mine], ["MSFT"])
        self.assertIsNotNone(dashboard.render_page(self.c, self.alice, ts("2026-11-10", 12)))
        self.assertIsNone(dashboard.render_page(self.c, self.bob + 99, ts("2026-11-10", 12)))

    def test_same_ticker_for_two_users_does_not_mix(self):
        self.snap(self.alice, ts("2026-11-10", 10), "NVDA_US_EQ", 1, 100, 1.0)
        self.snap(self.alice, ts("2026-11-10", 11), "NVDA_US_EQ", 1, 100, 4.0)
        self.snap(self.bob, ts("2026-11-10", 10), "NVDA_US_EQ", 1, 100, -2.0)
        self.snap(self.bob, ts("2026-11-10", 11), "NVDA_US_EQ", 1, 100, -1.0)
        for uid in (self.alice, self.bob):
            dashboard.refresh_hourly(self.c, uid)  # the tracker does this after every poll
        a = dashboard.hourly_changes(self.c, self.alice, "2026-11-10")["2026-11-10"]
        b = dashboard.hourly_changes(self.c, self.bob, "2026-11-10")["2026-11-10"]
        self.assertAlmostEqual(a[("ISA", "NVDA")]["v"][11], 3.0)
        self.assertAlmostEqual(b[("ISA", "NVDA")]["v"][11], 1.0)

    def test_disabled_user_is_not_polled(self):
        store.save_credentials(self.c, self.bob, "ISA", "k" * 10, "s" * 10)
        self.assertIn(self.bob, store.active_user_ids(self.c))
        self.c.execute("UPDATE users SET is_disabled=1 WHERE id=?", (self.bob,))
        self.c.commit()
        self.assertNotIn(self.bob, store.active_user_ids(self.c))

    def test_login_is_throttled(self):
        for _ in range(store.LOGIN_MAX_FAILS * 2):
            self.assertIsNone(store.check_login(self.c, "alice_01", "wrong-password!", "10.0.0.1"))
        # locked: even the right password fails now
        self.assertIsNone(store.check_login(self.c, "alice_01", PASSWORD, "10.0.0.1"))
        self.assertIsNotNone(store.check_login(self.c, "alice_01", PASSWORD, "10.0.0.1", now=int(time.time()) + 3600))


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from t212tracker.presentation import web  # opens DB_PATH and migrates it on import
        cls.web = web
        web.app.config["TESTING"] = True
        c = store.connect(os.environ["DB_PATH"])
        cls.alice = store.create_user(c, "alice_web", PASSWORD)
        cls.bob = store.create_user(c, "bob_web_2", PASSWORD)
        c.close()

    def client(self):
        return self.web.app.test_client()

    def csrf_for(self, client):
        with client.session_transaction() as s:
            s["csrf"] = "token-1"
        return "token-1"

    def login(self, client, username):
        token = self.csrf_for(client)
        return client.post("/login", data={"username": username, "password": PASSWORD, "csrf": token})

    def test_healthz_and_security_headers(self):
        r = self.client().get("/healthz")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])

    def test_dashboard_needs_login_and_hides_other_users(self):
        c = self.client()
        self.assertEqual(c.get("/alice_web").status_code, 302)  # not logged in: to /login
        self.assertEqual(self.login(c, "alice_web").status_code, 302)
        self.assertEqual(c.get("/bob_web_2").status_code, 404)  # someone else's dashboard looks absent
        self.assertEqual(c.get("/alice_web").status_code, 200)

    def test_post_without_csrf_is_rejected(self):
        c = self.client()
        r = c.post("/login", data={"username": "alice_web", "password": PASSWORD})
        self.assertEqual(r.status_code, 400)

    def test_settings_store_encrypted_keys_and_never_show_them(self):
        c = self.client()
        self.login(c, "alice_web")
        token = self.csrf_for(c)
        r = c.post("/settings", data={"csrf": token, "action": "save_account", "account": "ISA",
                                      "api_key": "KEYVALUE-ABCDEFGH", "api_secret": "SECRETVALUE-ABCDEFGH"})
        self.assertEqual(r.status_code, 302)
        page = c.get("/settings").get_data(as_text=True)
        self.assertIn("connected", page)
        self.assertNotIn("KEYVALUE-ABCDEFGH", page)
        self.assertNotIn("SECRETVALUE-ABCDEFGH", page)
        conn = store.connect(os.environ["DB_PATH"])
        self.assertEqual(store.load_credentials(conn, self.alice)["ISA"], ("KEYVALUE-ABCDEFGH", "SECRETVALUE-ABCDEFGH"))
        conn.close()

    def test_topic_validation(self):
        c = self.client()
        self.login(c, "alice_web")
        token = self.csrf_for(c)
        c.post("/settings", data={"csrf": token, "action": "save_topic", "topic": "http://evil.example/x"})
        conn = store.connect(os.environ["DB_PATH"])
        self.assertNotEqual(store.load_ntfy_topic(conn, self.alice), "http://evil.example/x")
        conn.close()


class OnboardingTests(unittest.TestCase):
    """Owner creates a user with the default password; the user must change it before anything else.
    Each test makes its own user, so the tests do not depend on each other's order."""

    @classmethod
    def setUpClass(cls):
        from t212tracker.presentation import web
        cls.web = web
        web.app.config["TESTING"] = True
        cls.counter = 0

    def new_user(self):
        OnboardingTests.counter += 1
        name = f"newbie_{OnboardingTests.counter:02d}"
        c = store.connect(os.environ["DB_PATH"])
        uid = store.create_user(c, name)  # default password
        c.close()
        return name, uid

    def login(self, client, username, password):
        """Log in the way a browser does: read the form's CSRF token from the login page first."""
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        return client.post("/login", data={"username": username, "password": password, "csrf": token})

    def csrf(self, client):
        with client.session_transaction() as s:
            return s["csrf"]

    def test_new_user_has_default_password_and_must_change(self):
        name, uid = self.new_user()
        c = store.connect(os.environ["DB_PATH"])
        self.assertTrue(store.must_change_password(c, uid))
        self.assertIsNotNone(store.check_login(c, name, store.DEFAULT_PASSWORD, "10.9.9.1"))
        c.close()

    def test_first_login_goes_to_password_change_then_settings(self):
        name, uid = self.new_user()
        client = self.web.app.test_client()
        r = self.login(client, name, store.DEFAULT_PASSWORD)
        self.assertTrue(r.headers["Location"].endswith("/change-password"))
        self.assertTrue(client.get(f"/{name}").headers["Location"].endswith("/change-password"))
        self.assertTrue(client.get("/settings").headers["Location"].endswith("/change-password"))
        token = self.csrf(client)
        # the default password cannot be chosen again
        bad = client.post("/change-password", data={"csrf": token, "new": store.DEFAULT_PASSWORD,
                                                    "confirm": store.DEFAULT_PASSWORD})
        self.assertEqual(bad.status_code, 200)
        self.assertIn("other than the default", bad.get_data(as_text=True))
        ok = client.post("/change-password", data={"csrf": token, "new": "my own long password",
                                                   "confirm": "my own long password"})
        self.assertTrue(ok.headers["Location"].endswith("/settings"))
        c = store.connect(os.environ["DB_PATH"])
        self.assertFalse(store.must_change_password(c, uid))
        self.assertIsNone(store.check_login(c, name, store.DEFAULT_PASSWORD, "10.9.9.2"))
        c.close()

    def test_delete_user_removes_their_data(self):
        c = store.connect(os.environ["DB_PATH"])
        uid = store.create_user(c, "gone_user1")
        store.save_credentials(c, uid, "ISA", "KEY-DELETE-ME-1", "SECRET-DELETE-ME-1")
        c.execute("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl) VALUES (?,?,?,?,?,?,?)",
                  (uid, 1700000000, "ISA", "X_US_EQ", 1, 1, 0))
        c.commit()
        store.delete_user(c, uid)
        self.assertIsNone(store.get_user(c, "gone_user1"))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM snaps WHERE user_id=?", (uid,)).fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM credentials WHERE user_id=?", (uid,)).fetchone()[0], 0)
        c.close()

    def test_logout_works_from_dashboard_page(self):
        name, uid = self.new_user()
        c = store.connect(os.environ["DB_PATH"])
        store.set_password(c, uid, "my own long password")  # what the first-login step does
        c.close()
        client = self.web.app.test_client()
        r = self.login(client, name, "my own long password")
        self.assertEqual(r.status_code, 302)
        page = client.get(f"/{name}")
        self.assertEqual(page.status_code, 200)
        self.assertIn('action="/logout"', page.get_data(as_text=True))
        r = client.post("/logout", data={"csrf": self.csrf(client)})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/login"))
        self.assertEqual(client.get(f"/{name}").status_code, 302)


class EntryPointTests(unittest.TestCase):
    """Visitors start at /login; logging in lands on the user's dashboard; /logout works from the address bar."""

    @classmethod
    def setUpClass(cls):
        from t212tracker.presentation import web
        cls.web = web
        web.app.config["TESTING"] = True
        c = store.connect(os.environ["DB_PATH"])
        cls.name = "entry_user1"
        uid = store.create_user(c, cls.name)
        store.set_password(c, uid, "my own long password")
        c.close()

    def login(self, client):
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        return client.post("/login", data={"username": self.name, "password": "my own long password",
                                           "csrf": token})

    def test_logout_url_without_session_goes_to_login(self):
        client = self.web.app.test_client()
        r = client.get("/logout")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/login"))

    def test_logout_url_with_session_ends_it_and_goes_to_login(self):
        client = self.web.app.test_client()
        self.assertTrue(self.login(client).headers["Location"].endswith(f"/{self.name}"))
        self.assertEqual(client.get(f"/{self.name}").status_code, 200)
        r = client.get("/logout")
        self.assertTrue(r.headers["Location"].endswith("/login"))
        self.assertEqual(client.get(f"/{self.name}").status_code, 302)  # session is gone

    def test_login_page_sends_logged_in_user_to_their_dashboard(self):
        client = self.web.app.test_client()
        self.login(client)
        r = client.get("/login")
        self.assertTrue(r.headers["Location"].endswith(f"/{self.name}"))

    def test_root_and_dashboard_without_session_go_to_login(self):
        client = self.web.app.test_client()
        self.assertTrue(client.get("/").headers["Location"].endswith("/login"))
        self.assertTrue(client.get(f"/{self.name}").headers["Location"].endswith("/login"))


class OwnerResetTests(unittest.TestCase):
    """sudo t212-manage reset-password <user>: back to the default, changed at the next login."""

    def test_reset_sends_user_back_to_default_password(self):
        from t212tracker.presentation import cli
        c = store.connect(os.environ["DB_PATH"])
        uid = store.create_user(c, "reset_me_1")
        store.set_password(c, uid, "my own long password")
        c.close()
        cli.main(["reset-password", "reset_me_1"])
        c = store.connect(os.environ["DB_PATH"])
        self.assertTrue(store.must_change_password(c, uid))
        self.assertIsNotNone(store.check_login(c, "reset_me_1", store.DEFAULT_PASSWORD, "10.8.8.1"))
        c.close()

    def test_reset_for_missing_user_says_it_does_not_exist(self):
        from t212tracker.presentation import cli
        with self.assertRaises(SystemExit) as cm:
            cli.main(["reset-password", "no_such_user"])
        self.assertIn("User 'no_such_user' does not exist", str(cm.exception.code))


if __name__ == "__main__":
    unittest.main()
