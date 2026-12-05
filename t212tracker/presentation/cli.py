#!/usr/bin/env python3
"""Owner tools: create users, store their Trading 212 keys and ntfy topics (encrypted),
and check notifications. Run on the server as the service user.

    python -m t212tracker.presentation.cli gen-key --write          # create the master key file (once, then back it up)
    python -m t212tracker.presentation.cli init-db
    python -m t212tracker.presentation.cli create-user alice        # default password Test@12345, changed at first login
    python -m t212tracker.presentation.cli reset-password alice     # back to the default, changed at next login
    python -m t212tracker.presentation.cli delete-user alice        # removes the user and all their data
    python -m t212tracker.presentation.cli set-account alice ISA    # prompts for the key and secret, hidden (ISA, INVEST or ICICI)
    python -m t212tracker.presentation.cli set-icici-session alice  # paste today's ICICI session token (users can also log in from Settings)
    python -m t212tracker.presentation.cli set-topic alice          # prompts for the ntfy topic, hidden
    python -m t212tracker.presentation.cli test-push alice
    python -m t212tracker.presentation.cli import-env alice .env    # move keys already in .env into the database
    python -m t212tracker.presentation.cli set-password alice       # owner sets a password for the user
    python -m t212tracker.presentation.cli disable-user alice | enable-user alice
    python -m t212tracker.presentation.cli list-users
    python -m t212tracker.presentation.cli refresh-news             # collect Trends tab headlines now
    python -m t212tracker.presentation.cli create-demo-user demo --from alice   # demo portfolio priced from alice's tracking
                                       [--invested 32500 --profit 58493] [--replace: rebuild, keep the login]"""
import argparse
import getpass
import os
import sys

import requests

from t212tracker.domain.accounts import T212_ACCOUNTS
from t212tracker.infrastructure import crypto as vault
from t212tracker.infrastructure import persistence as store

DB = os.getenv("DB_PATH", "tracker.db")
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh")


def conn():
    c = store.connect(DB)
    store.migrate(c)
    return c


def user_or_exit(c, username):
    row = store.get_user(c, username)
    if not row:
        sys.exit(f"User '{username}' does not exist. Run: t212-manage list-users to see the users.")
    return row[0]


def ask_password(prompt="Password (at least 12 characters): "):
    p1 = getpass.getpass(prompt)
    p2 = getpass.getpass("Repeat password: ")
    if p1 != p2:
        sys.exit("Passwords do not match.")
    return p1


def cmd_gen_key(args):
    key = vault.generate_key()
    if not args.write:
        print("Keep this safe. Put it in the file named by MASTER_KEY_FILE, or in T212_MASTER_KEY:")
        print(key)
        return
    path = vault.KEY_FILE
    if os.path.exists(path) and not args.force:
        sys.exit(f"{path} already exists. Refusing to overwrite it: stored keys would become unreadable.")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # owner read/write only
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
    print(f"Wrote master key to {path} (mode 600). Back it up somewhere other than the server.")


def cmd_init_db(_args):
    c = conn()
    print(f"Database ready: {DB}")
    c.close()


def cmd_create_user(args):
    c = conn()
    try:
        uid = store.create_user(c, args.username)  # default password, must be changed at first login
    except ValueError as e:
        sys.exit(str(e))
    except Exception as e:  # sqlite IntegrityError: username taken
        sys.exit(f"Could not create user: {e}")
    print(f"Created user {args.username} (id {uid}).")
    print(f"Temporary password: {store.DEFAULT_PASSWORD}  (they must change it at first login)")
    print(f"Tell them to open http://<server-ip>/login and log in as {args.username}.")
    if uid != 1 and c.execute("SELECT 1 FROM snaps WHERE user_id=1 LIMIT 1").fetchone():
        print("Note: existing tracker history belongs to user id 1, not to this user.")


def cmd_reset_password(args):
    c = conn()
    uid = user_or_exit(c, args.username)
    store.reset_password(c, uid)
    print(f"{args.username} is back to the temporary password {store.DEFAULT_PASSWORD}. "
          "They must change it at next login.")


def cmd_delete_user(args):
    c = conn()
    uid = user_or_exit(c, args.username)
    print(f"This deletes {args.username} and all their data: Trading 212 keys, ntfy topic, "
          "snapshots, alerts and hourly history. It cannot be undone.")
    if input(f"Type the username to confirm: ").strip() != args.username:
        sys.exit("Not deleted.")
    store.delete_user(c, uid)
    print(f"Deleted {args.username}.")


