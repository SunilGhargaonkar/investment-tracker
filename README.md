# Trading 212 tracker

A small web app that watches your Trading 212 ISA and Invest accounts, keeps a history of
every holding's profit and loss, and sends alerts to your phone.

For each user it provides:
- **Dashboard** after login, in six tabs:
  - **Overview:** total profit/loss, profit/loss by period, and a chart of total P&L over time.
    Move the mouse over the chart to see the date, the total and how much it changed that day.
  - **Hourly:** each holding hour by hour, for a day picked from a calendar.
  - **Biggest movers:** gains and losses per holding since purchase.
  - **Holdings:** INVEST and ISA holdings in detail.
  - **Trends:** market mood, news about your holdings, and the themes moving markets.
  - **Predict:** an Add / Hold / Trim / Sell call for each holding, with the short reason behind it.
  - **India ₹** (only if the user connects ICICI Direct): ICICI holdings with their own totals in rupees.
- **Phone alerts** through [ntfy](https://ntfy.sh): urgent alert when a holding drops 10% in a day,
  a concentration warning when one holding is more than 25% of an account, and an hourly digest.
- **Their own keys:** each user saves their Trading 212 read-only key and their ntfy topic in
  Settings. Both are stored encrypted. No one else can see them, not even in the database.

There is no public sign-up. You create each user's login with a command.

> This is a monitoring tool, not financial advice. Big daily drops are not always a reason to sell.

---

## Contents
1. [Security model](#security-model)
2. [Deploy on Ubuntu (Oracle Cloud)](#deploy-on-ubuntu-oracle-cloud)
3. [Trends tab](#trends-tab)
4. [Predict tab](#predict-tab)
   - [ICICI Direct (India)](#icici-direct-india)
5. [Add a user](#add-a-user)
   - [Demo user](#demo-user)
6. [Operations](#operations)
7. [Run it on your own computer](#run-it-on-your-own-computer)
8. [Settings reference](#settings-reference)
9. [Trade history and analytics (owner only)](#trade-history-and-analytics-owner-only)
10. [Tests](#tests)

---


## Trends tab

What is happening in markets and the economy that could make people buy or sell:

- **Market mood:** S&P 500, Nasdaq, FTSE 100, VIX (fear gauge), US 10-year yield, gold, Brent oil, GBP/USD and
  Bitcoin, with a one-line read of the day (risk-off, risk-on, calm or mixed).
- **Your holdings in the news:** your biggest movers with recent headlines, and whether each moved with the
  market or on its own news.
- **Themes moving markets:** for example war, interest rates, inflation, tariffs, oil, AI, regulation and earnings,
  with how markets usually react and which of your holdings are exposed.

News and market levels refresh every 10 minutes from free public sources (Google News, CNBC, BBC, MarketWatch,
the Federal Reserve and Yahoo Finance); no API keys are needed. To fetch now: `sudo t212-manage refresh-news`.
To change how often, set `NEWS_MINUTES` in `/etc/t212-tracker/app.env` (`0` turns it off).

Headlines are grouped automatically by keywords. The notes on how markets usually react are general patterns,
not advice to buy or sell.

## Predict tab

A rules-based review of every holding, the way an experienced portfolio manager would go through a book:

- **Analyst view:** an overall stance for the day (defensive, neutral or constructive), plus warnings when a few
  holdings or one sector (for example AI) carry most of the money.
- **A call per holding:** Add, Hold, Trim or Sell, with a one-line *Why*, a confidence level and all the signals
  behind it. The rules, in order:
  1. Risk first: no single stock above 15% of the portfolio (index funds may be larger).
  2. Trend: add to holdings above their 20- and 50-day average prices; don't chase a stock that jumped in a few days.
  3. News: upbeat or downbeat headlines about the company and hot market themes it is exposed to.
  4. Discipline: bank part of a gain above +150% once momentum fades; review a loss beyond -30% that is still falling.

  A Sell needs evidence about the company itself (downbeat news about it, or a deep loss still falling), not just a
  falling price or gloomy market themes; index funds are never sold.
  Calls need at least 20 trading days of prices recorded by the tracker.

These are automatic rules on prices and headline wording. They do not know valuations, fundamentals or your tax
position. This is not financial advice.

## ICICI Direct (India)

Users can also connect an ICICI Direct account. Holdings are read with ICICI's **Breeze API** (read-only:
the tracker never places orders) and appear on their own **India ₹** tab. Rupees are never converted or
added to the pound totals on the other tabs. Drop alerts, concentration alerts and the hourly digest cover ICICI
too, with amounts in ₹.

**One-time setup, per user**
1. Log in at [api.icicidirect.com](https://api.icicidirect.com) and register an app. Set its **redirect URL** to
   the tracker's address followed by `/icici/callback`, for example `https://<server>.<tailnet>.ts.net:8443/icici/callback`.
   Settings shows the exact address. ICICI redirects the browser there, so a private Tailscale address works.
2. In the tracker, open **Settings → ICICI Direct**, and enter the app key and secret key.

**Every trading day**
ICICI sessions last one day. Press **Log in to ICICI** in Settings, log in on ICICI's page, and you are sent back
with the day's session saved (encrypted). If the redirect does not work, copy the `apisession` value from the
address bar of ICICI's final page and paste it into the *Session token* box. When the session has run out you get
one push that day, and the hourly digest says so; nothing else breaks.

**What is checked, and when**
- Equity holdings on NSE (set `ICICI_EXCHANGES=NSE,BSE` to add BSE). Mutual funds, F&O positions and ICICI order
  history are not included.
- Only during Indian market hours, 09:15 to 16:00 IST on weekdays, because prices do not move otherwise
  (`ICICI_MARKET_HOURS_ONLY=0` polls all the time). Exchange holidays are not known, so those days are polled too.
- The Hourly, Trends and Predict tabs cover the Trading 212 accounts only.

Admin equivalents: `sudo t212-manage set-account alice ICICI` (key and secret) and
`sudo t212-manage set-icici-session alice` (paste the day's token).

## Manage users (server admin only)

Users are created and deleted only by someone who can run `sudo` on the server (the admin Oracle/SSH account).
There is no user management in the website, and the database and keys are readable only by the `t212` service user.
The commands below run through `t212-manage`, which needs `sudo`.

### Create a user
```
sudo t212-manage create-user alice
```
Every new user gets the **temporary password `Test@12345`**. Give it to them privately, together with the
address `http://<server-ip>/login`.

### What the user does
1. Opens `http://<server-ip>/login` and logs in with their username and `Test@12345`.
2. Is asked to **choose their own password** (at least 12 characters, not `Test@12345`), typed twice.
3. Lands on **Settings** and:
   - saves their **ISA** and **INVEST** Trading 212 API keys (read-only scopes: portfolio, account data, history),
   - saves their **ntfy topic** (12 to 64 letters, digits, `-` or `_`), and installs the ntfy app on their phone.
4. Waits about a minute. Then the **Dashboard** fills in (it is the page they land on after logging in). Until then it shows "No data yet", and that is normal.

Until the user changes the temporary password, the website shows only the password page.

### Optional, set up by the admin
```
sudo t212-manage set-topic alice          # type the ntfy topic (hidden)
sudo t212-manage set-account alice ISA    # type the key and secret (hidden)
sudo t212-manage set-account alice INVEST
sudo t212-manage set-account alice ICICI  # ICICI Direct app key and secret; see ICICI Direct (India)
sudo t212-manage test-push alice          # sends a test notification to the phone
```

### Reset a forgotten password
```
sudo t212-manage reset-password alice     # back to Test@12345, changed at their next login
```

### Delete a user
```
sudo t212-manage delete-user alice
```
This asks you to type the username again. It then removes the user, their Trading 212 keys, their ntfy topic,
all their snapshots, alerts and hourly history. This cannot be undone. Take a backup first if you need one.

### Other commands
```
sudo t212-manage list-users                       # who exists, which accounts are connected, topic set or not
sudo t212-manage set-password alice               # set a password yourself (typed hidden)
sudo t212-manage disable-user alice               # blocks login and polling; enable-user reverses it
sudo t212-manage import-env alice /path/to/.env   # move keys from an old .env into the encrypted store
```

### Demo user

For showing the app without showing a real portfolio, create a demo user:
```
sudo t212-manage create-demo-user demo --from alice
```
The demo gets its own made-up holdings (a mix of well-known and smaller stocks), quantities and buy prices.
Only market prices are taken from `alice`'s tracking, so its dashboard moves live with the market, while nothing
about `alice`'s portfolio appears on it. It needs no Trading 212 keys. Log in as `demo` with the temporary
password, choose a password, and the dashboard is ready. Remove it with `sudo t212-manage delete-user demo`.

By default the demo holds 23 stocks across ISA and Invest and shows £58,493 profit on £32,500 invested on the day
it is created; after that it moves with the market. Its past history exaggerates real price moves so the chart
shows clear ups and downs, and its dashboard carries a "Demo account" notice. To choose other figures, or to rebuild an existing demo while
keeping its login:
```
sudo t212-manage create-demo-user demo --from alice --invested 20000 --profit 15000 --replace
```

## Operations

| Task | Command |
|---|---|
| Update the app | `cd t212-tracker && git pull && sudo bash deploy/update.sh` |
| Restart | `sudo systemctl restart t212-tracker t212-web` |
| Logs | `journalctl -u t212-tracker -f` and `journalctl -u t212-web -f` |
| Back up the database now | `sudo /opt/t212-tracker/deploy/backup.sh` |
| Restore a backup | stop both services, copy the backup over `/var/lib/t212-tracker/tracker.db`, start them |
| List or delete users | `sudo t212-manage list-users` / `sudo t212-manage delete-user <name>` |

Database changes are applied automatically when the services start. Keep a backup before updating.

**Re-keying:** only do this if the master key may be compromised. It means re-encrypting every stored secret, which
the app does not yet do, so today the only option is to re-enter every user's keys under a new master key.

---

## Monitoring and logs

The app runs as two systemd services on the server: `t212-web` (the website) and `t212-tracker` (the worker that polls Trading 212).
Run these on the server. Press `Ctrl+C` to stop following a log.


### Follow the logs live
```
sudo journalctl -u t212-web -f        # website: logins, page loads, errors
sudo journalctl -u t212-tracker -f    # worker: each poll, alerts, API errors
sudo journalctl -u t212-web -u t212-tracker -f   # both together
```

### Look back at earlier entries
```
sudo journalctl -u t212-web -n 100 --no-pager           # last 100 lines
sudo journalctl -u t212-web --since "30 min ago" --no-pager
sudo journalctl -u t212-web -p err --no-pager           # errors only
sudo journalctl -u t212-tracker --since today --no-pager | grep -i "error\|skipped"
```

### Restarting
```
sudo systemctl restart t212-web t212-tracker
```

## Run it on your own computer

For development or a private test. Uses the same code, but not the same server.

```
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export MASTER_KEY_FILE=$PWD/master.key SECRET_KEY=$(python -c 'import secrets;print(secrets.token_urlsafe(48))')
python -m t212tracker.presentation.cli gen-key --write
python -m t212tracker.presentation.cli create-user alice
python -m t212tracker.presentation.worker                       # in one terminal
gunicorn --bind 127.0.0.1:8000 t212tracker.presentation.web:app  # in another; open http://127.0.0.1:8000/login
```

`web.py` reads `DB_PATH` (default `tracker.db`). Your existing single-user `tracker.db` works: its history
is attributed to user 1, so create that user first.

---