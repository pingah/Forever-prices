#!/usr/bin/env python3
"""
AH deal alerts for the Discord server's #ah-deals channel.

Runs after each price pull. At most every DEALS_EVERY_H hours (default 6) it compares the newest
snapshot with the median of the last 7 days and posts one card: the items that are cheap right now
(buy) and the items selling well above normal (sell). Each item links to its chart on the dashboard.

Needs only Python 3.8+. Set DISCORD_WEBHOOK_DEALS (GitHub secret) to the #ah-deals webhook URL.
  python tools/discord_deals.py            post if it's time
  python tools/discord_deals.py --dry-run  print the card, post nothing, don't touch the state file
  python tools/discord_deals.py --force    post now even if the last post was recent
"""
import json, os, statistics, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
HIST = os.path.join(ROOT, "history")
STATE = os.path.join(ROOT, "data", "discord.json")
DASH = "https://pingah.github.io/Forever-prices/dashboard/"

EVERY_H = float(os.environ.get("DEALS_EVERY_H") or 6)
DAYS = 7
MIN_SNAPS = 15          # need this many past snapshots of an item to trust its "normal" price
MIN_MEDIAN = 5000       # ignore items normally under 50s
MIN_QTY = 3             # current listing must have at least this many up
MIN_MED_QTY = 8         # and normally this many: traded goods, not one-off greens
BUY_AT = 0.75           # 25%+ under the 7-day median
SELL_AT = 1.35          # 35%+ over it
MAX_RATIO = 5           # anything wilder is a data glitch or a one-off troll listing
TOP = 5


def money(c):
    c = int(round(c)); g, s, cc = c // 10000, (c // 100) % 100, c % 100
    if g >= 100: return f"{g:,}g"
    if g: return f"{g}g {s}s" if s else f"{g}g"
    return (f"{s}s {cc}c" if cc else f"{s}s") if s else f"{cc}c"


def relevant():
    """Crafting mats plus consumables and reagents people make: the stuff gold-makers actually flip."""
    try: prof = json.load(open(os.path.join(ROOT, "data", "recipes.json"), encoding="utf-8"))["professions"]
    except Exception: return None
    keep = set()
    for pname, recs in prof.items():
        for r in recs:
            keep.update((r.get("mats") or {}).keys())
            if pname in ("Alchemy", "Cooking", "First Aid") or (r.get("cat") or "").lower().startswith("reagent"):
                if r.get("item"): keep.add(r["item"])
    return keep


def load(rel):
    with open(os.path.join(HIST, rel), encoding="utf-8") as f: return json.load(f)


def deals():
    snaps = json.load(open(os.path.join(HIST, "index.json"), encoding="utf-8"))["snaps"]
    if len(snaps) < MIN_SNAPS + 1: return None, [], []
    latest = snaps[-1]
    cut = (datetime.fromisoformat(latest["at"].replace("Z", "+00:00")) - timedelta(days=DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    past = [s for s in snaps[:-1] if s["at"] >= cut]
    prices, qtys = {}, {}
    for s in past:
        try: p = load(s["f"])["p"]
        except Exception: continue
        for name, (price, q) in p.items():
            if price and price > 0:
                prices.setdefault(name, []).append(price); qtys.setdefault(name, []).append(q or 0)
    now = load(latest["f"])["p"]
    keep = relevant()
    buys, sells = [], []
    for name, (price, q) in now.items():
        hist = prices.get(name)
        if keep is not None and name not in keep: continue
        if not price or not hist or len(hist) < MIN_SNAPS or (q or 0) < MIN_QTY: continue
        med = statistics.median(hist)
        if med < MIN_MEDIAN or statistics.median(qtys[name]) < MIN_MED_QTY: continue
        r = price / med
        if r <= BUY_AT and 1 / r <= MAX_RATIO: buys.append((r, name, price, med))
        elif SELL_AT <= r <= MAX_RATIO: sells.append((r, name, price, med))
    buys.sort(); sells.sort(reverse=True)
    return latest["at"], buys[:TOP], sells[:TOP]


def line(name, price, med):
    pct = round((price / med - 1) * 100)
    link = DASH + "?item=" + urllib.parse.quote(name) + "#history"
    return f"**[{name}]({link})** {money(price)} ({'+' if pct > 0 else ''}{pct}% vs usual {money(med)})"


def card(at, buys, sells):
    fields = []
    if buys: fields.append({"name": "📉 Cheap right now", "value": "\n".join(line(n, p, m) for _, n, p, m in buys)[:1024]})
    if sells: fields.append({"name": "📈 Selling high", "value": "\n".join(line(n, p, m) for _, n, p, m in sells)[:1024]})
    return {
        "username": "PingAh and Pals",
        "embeds": [{
            "title": "AH deals: US Horde PvP",
            "url": DASH,
            "color": 0xE6B84A,
            "description": "Compared with each item's usual price over the last 7 days. Click an item for its chart.",
            "fields": fields,
            "footer": {"text": "Prices move fast, so check in game before you buy."},
            "timestamp": at,
        }],
    }


def main():
    dry, force = "--dry-run" in sys.argv, "--force" in sys.argv
    hook = (os.environ.get("DISCORD_WEBHOOK_DEALS") or "").strip()
    if not hook and not dry:
        print("DISCORD_WEBHOOK_DEALS not set; skipping deal alerts."); return 0
    try: state = json.load(open(STATE, encoding="utf-8"))
    except Exception: state = {}
    last = state.get("deals_at", 0)
    if not (dry or force) and time.time() - last < EVERY_H * 3600:
        print(f"Last deal post was {(time.time() - last) / 3600:.1f}h ago; next after {EVERY_H:g}h."); return 0
    at, buys, sells = deals()
    if not (buys or sells):
        print("No standout deals this time."); return 0
    body = card(at, buys, sells)
    if dry:
        print(json.dumps(body, indent=1, ensure_ascii=False)); return 0
    req = urllib.request.Request(hook + "?wait=true", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ping-ah-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r: print("Posted deals card:", r.status)
    state["deals_at"] = int(time.time())
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(state, open(STATE, "w", encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
