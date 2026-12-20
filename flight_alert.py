"""
Flight price alert: Kozhikode (CCJ) / Kochi (COK) -> Delhi (DEL)

Checks Google Flights prices (via SerpApi) for each route on the travel date,
remembers the lowest fare seen so far, and when the fare drops it sends:
  * a push notification to your phone (ntfy app - free, no account needed)
  * an email to your Gmail (via Gmail SMTP + App Password)

Only uses the Python standard library - no pip install needed.

Usage:
  python flight_alert.py               # normal check (run this on a schedule)
  python flight_alert.py --test-alert  # send a test notification to phone + Gmail
  python flight_alert.py --mock        # run with fake prices (no API call) to try the logic
"""

import argparse
import datetime as dt
import json
import os
import smtplib
import sys
import urllib.error
import urllib.parse
import urllib.request
from email.mime.text import MIMEText
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_FILE = Path(os.environ["STATE_PATH"]) if os.environ.get("STATE_PATH") else HERE / "state.json"
CONFIG_FILE = HERE / "config.env"


# --------------------------------------------------------------------------- config
def load_config() -> dict:
    """Read config.env (KEY=VALUE lines); real environment variables win."""
    cfg = {}
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    for k in list(cfg) + [
        "SERPAPI_KEY", "ORIGINS", "DESTINATION", "TRAVEL_DATE", "TRAVEL_DATES", "CURRENCY",
        "SLOW_UNTIL", "SLOW_EVERY_HOURS",
        "TARGET_PRICE", "MIN_DROP", "NTFY_TOPIC", "GMAIL_ADDRESS",
        "GMAIL_APP_PASSWORD", "ALERT_EMAIL_TO", "EMAIL_VIA", "NTFY_TOKEN",
    ]:
        v = os.environ.get(k, "").replace("﻿", "").strip()
        if v:
            cfg[k] = v
    cfg.setdefault("ORIGINS", "CCJ,COK")
    cfg.setdefault("DESTINATION", "DEL")
    cfg.setdefault("TRAVEL_DATE", "2027-01-22")
    cfg.setdefault("CURRENCY", "INR")
    cfg.setdefault("MIN_DROP", "100")
    cfg.setdefault("TRAVEL_DATES", cfg["TRAVEL_DATE"])
    return cfg


def travel_dates(cfg: dict) -> list[str]:
    """All travel dates from config, sorted; e.g. 2027-01-19,2027-01-20,2027-01-22."""
    return sorted({d.strip() for d in cfg["TRAVEL_DATES"].split(",") if d.strip()})


AIRPORT_NAMES = {"CCJ": "Kozhikode", "COK": "Kochi", "DEL": "Delhi"}


def name(code: str) -> str:
    return f"{AIRPORT_NAMES.get(code, code)} ({code})"


# --------------------------------------------------------------------------- prices
def fetch_flights(cfg: dict, origin: str, date: str) -> list[dict]:
    """Return a list of {price, airline, flight_no, depart, arrive, duration, stops}."""
    params = {
        "engine": "google_flights",
        "departure_id": origin,
        "arrival_id": cfg["DESTINATION"],
        "outbound_date": date,
        "type": "2",  # one-way
        "currency": cfg["CURRENCY"],
        "hl": "en",
        "gl": "in",
        "api_key": cfg["SERPAPI_KEY"],
    }
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=60) as r:
        data = json.load(r)
    if "error" in data:
        raise RuntimeError(f"SerpApi error for {origin} on {date}: {data['error']}")

    results = []
    for opt in data.get("best_flights", []) + data.get("other_flights", []):
        if "price" not in opt or not opt.get("flights"):
            continue
        legs = opt["flights"]
        results.append({
            "price": int(opt["price"]),
            "airline": " + ".join(dict.fromkeys(l.get("airline", "?") for l in legs)),
            "flight_no": ", ".join(l.get("flight_number", "") for l in legs),
            "depart": legs[0].get("departure_airport", {}).get("time", ""),
            "arrive": legs[-1].get("arrival_airport", {}).get("time", ""),
            "duration_min": opt.get("total_duration"),
            "stops": len(legs) - 1,
        })
    return sorted(results, key=lambda f: f["price"])


def mock_flights(origin: str, date: str = "") -> list[dict]:
    import random
    base = 5200 if origin == "CCJ" else 4700
    return sorted(
        [{
            "price": base + random.randint(-900, 900),
            "airline": random.choice(["IndiGo", "Air India", "Air India Express", "Akasa Air"]),
            "flight_no": f"6E {random.randint(100, 999)}",
            "depart": "2027-01-22 06:10", "arrive": "2027-01-22 09:35",
            "duration_min": 205, "stops": 0,
        } for _ in range(4)],
        key=lambda f: f["price"],
    )


