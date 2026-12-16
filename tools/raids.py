#!/usr/bin/env python3
"""
Raid sign-ups from Raid-Helper (Discord bot) -> data/raids.json for the dashboard's Raids tab.

Needs only Python 3.8+ (no installs). Set these first (GitHub: Settings > Secrets and variables > Actions):
  RAIDHELPER_SERVER_ID   your Discord server ID (secret or variable)
  RAIDHELPER_API_KEY     from typing /apikey in your Discord server (secret)
  RAID_DISCORD_INVITE    optional: a never-expiring invite link, shown as a Join button (variable)

The file is only rewritten when a raid or a sign-up changes, so the repo doesn't get a commit every run.
Discord user IDs are dropped: the page only ever sees names, class, spec, role and status.
"""
import json, os, re, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "data", "raids.json")
# Raid-Helper has moved hosts and API versions before; try the newest first and keep whichever answers
BASES = [
    "https://raid-helper.xyz/api/v4",
    "https://raid-helper.dev/api/v4",
    "https://raid-helper.dev/api/v3",
    "https://raid-helper.dev/api/v2",
]
KEEP_PAST_H = 3        # keep a raid on the page until 3 hours after it ends
KEEP_AHEAD_D = 45      # and up to 45 days ahead
STATUS_CLASSES = {"absence": "absent", "absent": "absent", "bench": "bench", "late": "late", "tentative": "tentative"}
TANK = {"protection", "guardian", "bear"}
HEAL = {"holy", "discipline", "restoration", "resto"}


def get(url, key=None, headers=None):
    h = {"User-Agent": "ping-ah-dashboard/1.0", "Accept": "application/json"}
    if key: h["Authorization"] = key
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def pick(d, *names, default=None):
    for n in names:
        if n in d and d[n] not in (None, ""): return d[n]
    return default


def role_of(cls, spec, role_name):
    r = (role_name or "").lower()
    if r.startswith("tank"): return "tank"
    if r.startswith("heal"): return "heal"
    if r in ("melee", "ranged", "dps"): return "dps"
    c, s = (cls or "").lower(), re.sub(r"\d+$", "", (spec or "")).lower()
    if c in ("tank", "tanks"): return "tank"
    if c in ("healer", "healers"): return "heal"
    if s in TANK: return "tank"
    if s in HEAL: return "heal"
    return "dps"


def clean_signup(s):
    cls = str(pick(s, "className", "classname", default="") or "")
    spec = re.sub(r"\d+$", "", str(pick(s, "specName", "specname", default="") or ""))
    role_name = pick(s, "roleName", "rolename", default="")
    status = str(pick(s, "status", default="primary") or "primary").lower()
    special = STATUS_CLASSES.get(cls.lower())
    if special:   # Raid-Helper files Absence/Bench/Late/Tentative as pseudo-classes
        state, cls = special, ""
        role = role_of("", spec, role_name) if spec or role_name else ""
    else:
        state = "in" if status == "primary" else ("bench" if status in ("secondary", "queued") else status)
        role = role_of(cls, spec, role_name)
    return {
        "name": str(pick(s, "name", default="?"))[:40],
        "class": cls, "spec": spec, "role": role, "state": state,
        "at": int(pick(s, "entryTime", "entrytime", default=0) or 0),
    }


def clean_event(e, server_id):
    eid = str(pick(e, "id", "eventId", "eventid", default=""))
    start = int(pick(e, "startTime", "starttime", "unixtime", default=0) or 0)
    end = int(pick(e, "endTime", "endtime", default=0) or 0) or start + 3 * 3600
    ch = str(pick(e, "channelId", "channelid", default="") or "")
    ups = [clean_signup(s) for s in (pick(e, "signUps", "signups", default=[]) or [])]
    ups.sort(key=lambda s: (s["at"], s["name"].lower()))
    desc = re.sub(r"\s+\n", "\n", str(pick(e, "description", default="") or "")).strip()
    return {
        "id": eid,
        "title": str(pick(e, "title", "displayTitle", default="Raid"))[:80],
        "leader": str(pick(e, "leaderName", "leadername", default="") or ""),
        "start": start, "end": end,
        "close": int(pick(e, "closeTime", "closetime", default=0) or 0),
        "desc": desc[:400],
        "url": f"https://discord.com/channels/{server_id}/{ch}/{eid}" if ch and eid else "",
        "web": f"https://raid-helper.dev/event/{eid}" if eid else "",
        "signups": [{k: v for k, v in s.items() if k != "at"} for s in ups],
    }


def fetch_events(server_id, key):
    last = None
    for base in BASES:
        try:
            events, page, pages = [], 1, 1
            while page <= pages and page <= 10:
                d = get(f"{base}/servers/{server_id}/events", key, {"IncludeSignUps": "true", "Page": str(page)})
                if isinstance(d, list):
                    events += d; break
                events += d.get("postedEvents") or d.get("events") or []
                pages = int(d.get("pages") or 1); page += 1
            print(f"Raid-Helper: {base} answered with {len(events)} event(s)")
            return base, events
        except urllib.error.HTTPError as err:
            last = f"{base}: HTTP {err.code}"
            if err.code in (401, 403): print(f"{last} (is RAIDHELPER_API_KEY right? Type /apikey in Discord to see it)")
        except Exception as err:  # host gone, bad JSON, timeout
            last = f"{base}: {err}"
        print("  tried", last)
    raise SystemExit(f"No Raid-Helper endpoint answered. Last error: {last}")


def main():
    server_id = (os.environ.get("RAIDHELPER_SERVER_ID") or "").strip()
    key = (os.environ.get("RAIDHELPER_API_KEY") or "").strip()
    invite = (os.environ.get("RAID_DISCORD_INVITE") or "").strip()
    if not server_id or not key:
        print("RAIDHELPER_SERVER_ID / RAIDHELPER_API_KEY not set yet; nothing to do.")
        return 0
    base, raw = fetch_events(server_id, key)
    now = int(time.time())
    events = []
    for e in raw:
        # some API versions leave sign-ups out of the list; the single-event read is public
        if not (pick(e, "signUps", "signups") or []) and int(pick(e, "signUpCount", "signupcount", default=0) or 0):
            try: e = {**e, **get(f"{base}/events/{pick(e, 'id', 'eventId')}")}
            except Exception as err: print("  couldn't read sign-ups for", pick(e, "id"), err)
        ev = clean_event(e, server_id)
        if ev["end"] + KEEP_PAST_H * 3600 < now or ev["start"] > now + KEEP_AHEAD_D * 86400: continue
        events.append(ev)
    events.sort(key=lambda ev: ev["start"])
    body = {"invite": invite, "events": events}
    try:
        with open(OUT, encoding="utf-8") as f: old = json.load(f)
    except Exception:
        old = {}
    if {"invite": old.get("invite", ""), "events": old.get("events", [])} == body:
        print(f"No change ({len(events)} raid(s) on the page).")
        return 0
    body = {"changed": now, **body}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(body, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Wrote {len(events)} raid(s), {sum(len(e['signups']) for e in events)} sign-up(s) to data/raids.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