def cmd_import_history(args):
    from t212tracker.infrastructure.legacy_import import import_into_user
    c = conn()
    uid = user_or_exit(c, args.username)
    if not os.path.exists(args.path):
        sys.exit(f"File not found: {args.path}")
    counts = import_into_user(c, args.path, uid)
    if not counts:
        print("Nothing to import: the file has no tracker tables.")
        return
    for table, n in counts.items():
        print(f"{table}: {n} rows read from the file")
    print(f"Imported into {args.username}. Rows already in the database were skipped.")


def cmd_set_password(args):
    c = conn()
    uid = user_or_exit(c, args.username)
    try:
        store.set_password(c, uid, ask_password())
    except ValueError as e:
        sys.exit(str(e))
    print("Password changed.")


def cmd_set_account(args):
    c = conn()
    uid = user_or_exit(c, args.username)
    key = getpass.getpass(f"{args.account} API key: ").strip()
    secret = getpass.getpass(f"{args.account} API secret: ").strip()
    try:
        store.save_credentials(c, uid, args.account, key, secret)
    except ValueError as e:
        sys.exit(str(e))
    print(f"Saved {args.account} for {args.username} (encrypted).")


def cmd_set_icici_session(args):
    c = conn()
    uid = user_or_exit(c, args.username)
    if not store.load_credential(c, uid, "ICICI"):
        sys.exit("Save the ICICI keys first: set-account <user> ICICI")
    token = getpass.getpass("ICICI session token (the apisession value after logging in): ").strip()
    if not token:
        sys.exit("No token entered.")
    store.save_session(c, uid, "ICICI", token)
    print(f"Saved today's ICICI session for {args.username} (encrypted).")


def cmd_set_topic(args):
    c = conn()
    uid = user_or_exit(c, args.username)
    topic = getpass.getpass("ntfy topic (blank to remove): ").strip()
    if topic and not (12 <= len(topic) <= 64 and all(ch.isalnum() or ch in "-_" for ch in topic)):
        sys.exit("Topic must be 12 to 64 letters, digits, - or _.")
    store.save_ntfy_topic(c, uid, topic or None)
    print("Topic saved (encrypted)." if topic else "Topic removed.")


def cmd_test_push(args):
    c = conn()
    uid = user_or_exit(c, args.username)
    topic = store.load_ntfy_topic(c, uid)
    if not topic:
        sys.exit("No topic set for this user.")
    r = requests.post(f"{NTFY_SERVER}/{topic}",
                      data=b"If you can read this on your phone, notifications are working.",
                      headers={"Title": "Test push"}, timeout=10)
    r.raise_for_status()
    print(f"Sent (HTTP {r.status_code}).")


