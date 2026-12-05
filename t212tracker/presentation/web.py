"""Web app: the login page (/login) is the entry point. After logging in, users land on their
dashboard, whose address is /<username>, and can open Settings for Trading 212 and ICICI Direct keys and ntfy
notifications. Accounts are created by the server owner with t212-manage; there is no public sign-up.

Run with gunicorn (see deploy/):  gunicorn -w 2 -b 0.0.0.0:80 web:app"""
import os
import re
import secrets
import time

from flask import Flask, abort, g, redirect, render_template_string, request, session, url_for
from markupsafe import Markup

from t212tracker.infrastructure import crypto as vault
from t212tracker.infrastructure import icici as icici_api
from t212tracker.infrastructure import persistence as store
from t212tracker.presentation import dashboard

DB = os.getenv("DB_PATH", "tracker.db")
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{12,64}$")
SECRET_MAX = 512
ICICI_TOKEN_RE = re.compile(r"^[A-Za-z0-9+/=_-]{4,256}$")
ICICI_LOGIN_WINDOW = 15 * 60  # seconds between pressing "Log in to ICICI" and coming back

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY", ""),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "0") == "1",  # turn on once HTTPS is set up
    PERMANENT_SESSION_LIFETIME=12 * 3600,
    MAX_CONTENT_LENGTH=16 * 1024,
)
if not app.config["SECRET_KEY"]:
    raise RuntimeError("SECRET_KEY is not set. Put a random value in the service environment file.")


# ---- request plumbing ---------------------------------------------------------

def db():
    if "db" not in g:
        g.db = store.connect(DB)
    return g.db


_c = store.connect(DB)  # make sure the schema is current before the first request
store.migrate(_c)
_c.close()


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.before_request
def check_csrf():
    # ICICI may send the login result as a cross-site POST; that route only redirects (see icici_callback)
    if request.method == "POST" and request.endpoint != "icici_callback":
        expected, sent = session.get("csrf"), request.form.get("csrf", "")
        if not expected or not sent or not secrets.compare_digest(expected, sent):
            abort(400, "Form expired. Go back, reload the page and try again.")


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    # the dashboard uses small inline scripts and styles, so both allow 'unsafe-inline'
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; frame-ancestors 'none'; form-action 'self' https://api.icicidirect.com; "
        "base-uri 'none'")  # ICICI: the 'Log in to ICICI' form redirects there
    if request.path != "/healthz":
        resp.headers["Cache-Control"] = "no-store"  # holdings must never sit in a browser or proxy cache
    return resp


@app.context_processor
def inject_globals():
    return {"csrf_token": csrf_token}


def current_user():
    """(id, username) of the logged-in user, or None."""
    uid = session.get("uid")
    if not uid:
        return None
    row = db().execute("SELECT id, username, is_disabled FROM users WHERE id=?", (uid,)).fetchone()
    if not row or row[2]:
        session.clear()
        return None
    return row[0], row[1]


# ---- pages ------------------------------------------------------------------

LAYOUT = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} · Trading 212 tracker</title>
<style>{{ css }}</style></head>
<body><div class="wrap">
{% if nav %}{{ nav }}{% endif %}
{{ body }}
</div></body></html>"""

PAGE_CSS = """
.form { display: grid; gap: 10px; max-width: 420px; }
.form label { color: var(--ink2); font-size: 13px; display: grid; gap: 4px; }
.form input { font: inherit; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--line);
  background: var(--page); color: var(--ink); }
.form button, .btn { font: inherit; padding: 8px 14px; border-radius: 8px; border: 1px solid var(--line);
  background: var(--surface); color: var(--ink); cursor: pointer; justify-self: start; }
.flash { padding: 10px 14px; border-radius: 8px; background: var(--page); border: 1px solid var(--line); margin: 12px 0; }
.nav { font-size: 13px; margin-top: 6px; } .nav a { color: var(--series); text-decoration: none; margin-right: 14px; }
.inline { display: inline; }
"""


def page(title, body, user=None):
    # body is HTML we built ourselves; user-supplied text was already escaped by its own template
    return render_template_string(LAYOUT, title=title, css=Markup(dashboard.CSS + PAGE_CSS),
                                  body=Markup(body), nav=Markup(nav_html(user)) if user else None)


NAV_CSS = """<style>
.topnav { display: flex; flex-direction: column; gap: 8px; margin: 0 0 12px; }
.topnav .links { display: flex; justify-content: space-between; align-items: center; }
.topnav .links a { color: var(--series); text-decoration: none; font-size: 14px; }
.topnav form { align-self: flex-end; margin: 0; }
.topnav .links a:hover { text-decoration: underline; }
.topnav .logout { font: inherit; font-size: 14px; color: #fff; background: #d03b3b; border: none;
  border-radius: 8px; padding: 6px 14px; cursor: pointer; }
