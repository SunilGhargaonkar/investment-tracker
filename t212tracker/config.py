"""Settings from the environment. For local runs they can also come from a .env file in the project root."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env(path=os.path.join(ROOT, ".env")):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


load_env()

DB = os.getenv("DB_PATH", "tracker.db")
BASE = os.getenv("T212_BASE_URL", "https://live.trading212.com/api/v0")
ENDPOINT = os.getenv("T212_POSITIONS_ENDPOINT", "/equity/positions")  # legacy: /equity/portfolio
POLL = int(os.getenv("POLL_SECONDS", "60"))
DROP_PCT = float(os.getenv("DROP_ALERT_PCT", "10"))  # alert when a holding is down this much in 24h
MAX_WEIGHT = float(os.getenv("MAX_WEIGHT_PCT", "25"))  # alert when one holding exceeds this share
COOLDOWN = int(os.getenv("ALERT_COOLDOWN_HOURS", "6")) * 3600
DIGEST_SECONDS = int(os.getenv("DIGEST_HOURS", "1")) * 3600  # how often each user gets the summary push
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh")
SYM = os.getenv("CURRENCY_SYMBOL", "£")
NEWS_SECONDS = int(os.getenv("NEWS_MINUTES", "10")) * 60  # Trends tab: how often to collect headlines; 0 turns it off

# ICICI Direct (Breeze API)
ICICI_EXCHANGES = tuple(x.strip().upper() for x in os.getenv("ICICI_EXCHANGES", "NSE").split(",") if x.strip())
ICICI_MARKET_HOURS_ONLY = os.getenv("ICICI_MARKET_HOURS_ONLY", "1") != "0"  # skip polls when Indian markets are shut
ICICI_STALE_SECONDS = 6 * 3600  # outside market hours, still poll if the last ICICI snapshot is older than this