def cmd_import_env(args):
    """One-off: copy T212_* keys and NTFY_TOPIC from a .env file into the encrypted store."""
    values = {}
    with open(args.path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip("\"'")
    c = conn()
    uid = user_or_exit(c, args.username)
    saved = []
    for acct in T212_ACCOUNTS:
        key, secret = values.get(f"T212_{acct}_KEY"), values.get(f"T212_{acct}_SECRET")
        if key and secret:
            store.save_credentials(c, uid, acct, key, secret)
            saved.append(acct)
    if values.get("ICICI_API_KEY") and values.get("ICICI_API_SECRET"):
        store.save_credentials(c, uid, "ICICI", values["ICICI_API_KEY"], values["ICICI_API_SECRET"])
        saved.append("ICICI")
    if values.get("NTFY_TOPIC"):
        store.save_ntfy_topic(c, uid, values["NTFY_TOPIC"])
        saved.append("ntfy topic")
    print(f"Imported for {args.username}: {', '.join(saved) or 'nothing found'}.")
    if saved:
        print(f"Now delete the keys from {args.path}, or keep the file out of backups and git.")


def cmd_disable(args, disabled):
    c = conn()
    uid = user_or_exit(c, args.username)
    c.execute("UPDATE users SET is_disabled=? WHERE id=?", (1 if disabled else 0, uid))
    c.commit()
    print(f"{args.username} {'disabled' if disabled else 'enabled'}. The tracker skips disabled users.")


def cmd_list_users(_args):
    c = conn()
    rows = c.execute(
        "SELECT u.id, u.username, u.is_disabled, COALESCE((SELECT GROUP_CONCAT(account) FROM credentials"
        " WHERE user_id=u.id), ''), (SELECT COUNT(*) FROM user_settings s WHERE s.user_id=u.id"
        " AND s.ntfy_topic_enc IS NOT NULL) FROM users u ORDER BY u.id").fetchall()
    print(f"{'id':<4}{'username':<20}{'state':<10}{'accounts':<16}topic")
    for uid, name, dis, accts, topic in rows:
        print(f"{uid:<4}{name:<20}{'disabled' if dis else 'active':<10}{accts or '-':<16}{'yes' if topic else 'no'}")


def cmd_create_demo_user(args):
    from t212tracker.application import demo
    c = conn()
    source = user_or_exit(c, args.source)
    try:
        uid, holdings = demo.create(c, args.username, source, args.invested, args.profit, args.replace)
    except ValueError as e:
        sys.exit(str(e))
    done = "Rebuilt the portfolio of" if args.replace else "Created"
    print(f"{done} demo user {args.username} (id {uid}) with {len(holdings)} holdings,"
          f" {args.invested:,.0f} invested and {args.profit:+,.0f} profit at today's prices:")
    for sym, acct, qty in holdings:
        print(f"  {acct:<7}{sym:<8}{qty}")
    print(f"Only prices come from {args.source}; quantities and buy prices are made up.")
    if not args.replace:
        print(f"Temporary password: {store.DEFAULT_PASSWORD}  (changed at first login)")


def cmd_refresh_news(_args):
    from t212tracker.application import news
    c = conn()
    failed = news.refresh(c)
    n = c.execute("SELECT COUNT(*) FROM news").fetchone()[0]
    print(f"News refreshed: {n} headlines stored." + (f" Skipped: {', '.join(failed)}" if failed else ""))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen-key")
    g.add_argument("--write", action="store_true", help="write to MASTER_KEY_FILE instead of printing")
    g.add_argument("--force", action="store_true", help="overwrite an existing key file (loses access to stored secrets)")
    sub.add_parser("init-db")
    dm = sub.add_parser("create-demo-user", help="a made-up portfolio for demos, priced from another user's tracking")
    dm.add_argument("username")
    dm.add_argument("--from", dest="source", required=True, help="user whose tracked prices the demo follows")
    dm.add_argument("--invested", type=float, default=32500, help="what the demo holdings cost, in GBP (default 32500)")
    dm.add_argument("--profit", type=float, default=58493, help="their profit/loss today, in GBP (default 58493)")
    dm.add_argument("--replace", action="store_true", help="rebuild an existing demo user's holdings, keeping its login")
    dm.set_defaults(fn=cmd_create_demo_user)
    sub.add_parser("refresh-news", help="collect headlines and market levels for the Trends tab now").set_defaults(fn=cmd_refresh_news)
    for name, fn in (("create-user", cmd_create_user), ("set-password", cmd_set_password),
                     ("reset-password", cmd_reset_password), ("delete-user", cmd_delete_user),
                     ("set-topic", cmd_set_topic), ("test-push", cmd_test_push),
                     ("set-icici-session", cmd_set_icici_session),
                     ("disable-user", lambda a: cmd_disable(a, True)),
                     ("enable-user", lambda a: cmd_disable(a, False))):
        sp = sub.add_parser(name)
        sp.add_argument("username")
        sp.set_defaults(fn=fn)
    sa = sub.add_parser("set-account")
    sa.add_argument("username")
    sa.add_argument("account", choices=store.ACCOUNTS)
    sa.set_defaults(fn=cmd_set_account)
    ih = sub.add_parser("import-history")
    ih.add_argument("username")
    ih.add_argument("path", help="an old tracker.db file on the server")
    ih.set_defaults(fn=cmd_import_history)
    ie = sub.add_parser("import-env")
    ie.add_argument("username")
    ie.add_argument("path", nargs="?", default=".env")
    ie.set_defaults(fn=cmd_import_env)
    sub.add_parser("list-users").set_defaults(fn=cmd_list_users)

    args = p.parse_args(argv)
    if args.cmd == "gen-key":
        return cmd_gen_key(args)
    if args.cmd == "init-db":
        return cmd_init_db(args)
    if args.cmd == "list-users":
        return cmd_list_users(args)
    return args.fn(args)


if __name__ == "__main__":
    try:
        main()
    except vault.VaultError as e:
        sys.exit(str(e))
