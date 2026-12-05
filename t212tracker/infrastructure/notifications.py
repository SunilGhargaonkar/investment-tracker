"""Push notifications through ntfy. Each user has their own topic."""
import requests

from t212tracker import config


def notify(title, body, urgent=False, topic=None, who=""):
    """Push to one user's ntfy topic. Without a topic nothing is sent. `who` labels the log lines."""
    print(f"\n*** {who} {title}\n{body}\n")
    if not topic:
        print(f"{who} push skipped: no ntfy topic set for this user")
        return
    try:
        r = requests.post(
            f"{config.NTFY_SERVER}/{topic}",
            data=body.encode("utf-8"),
            headers={
                "Title": title,  # keep ASCII
                "Priority": "urgent" if urgent else "default",
                "Tags": "rotating_light" if urgent else "chart_with_downwards_trend",
            },
            timeout=10,
        )
        r.raise_for_status()
        print(f"{who} push sent to ntfy (HTTP {r.status_code})")
    except requests.RequestException as e:
        print(f"{who} notification failed: {e}")