.topnav .logout:hover { background: #b83030; }
</style>"""


def nav_html(user):
    """Top bar: Dashboard and Settings links right-aligned, Log out in red underneath."""
    return (NAV_CSS
            + '<div class="topnav"><div class="links">'
            + f'<a href="{url_for("dashboard_page", username=user[1])}">Dashboard</a>'
            + f'<a href="{url_for("settings")}">Settings</a></div>'  # Dashboard left, Settings right
            + f'<form method="post" action="{url_for("logout")}">'
            + f'<input type="hidden" name="csrf" value="{csrf_token()}">'
            + '<button class="logout" type="submit">Log out</button></form></div>')


def flash_pop():
    return session.pop("flash", None)


def flash(msg):
    session["flash"] = msg


LOGIN_BODY = """<h1>Log in</h1>
{% if error %}<div class="flash">{{ error }}</div>{% endif %}
<form class="form" method="post" action="{{ url_for('login') }}">
<input type="hidden" name="csrf" value="{{ csrf_token() }}">
<label>Username <input name="username" autocomplete="username" required maxlength="32"></label>
<label>Password <input name="password" type="password" autocomplete="current-password" required maxlength="256"></label>
<button type="submit">Log in</button></form>
<p class="note">Accounts are created by the owner. To create your account connect with Sunil.</p>"""


@app.get("/healthz")
def healthz():
    return "ok"


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "GET" and (user := current_user()):
        return redirect(url_for("dashboard_page", username=user[1]))  # already logged in
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        uid = store.check_login(db(), username, password, request.remote_addr or "?")
        if uid is not None:
            session.clear()  # new session id on login: stops session fixation
            session.permanent = True
            session["uid"] = uid
            csrf_token()
            if store.must_change_password(db(), uid):
                return redirect(url_for("change_password"))  # first login: set a real password first
            return redirect(url_for("dashboard_page", username=username))
        # same message for wrong password, unknown user and locked-out, so names can't be probed
        error = "Wrong username or password, or too many attempts. Wait 15 minutes and try again."
        time.sleep(0.5)  # slows down scripted guessing
    return page("Log in", render_template_string(LOGIN_BODY, error=error, csrf_token=csrf_token))


@app.route("/logout", methods=["GET", "POST"])  # GET: typed in the address bar; POST: the Log out button
def logout():
    session.clear()  # with or without a session, the visitor ends up on the login page
    return redirect(url_for("login"))


@app.get("/")
def index():
    user = current_user()
    if user:
        return redirect(url_for("dashboard_page", username=user[1]))
    return redirect(url_for("login"))


_page_cache = {}  # user id -> (latest snapshot time, html); each process keeps its own


def cached_page(conn, uid):
    """Rendering reads all of a user's history, so reuse the page until the tracker writes new data."""
    newest = conn.execute("SELECT MAX(ts) FROM snaps WHERE user_id=?", (uid,)).fetchone()[0]
    latest = (newest, dashboard.news_version(conn))  # new headlines (Trends tab) also need a fresh page
    hit = _page_cache.get(uid)
    if hit and hit[0] == latest and newest is not None:
        return hit[1]
    html = dashboard.render_page(conn, uid)
    if html is not None:
        _page_cache[uid] = (latest, html)
    return html


@app.get("/<username>")  # the dashboard after login; without a session it goes to /login
def dashboard_page(username):
    user = current_user()
    if not user:
        return redirect(url_for("login"))
    if store.must_change_password(db(), user[0]):
        return redirect(url_for("change_password"))
    if user[1] != username:
        abort(404)  # not 403: don't reveal whether another username exists
    html = cached_page(db(), user[0])
    if html is None:
        body = ("<h1>Dashboard</h1><p class='note'>No data yet. Save your Trading 212 keys in "
                "<a href='" + url_for("settings") + "'>Settings</a>. The dashboard fills in after the "
                "first check, which happens within a minute.</p>")
        return page("Dashboard", body, user=user)
    return html.replace('<div class="wrap">', '<div class="wrap">' + nav_html(user), 1)


SETTINGS_BODY = """<h1>Settings</h1>
{% if msg %}<div class="flash">{{ msg }}</div>{% endif %}
<div class="card"><h2>Trading 212 accounts</h2>
<p class="note">Use a read-only API key. The key and secret are stored encrypted and are never shown again.
Create one in the Trading 212 app for each account, with portfolio and history read scopes only.</p>
<table><thead><tr><th class="name">Account</th><th>Status</th><th></th></tr></thead><tbody>
{% for acct in ('ISA', 'INVEST') %}
<tr><td class="name">{{ acct }}</td>
<td>{{ 'connected' if acct in connected else 'not connected' }}</td>
<td>{% if acct in connected %}
<form class="inline" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<input type="hidden" name="action" value="remove_account"><input type="hidden" name="account" value="{{ acct }}">
<button class="btn" type="submit">Remove</button></form>{% endif %}</td></tr>
{% endfor %}</tbody></table>
<form class="form" method="post" style="margin-top:16px">
<input type="hidden" name="csrf" value="{{ csrf_token() }}"><input type="hidden" name="action" value="save_account">
<label>Account <select name="account"><option>ISA</option><option>INVEST</option></select></label>
<label>API key <input name="api_key" required autocomplete="off" maxlength="{{ max }}"></label>
<label>API secret <input name="api_secret" type="password" required autocomplete="off" maxlength="{{ max }}"></label>
<button type="submit">Save account</button></form></div>

<div class="card"><h2>ICICI Direct (India)</h2>
<p class="note">Holdings are read with ICICI's Breeze API and shown in rupees on their own dashboard tab;
they are never added to the pound totals. Create an app on ICICI's API portal and set its redirect URL to
<code>{{ callback }}</code> (use the address you open this site with). The key and secret are stored encrypted.</p>
{% if icici.connected %}
<p>Session: <strong>{{ icici.status }}</strong></p>
<form class="inline" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<input type="hidden" name="action" value="icici_login"><button class="btn" type="submit">Log in to ICICI</button></form>
<form class="inline" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<input type="hidden" name="action" value="remove_account"><input type="hidden" name="account" value="ICICI">
<button class="btn" type="submit">Remove ICICI</button></form>
<p class="note">ICICI sessions last one day. Log in each trading day; you get one push when it has run out.
If the login does not bring you back here, copy the <code>apisession</code> value from the address bar and paste it below.</p>
<form class="form" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<input type="hidden" name="action" value="icici_token">
<label>Session token <input name="token" required autocomplete="off" maxlength="256"></label>
<button type="submit">Save session token</button></form>
{% else %}
<form class="form" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<input type="hidden" name="action" value="save_account"><input type="hidden" name="account" value="ICICI">
<label>App key <input name="api_key" required autocomplete="off" maxlength="{{ max }}"></label>
<label>Secret key <input name="api_secret" type="password" required autocomplete="off" maxlength="{{ max }}"></label>
<button type="submit">Save ICICI keys</button></form>
{% endif %}</div>

<div class="card"><h2>Phone notifications (ntfy)</h2>
<p class="note">{{ 'A topic is set.' if topic_set else 'No topic set. You will not get alerts.' }}
Install the free ntfy app, subscribe to a long random topic name (12 to 64 letters, digits, - or _), and enter it here.
Anyone who knows the topic can read your alerts, so treat it like a password.</p>
<form class="form" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<input type="hidden" name="action" value="save_topic">
<label>Topic <input name="topic" autocomplete="off" maxlength="64"></label>
<button type="submit">Save topic</button></form></div>

<div class="card"><h2>Change password</h2>
<form class="form" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<input type="hidden" name="action" value="change_password">
<label>Current password <input name="current" type="password" required autocomplete="current-password"></label>
<label>New password (at least 12 characters) <input name="new" type="password" required autocomplete="new-password"></label>
<button type="submit">Change password</button></form></div>
"""


CHANGE_BODY = """<h1>Choose your password</h1>
<p class="note">Your account was created with a temporary password. Choose your own before continuing.
It must be at least 12 characters and different from the temporary one.</p>
{% if error %}<div class="flash">{{ error }}</div>{% endif %}
<form class="form" method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<label>New password <input name="new" type="password" required autocomplete="new-password" minlength="12"></label>
<label>Repeat new password <input name="confirm" type="password" required autocomplete="new-password" minlength="12"></label>
<button type="submit">Save password and continue</button></form>"""


@app.route("/change-password", methods=["GET", "POST"])
def change_password():
    user = current_user()
    if not user:
        return redirect(url_for("login"))
    error = None
    if request.method == "POST":
        new, confirm = request.form.get("new", ""), request.form.get("confirm", "")
        try:
            if new != confirm:
                raise ValueError("The two passwords do not match.")
            store.set_password(db(), user[0], new)
            flash("Password saved. Now connect your Trading 212 accounts.")
            return redirect(url_for("settings"))
        except ValueError as e:
            error = str(e)
    return page("Choose your password", render_template_string(
        CHANGE_BODY, error=error, csrf_token=csrf_token), user=None)


@app.route("/settings", methods=["GET", "POST"])
def settings():
    user = current_user()
    if not user:
        return redirect(url_for("login"))
    uid = user[0]
    if store.must_change_password(db(), uid):
        return redirect(url_for("change_password"))
    conn = db()
    if request.method == "POST":
        action = request.form.get("action")
        try:
            if action == "save_account":
                acct = request.form.get("account", "")
                key = request.form.get("api_key", "").strip()
                secret = request.form.get("api_secret", "").strip()
                if acct not in store.ACCOUNTS or not (8 <= len(key) <= SECRET_MAX) or not (8 <= len(secret) <= SECRET_MAX):
                    raise ValueError("Choose an account and enter both the API key and the secret.")
                store.save_credentials(conn, uid, acct, key, secret)
                flash("ICICI keys saved. Now press 'Log in to ICICI'." if acct == "ICICI"
                      else f"{acct} saved. The next poll will use it.")
            elif action == "icici_login":
                cred = store.load_credential(conn, uid, "ICICI")
                if not cred:
                    raise ValueError("Save your ICICI keys first.")
                session["icici_login"] = int(time.time())  # the callback only accepts a login started here
                return redirect(icici_api.login_url(cred[0]))
            elif action == "icici_token":
                save_icici_token(conn, uid, request.form.get("token", ""))
            elif action == "remove_account":
                acct = request.form.get("account", "")
                if acct not in store.ACCOUNTS:
                    raise ValueError("Unknown account.")
                store.delete_credentials(conn, uid, acct)
                flash(f"{acct} removed.")
            elif action == "save_topic":
                topic = request.form.get("topic", "").strip()
                if topic and not TOPIC_RE.match(topic):
                    raise ValueError("Topic must be 12 to 64 letters, digits, - or _ (no spaces or slashes).")
                store.save_ntfy_topic(conn, uid, topic or None)
                flash("Topic saved." if topic else "Topic removed.")
            elif action == "change_password":
                row = conn.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()
                if not store.verify_password(request.form.get("current", ""), row[0]):
                    raise ValueError("The current password is wrong.")
                store.set_password(conn, uid, request.form.get("new", ""))
                flash("Password changed.")
            else:
                raise ValueError("Unknown action.")
        except (ValueError, vault.VaultError) as e:
            flash(str(e))
        return redirect(url_for("settings"))
    connected = set(store.connected_accounts(conn, uid))
    topic_set = store.load_ntfy_topic(conn, uid) is not None
    return page("Settings", render_template_string(
        SETTINGS_BODY, msg=flash_pop(), connected=connected, topic_set=topic_set, max=SECRET_MAX,
        icici=icici_status(conn, uid, connected), callback=url_for("icici_callback", _external=True),
        csrf_token=csrf_token), user=user)


def icici_status(conn, uid, connected):
    if "ICICI" not in connected:
        return {"connected": False}
    sess = store.load_session(conn, uid, "ICICI")
    if not sess:
        return {"connected": True, "status": "not logged in"}
    when = time.strftime("%d %b %H:%M", time.localtime(sess[1]))
    return {"connected": True, "status": f"logged in at {when}"}


def save_icici_token(conn, uid, token):
    """Check the token with ICICI when possible, then store it encrypted. Raises ValueError."""
    token = (token or "").strip()
    if not ICICI_TOKEN_RE.match(token):
        raise ValueError("That does not look like an ICICI session token.")
    cred = store.load_credential(conn, uid, "ICICI")
    if not cred:
        raise ValueError("Save your ICICI keys first.")
    try:
        icici_api.check_session(cred[0], token)
    except icici_api.SessionExpired as e:
        raise ValueError(str(e)) from None
    except Exception as e:  # ICICI unreachable: keep the token, the next poll will tell
        print(f"[user {uid}] ICICI session check skipped: {e}")
    store.save_session(conn, uid, "ICICI", token)
    flash("ICICI connected for today. Holdings appear within a minute during Indian market hours.")


@app.route("/icici/callback", methods=["GET", "POST"])
def icici_callback():
    """Where ICICI sends the browser after its login, with the day's session token (apisession).

    A cross-site POST arrives without the login cookie (SameSite=Lax), so it is turned into a GET
    to this same address, which does carry the cookie. The token is only accepted from a user who
    pressed 'Log in to ICICI' in the last few minutes, so a link cannot plant someone else's token."""
    token = request.values.get("apisession") or request.values.get("API_Session") or ""
    if request.method == "POST":
        return redirect(url_for("icici_callback", apisession=token), code=303)
    user = current_user()
    if not user:
        return redirect(url_for("login"))
    started = session.pop("icici_login", 0)
    try:
        if not started or time.time() - started > ICICI_LOGIN_WINDOW:
            raise ValueError("ICICI login not started from Settings, or it took too long. Press 'Log in to ICICI' again.")
        save_icici_token(db(), user[0], token)
    except (ValueError, vault.VaultError) as e:
        flash(str(e))
    return redirect(url_for("settings"))


@app.errorhandler(404)
def not_found(_e):
    return page("Not found", "<h1>Not found</h1>"), 404


@app.errorhandler(400)
def bad_request(e):
    return page("Error", f"<h1>Error</h1><p class='note'>{e.description}</p>"), 400