# --------------------------------------------------------------------------- notify
def email_via_ntfy(cfg: dict) -> bool:
    return cfg.get("EMAIL_VIA", "").strip().lower() == "ntfy"


def send_phone(cfg: dict, title: str, body: str, high: bool = True) -> None:
    """Push to the ntfy app; with EMAIL_VIA=ntfy, ntfy also emails the alert."""
    topic = cfg.get("NTFY_TOPIC")
    if not topic:
        print("  (phone) NTFY_TOPIC not set - skipping push")
        return
    origin = cfg["ORIGINS"].split(",")[0].strip()
    link = ("https://www.google.com/travel/flights?q=" + urllib.parse.quote(
        f"one way flights from {origin} to {cfg['DESTINATION']} on {travel_dates(cfg)[0]}"))
    headers = {
        "Title": title.encode("ascii", "ignore").decode(),
        "Priority": "high" if high else "default",
        "Tags": "airplane,chart_with_downwards_trend",
        "Click": link,
    }
    if cfg.get("NTFY_TOKEN"):
        headers["Authorization"] = f"Bearer {cfg['NTFY_TOKEN']}"
    email_to = cfg.get("ALERT_EMAIL_TO") or cfg.get("GMAIL_ADDRESS")
    if email_via_ntfy(cfg) and email_to:
        headers["Email"] = email_to

    def post(h):
        req = urllib.request.Request(
            f"https://ntfy.sh/{topic}", data=body.encode("utf-8"), headers=h, method="POST")
        urllib.request.urlopen(req, timeout=30).read()

    try:
        post(headers)
    except urllib.error.HTTPError as e:
        if "Email" not in headers:
            raise
        # ntfy refused the email part (e.g. no account / limit reached): still push to phone
        print(f"  (email) ntfy refused email: {e.read().decode(errors='ignore')[:160]}")
        headers.pop("Email")
        post(headers)
    print("  (phone) push sent" + (" + email via ntfy" if "Email" in headers else ""))


def send_email(cfg: dict, subject: str, body: str) -> None:
    if email_via_ntfy(cfg):
        return  # ntfy already emailed it in send_phone
    user, pw = cfg.get("GMAIL_ADDRESS"), cfg.get("GMAIL_APP_PASSWORD")
    if not user or not pw:
        print("  (gmail) GMAIL_ADDRESS / GMAIL_APP_PASSWORD not set - skipping email")
        return
    to = cfg.get("ALERT_EMAIL_TO") or user
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw.replace(" ", ""))
        s.send_message(msg)
    print(f"  (gmail) email sent to {to}")


def notify(cfg: dict, title: str, body: str) -> None:
    for fn in (lambda: send_phone(cfg, title, body), lambda: send_email(cfg, title, body)):
        try:
            fn()
        except Exception as e:  # one channel failing shouldn't block the other
            print(f"  notification failed: {e}")


# --------------------------------------------------------------------------- main
def fmt_flight(f: dict, cur: str) -> str:
    dur = f"{f['duration_min'] // 60}h{f['duration_min'] % 60:02d}m" if f.get("duration_min") else ""
    stops = "non-stop" if f["stops"] == 0 else f"{f['stops']} stop(s)"
    return (f"{cur} {f['price']:,}  {f['airline']} {f['flight_no']}  "
            f"{f['depart'][-5:]} -> {f['arrive'][-5:]}  {dur} {stops}")


