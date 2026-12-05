"""Trading 212 HTTP API: positions and account summary. Read-only endpoints only."""
import base64

import requests

from t212tracker import config


def _auth(key, secret):
    return {"Authorization": "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode()}


def fetch_positions(key, secret):
    r = requests.get(config.BASE + config.ENDPOINT, headers=_auth(key, secret), timeout=20)
    if r.status_code == 429:
        raise RuntimeError("rate limited by Trading 212, will retry")
    r.raise_for_status()
    return r.json()


def fetch_summary(key, secret):
    """Account totals as Trading 212 reports them: cost, current value, profit/loss."""
    r = requests.get(config.BASE + "/equity/account/summary", headers=_auth(key, secret), timeout=20)
    r.raise_for_status()
    return r.json()
