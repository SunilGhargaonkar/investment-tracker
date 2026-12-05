# Trading 212 tracker

A small web app that watches your Trading 212 ISA and Invest accounts, keeps a history of
every holding's profit and loss, and sends alerts to your phone.

For each user it provides:
- **Dashboard** after login: profit/loss per holding and per period, a total P&L chart,
  biggest movers, and an hourly view where you pick a day from a calendar.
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
3. [Add a user](#add-a-user)
4. [Operations](#operations)
5. [Run it on your own computer](#run-it-on-your-own-computer)
6. [Settings reference](#settings-reference)
7. [Trade history and analytics (owner only)](#trade-history-and-analytics-owner-only)
8. [Tests](#tests)

---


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