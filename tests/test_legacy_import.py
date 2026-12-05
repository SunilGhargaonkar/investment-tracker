"""Importing an old single-user tracker.db into a user: only older rows, no duplicates, cache reset."""
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from t212tracker.infrastructure import persistence as store  # noqa: E402
from t212tracker.reporting import history  # noqa: E402
from t212tracker.infrastructure.legacy_import import import_into_user  # noqa: E402


class LegacyImportTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.legacy = os.path.join(d, "legacy.db")
        old = sqlite3.connect(self.legacy)
        old.executescript("""
            CREATE TABLE snaps(ts INTEGER, account TEXT, ticker TEXT, qty REAL, price REAL, ppl REAL, avg REAL);
            CREATE TABLE alerts(ts INTEGER, account TEXT, ticker TEXT);
            CREATE TABLE account_summary(ts INTEGER, account TEXT, currency TEXT, cash REAL,
              invested REAL, value REAL, unrealised REAL);
            CREATE TABLE orders_hist(account TEXT, id TEXT, ticker TEXT, PRIMARY KEY(account, id));
        """)
        for ts in (1000, 1500, 1900, 2100):  # 2100 is newer than the live data: must not be copied
            old.execute("INSERT INTO snaps VALUES (?,?,?,?,?,?,?)", (ts, "ISA", "AAPL_US_EQ", 1, 10, 1.0, 9))
        old.execute("INSERT INTO account_summary VALUES (1000,'ISA','GBP',0,100,110,10)")
        old.execute("INSERT INTO orders_hist VALUES ('ISA','o1','AAPL')")
        old.commit()
        old.close()
        self.c = store.connect(os.path.join(d, "live.db"))
        history.init_schema(self.c)  # the worker creates these at start-up
        store.migrate(self.c)
        self.uid = store.create_user(self.c, "legacy_owner")
        for ts in (2000, 2200):  # the live database already has these
            self.c.execute("INSERT INTO snaps(user_id, ts, account, ticker, qty, price, ppl) VALUES (?,?,?,?,?,?,?)",
                           (self.uid, ts, "ISA", "AAPL_US_EQ", 1, 10, 1.0))
        self.c.execute("INSERT INTO snaps_hourly(user_id, account, ticker, hour, ts, qty, price, ppl)"
                       " VALUES (?,?,?,?,?,?,?,?)", (self.uid, "ISA", "AAPL_US_EQ", "x", 2200, 1, 10, 1))
        self.c.commit()

    def test_only_older_rows_are_copied(self):
        counts = import_into_user(self.c, self.legacy, self.uid)
        self.assertEqual(counts["snaps"], 3)  # 1000, 1500, 1900
        ts = [r[0] for r in self.c.execute("SELECT ts FROM snaps WHERE user_id=? ORDER BY ts", (self.uid,))]
        self.assertEqual(ts, [1000, 1500, 1900, 2000, 2200])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM account_summary WHERE user_id=?",
                                        (self.uid,)).fetchone()[0], 1)

    def test_running_twice_does_not_duplicate(self):
        import_into_user(self.c, self.legacy, self.uid)
        counts = import_into_user(self.c, self.legacy, self.uid)
        self.assertEqual(counts["snaps"], 0)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM snaps WHERE user_id=?", (self.uid,)).fetchone()[0], 5)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM orders_hist").fetchone()[0], 1)

    def test_hourly_cache_is_reset_for_the_user(self):
        import_into_user(self.c, self.legacy, self.uid)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM snaps_hourly WHERE user_id=?",
                                        (self.uid,)).fetchone()[0], 0)

    def test_source_file_is_not_changed(self):
        before = os.path.getmtime(self.legacy)
        import_into_user(self.c, self.legacy, self.uid)
        self.assertEqual(os.path.getmtime(self.legacy), before)


if __name__ == "__main__":
    unittest.main()