def due(cfg: dict, prev: dict, now: dt.datetime) -> bool:
    """Quota saver: until SLOW_UNTIL, check each route/date only every SLOW_EVERY_HOURS."""
    slow_until = cfg.get("SLOW_UNTIL")
    if not slow_until or now.date() > dt.date.fromisoformat(slow_until) or not prev.get("checked_at"):
        return True
    every = float(cfg.get("SLOW_EVERY_HOURS") or 24)
    last = dt.datetime.strptime(prev["checked_at"], "%Y-%m-%d %H:%M")
    return (now - last).total_seconds() >= (every - 1) * 3600  # 1h slack for task timing


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-alert", action="store_true", help="send a test notification")
    ap.add_argument("--mock", action="store_true", help="use fake prices, no API call")
    ap.add_argument("--check-only", action="store_true",
                    help="look up real prices but send no alerts and save nothing")
    ap.add_argument("--force", action="store_true",
                    help="check every date now, ignoring the quota-saving schedule")
    args = ap.parse_args()
    cfg = load_config()
    cur = cfg["CURRENCY"]
    dest = cfg["DESTINATION"]

    if args.test_alert:
        notify(cfg, "Flight alert test",
               "If you can read this, alerts for your CCJ/COK -> DEL trip are working.")
        return 0

    now_dt = dt.datetime.now()
    dates = [d for d in travel_dates(cfg) if dt.date.fromisoformat(d) >= now_dt.date()]
    if not dates:
        print("All travel dates have passed - nothing to check. You can delete the scheduled task.")
        return 0
    if not args.mock and not cfg.get("SERPAPI_KEY"):
        print("SERPAPI_KEY is missing - add it to config.env (see README.md).")
        return 1

    state_file = HERE / "state.mock.json" if args.mock else STATE_FILE
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    # Older versions tracked one date with keys like "CCJ-DEL": move them to "CCJ-DEL-<date>".
    for key in [k for k in state if k.count("-") == 1]:
        state.setdefault(f"{key}-{cfg['TRAVEL_DATE']}", state[key])
        del state[key]

    target = int(cfg["TARGET_PRICE"]) if cfg.get("TARGET_PRICE") else None
    min_drop = int(cfg["MIN_DROP"])
    now = now_dt.strftime("%Y-%m-%d %H:%M")
    print(f"=== check {now}{' (manual)' if args.force else ''} ===")
    alerts, drops = [], []
    origins = [o.strip().upper() for o in cfg["ORIGINS"].split(",") if o.strip()]

    for date in dates:
        for origin in origins:
            route = f"{origin}-{dest}-{date}"
            prev = state.get(route, {})
            if not (args.force or args.mock or args.check_only or due(cfg, prev, now_dt)):
                print(f"[{route}] skipped (quota saver; last checked {prev.get('checked_at')})")
                continue
            try:
                flights = mock_flights(origin, date) if args.mock else fetch_flights(cfg, origin, date)
            except Exception as e:
                print(f"[{route}] could not fetch prices: {e}")
                continue
            if not flights:
                print(f"[{route}] no flights found")
                continue

            best = flights[0]
            lowest, last = prev.get("lowest"), prev.get("last")
            print(f"[{route}] now {cur} {best['price']:,} | last {last} | lowest seen {lowest}")

            reasons = []
            if lowest is None:
                reasons.append("tracking started")
            elif best["price"] <= lowest - min_drop:
                reasons.append(f"new lowest price (was {cur} {lowest:,}, down {cur} {lowest - best['price']:,})")
            elif last is not None and best["price"] <= last - min_drop:
                reasons.append(f"price dropped since last check (was {cur} {last:,})")
            if target and best["price"] <= target and prev.get("target_hit_at") != best["price"]:
                reasons.append(f"at or below your target of {cur} {target:,}")
                prev["target_hit_at"] = best["price"]

            if reasons:
                if "tracking started" not in reasons:
                    drops.append(best["price"])
                top3 = "\n".join("  " + fmt_flight(f, cur) for f in flights[:3])
                alerts.append(
                    f"{name(origin)} -> {name(dest)} on {dt.date.fromisoformat(date):%a %d %b}\n"
                    f"Cheapest now: {cur} {best['price']:,}  ({'; '.join(reasons)})\n"
                    f"Top options:\n{top3}"
                )

            state[route] = {
                **prev,
                "last": best["price"],
                "lowest": best["price"] if lowest is None else min(lowest, best["price"]),
                "checked_at": now,
                "history": (prev.get("history", []) + [[now, best["price"]]])[-200:],
                "top": flights[:3],
                **({"last_alert": {"at": now, "price": best["price"], "why": "; ".join(reasons)}}
                   if reasons else {}),
            }

    if not args.check_only:
        state_file.write_text(json.dumps(state, indent=2))

    if alerts:
        if drops:
            title = f"Flight price drop: Delhi from {cur} {min(drops):,}"
        else:
            title = "Flight tracking started for new dates"
        body = "\n\n".join(alerts) + f"\n\nChecked {now}. Book: https://www.google.com/travel/flights"
        print("\nAlert:\n" + body)
        if args.mock or args.check_only:
            print("\n(test run: no alerts sent)")
        else:
            notify(cfg, title, body)
    else:
        print("No price drop - no alert sent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
