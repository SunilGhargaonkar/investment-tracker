"""Worker process: runs the tracking cycle every POLL_SECONDS, for every user.

    python -m t212tracker.presentation.worker"""
import sys
import threading
import time

from t212tracker import config
from t212tracker.application import demo, news, tracking
from t212tracker.infrastructure import news_store
from t212tracker.infrastructure import persistence as store
from t212tracker.presentation import dashboard
from t212tracker.reporting import history


def init_db(path=None):
    c = store.connect(path or config.DB)
    history.init_schema(c)  # trade history tables (owner CLI), summary_snapshots, weight_alerts
    store.migrate(c)
    news_store.init_schema(c)
    return c


def run_cycle(c, now):
    users = store.active_user_ids(c)
    if not users:
        print("No users with connected accounts yet. Add one with t212-manage.")
    for user_id in users:
        if tracking.poll_user(c, user_id, now):
            try:
                dashboard.refresh_hourly(c, user_id)
            except Exception as e:
                print(f"[user {user_id}] hourly cache error: {e}")
    try:  # demo users follow the prices just polled
        for user_id in demo.update(c):
            dashboard.refresh_hourly(c, user_id)
    except Exception as e:
        print(f"[demo] update error: {e}")


def news_loop():
    """Trends tab: collect headlines and market levels on their own connection and schedule."""
    c = store.connect(config.DB)
    while True:
        try:
            failed = news.refresh(c)
            if failed:
                print(f"[news] skipped this run: {', '.join(failed)}")
        except Exception as e:
            print(f"[news] error: {e}")
        time.sleep(config.NEWS_SECONDS)


def main():
    c = init_db()
    print(f"Tracking every {config.POLL}s | alert at -{config.DROP_PCT}% | database {config.DB}")
    if config.NEWS_SECONDS > 0:
        threading.Thread(target=news_loop, name="news", daemon=True).start()
        print(f"Collecting market news every {config.NEWS_SECONDS // 60} min")
    while True:
        run_cycle(c, int(time.time()))
        time.sleep(config.POLL)


if __name__ == "__main__":
    if "--help" in sys.argv:
        print(__doc__)
        raise SystemExit(0)
    main()
