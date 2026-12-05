"""Hourly digest per user: its own timer, one push covering every account, and no skipped hour
when one account's poll fails. Offline: Trading 212 and ntfy are mocked."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ["T212_MASTER_KEY"] = __import__("t212tracker.infrastructure.crypto", fromlist=["x"]).generate_key()

from t212tracker.application import tracking  # noqa: E402
from t212tracker.infrastructure import persistence as store  # noqa: E402
from t212tracker.presentation import worker  # noqa: E402

T0 = 1_800_000_000
HOUR = 3600


def fake_positions(key, secret):
    if key.startswith("inv"):
        raise RuntimeError("rate limited by Trading 212, will retry")
    return []


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.c = worker.init_db(os.path.join(tempfile.mkdtemp(), "d.db"))
        self.uid = store.create_user(self.c, "digest_1")
        store.save_credentials(self.c, self.uid, "ISA", "isa-key-0001", "isa-secret-0001")
        store.save_credentials(self.c, self.uid, "INVEST", "inv-key-0002", "inv-secret-0002")
        store.save_ntfy_topic(self.c, self.uid, "digesttopic123")

    def run_poll(self, now):
        with mock.patch("t212tracker.infrastructure.trading212.requests.get"), \
             mock.patch("t212tracker.infrastructure.trading212.fetch_positions", side_effect=fake_positions), \
             mock.patch("t212tracker.infrastructure.trading212.fetch_summary", return_value={}), \
             mock.patch("t212tracker.application.tracking.notify") as notify:
            worker.run_cycle(self.c, now)
        return notify

    def test_first_run_starts_the_clock_and_second_hour_sends_one_push(self):
        self.assertFalse(self.run_poll(T0).called)
        notify = self.run_poll(T0 + HOUR)
        self.assertEqual(notify.call_count, 1)
        body = notify.call_args.args[1]
        self.assertIn("ISA last hour", body)
        self.assertIn("INVEST: could not read your holdings this hour", body)
        self.assertEqual(notify.call_args.kwargs["topic"], "digesttopic123")

    def test_failed_poll_does_not_skip_the_hour(self):
        self.run_poll(T0)
        self.assertEqual(self.run_poll(T0 + HOUR).call_count, 1)
        self.assertFalse(self.run_poll(T0 + HOUR + 60).called)  # the clock restarted, nothing yet
        self.assertEqual(self.run_poll(T0 + 2 * HOUR).call_count, 1)  # next hour, still sent

    def test_each_user_has_their_own_timer(self):
        other = store.create_user(self.c, "digest_2")
        store.save_credentials(self.c, other, "ISA", "isa-key-9999", "isa-secret-9999")
        self.run_poll(T0)
        self.assertEqual(store.load_credentials(self.c, other)["ISA"][0], "isa-key-9999")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM digest_state").fetchone()[0], 2)  # each starts its own clock
        notify = self.run_poll(T0 + HOUR)
        self.assertEqual(notify.call_count, 2)  # both users, one push each


if __name__ == "__main__":
    unittest.main()
