"""ICICI Direct Breeze HTTP API: portfolio holdings only. Read-only calls; no orders.

Written against the protocol of the official breeze-connect SDK, without the SDK itself: it
downloads ICICI's whole security-master file on every login and sets no request timeouts,
which does not suit a worker that polls every minute.

Breeze needs an API key and secret (from ICICI's API portal) and a session token, which the
user gets by logging in at login_url() once a day."""
import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import quote_plus

import requests

API_URL = "https://api.icicidirect.com/breezeapi/api/v1/"
LOGIN_URL = "https://api.icicidirect.com/apiuser/login?api_key="
TIMEOUT = 20

_sessions = {}  # (api_key, session token) -> base64 "user:session key" used on signed calls


class SessionExpired(Exception):
    """The daily session token is missing, invalid or expired: the user must log in again."""


def login_url(api_key):
    return LOGIN_URL + quote_plus(api_key)


def _json(resp):
    try:
        return resp.json()
    except ValueError:
        resp.raise_for_status()
        raise RuntimeError(f"ICICI returned a non-JSON response (HTTP {resp.status_code})") from None


def _is_session_error(message):
    m = (message or "").lower()
    return any(w in m for w in ("session", "resource not available", "unauthori"))


def _session(api_key, token):
    """Exchange the daily session token for the token signed calls use. Cached for the process."""
    hit = _sessions.get((api_key, token))
    if hit:
        return hit
    body = json.dumps({"SessionToken": token, "AppKey": api_key}, separators=(",", ":"))
    data = _json(requests.get(API_URL + "customerdetails", data=body,
                              headers={"Content-Type": "application/json"}, timeout=TIMEOUT))
    success = data.get("Success") or {}
    if not isinstance(success, dict) or not success.get("session_token"):
        error = data.get("Error") or "no session in response"
        if _is_session_error(error) or data.get("Status") in (401, 403):
            raise SessionExpired(f"ICICI session not accepted ({error}). Log in again in Settings.")
        if "public key" in str(error).lower():
            raise RuntimeError("ICICI does not recognise the API key. Check it in Settings.")
        raise RuntimeError(f"ICICI login check failed: {error}")
    _sessions[(api_key, token)] = success["session_token"]
    return success["session_token"]


def _signed_get(api_key, secret, token, endpoint, payload):
    session_token = _session(api_key, token)
    body = json.dumps(payload, separators=(",", ":"))
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    headers = {
        "Content-Type": "application/json",
        "X-Checksum": "token " + hashlib.sha256((stamp + body + secret).encode("utf-8")).hexdigest(),
        "X-Timestamp": stamp,
        "X-AppKey": api_key,
        "X-SessionToken": session_token,
    }
    resp = requests.get(API_URL + endpoint, data=body, headers=headers, timeout=TIMEOUT)
    if resp.status_code == 429:
        raise RuntimeError("rate limited by ICICI, will retry")
    data = _json(resp)
    error = data.get("Error")
    if data.get("Status") not in (200, None) or (error and not data.get("Success")):
        if "no data" in str(error).lower():
            return []
        if _is_session_error(error) or data.get("Status") in (401, 403):
            _sessions.pop((api_key, token), None)
            raise SessionExpired(f"ICICI session expired ({error}). Log in again in Settings.")
        raise RuntimeError(f"ICICI {endpoint} error: {error} (status {data.get('Status')})")
    return data.get("Success") or []


def fetch_holdings(api_key, secret, token, exchanges=("NSE",)):
    """Raw portfolio holdings rows for each exchange, as Breeze returns them."""
    rows = []
    for exchange in exchanges:
        got = _signed_get(api_key, secret, token, "portfolioholdings", {"exchange_code": exchange})
        for r in got if isinstance(got, list) else []:
            rows.append({"exchange_code": exchange, **r})
    return rows


def check_session(api_key, token):
    """Raises SessionExpired if ICICI does not accept the token. Used when a token is saved."""
    _session(api_key, token)

