#!/usr/bin/env python3
"""
AH deal alerts for the Discord server's #ah-deals channel.

Runs after each hourly price pull, but only posts at 7am, 12pm and 5pm Brisbane time (one card per slot).
Each card can hold up to six kinds of alert, each with its own colour:

  🔥 Fresh dips       cheap vs BOTH its last 7 days and its last 24 hours (a sudden drop, not a slide)
  💰 Selling high     well above its usual week, so list what you have
  🛒 Sold out         normally well stocked, now one or none listed
  ⚗️ Craft flips       crafting it is unusually profitable right now (mats cheap or product dear)
  🛡️ Gear bargains     BoE gear well under its usual price
  📊 Market shifts    a whole market has moved (crashed or spiked over the last day); mentioned once

It remembers what it posted (data/discord.json) and won't repeat an item within 24 hours unless the
price has moved at least another 10%. Market shifts are mentioned once every 3 days at most.

Needs only Python 3.8+.
  DISCORD_WEBHOOK_DEALS   the #ah-deals webhook URL (GitHub secret)
  DISCORD_DEALS_ROLE      optional: the @deals role's ID; big deals (about 25g+ of value) ping it
  python tools/discord_deals.py            post if it's one of the three slots and not done yet
  python tools/discord_deals.py --dry-run  print the card, post nothing, don't touch the state file
  python tools/discord_deals.py --force    post now regardless of the time
"""
import json, os, statistics, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
HIST = os.path.join(ROOT, "history")
STATE = os.path.join(ROOT, "data", "discord.json")
DASH = "https://pingah.github.io/Forever-prices/dashboard/"
BRIS = timezone(timedelta(hours=10))   # Brisbane has no daylight saving
SLOTS = (7, 12, 17)                     # post at 7am, 12pm and 5pm
LATE_H = 2                              # a run up to 2 hours late still counts for its slot

MIN_SNAPS = 15          # past snapshots needed to trust an item's usual price
MIN_MEDIAN = 5000       # mats and consumables normally under 50s are noise
MIN_MED_QTY = 8         # traded goods, not one-offs
CUT = 0.05              # AH cut
REPEAT_H = 24           # don't repeat an item within this long...
REPEAT_MOVE = 0.10      # ...unless it moved at least this much further
SHIFT_REPEAT_H = 72
PING_GOLD = 25 * 10000  # deals worth about this much ping the @deals role


def money(c):
    c = int(round(c)); neg = c < 0; c = abs(c); g, s, cc = c // 10000, (c // 100) % 100, c % 100
    out = f"{g:,}g" if g >= 100 else (f"{g}g {s}s" if s else f"{g}g") if g else ((f"{s}s {cc}c" if cc else f"{s}s") if s else f"{cc}c")
    return ("−" if neg else "") + out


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


def chart(name):
    return DASH + "?item=" + urllib.parse.quote(name) + "#history"


def series():
    """Per item: 7-day and 24-hour median price and median quantity, plus the latest snapshot."""
    snaps = json.load(open(os.path.join(HIST, "index.json"), encoding="utf-8"))["snaps"]
    latest = snaps[-1]
    end = datetime.fromisoformat(latest["at"].replace("Z", "+00:00"))
    c7 = (end - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    c1 = (end - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    p7, p1, q7 = {}, {}, {}
    for s in snaps[:-1]:
        if s["at"] < c7: continue
        try: p = load(s["f"])["p"]
        except Exception: continue
        day = s["at"] >= c1
        for name, (price, q) in p.items():
            if not price or price <= 0: continue
            p7.setdefault(name, []).append(price); q7.setdefault(name, []).append(q or 0)
            if day: p1.setdefault(name, []).append(price)
    stats = {}
    for name, v in p7.items():
        if len(v) < MIN_SNAPS: continue
        stats[name] = {"m7": statistics.median(v), "m1": statistics.median(p1[name]) if len(p1.get(name, [])) >= 4 else None,
                       "q7": statistics.median(q7[name]), "n": len(v)}
    return latest["at"], load(latest["f"])["p"], stats


def craft_costs(prices):
    """Cheapest way to make each crafted item right now: AH or vendor mats; None if a mat has no price."""
    try:
        prof = json.load(open(os.path.join(ROOT, "data", "recipes.json"), encoding="utf-8"))["professions"]
        vend = json.load(open(os.path.join(ROOT, "data", "vendor.json"), encoding="utf-8"))
    except Exception: return {}
    out = {}
    for pname, recs in prof.items():
        for r in recs:
            item, mats = r.get("item"), r.get("mats") or {}
            if not item or not mats or r.get("name", "").startswith("Transmute"): continue
            cost = 0
            for m, q in mats.items():
                ah = (prices.get(m) or [None])[0]
                v = vend.get(m)
                unit = min(x for x in (ah, v) if x) if (ah or v) else None
                if unit is None: cost = None; break
                cost += unit * q
            if cost is None: continue
            per = cost / (r.get("qty") or 1)
            if item not in out or per < out[item][0]: out[item] = (per, pname, r.get("trainer", False), r.get("spec"))
    return out


def load_rates():
    """Units sold a day per item over the last 7 days, from data/sales.json (tools/sales.py). Empty if too new."""
    try:
        d = json.load(open("data/sales.json"))
    except (OSError, ValueError):
        return {}
    days = sorted(d.get("days", {}))[-7:]
    hours = sum(d.get("hours", {}).get(x, 0) for x in days)
    if hours < 48: return {}
    tot = {}
    for x in days:
        for n, v in d["days"][x].items(): tot[n] = tot.get(n, 0) + v[0]
    return {n: u / hours * 24 for n, u in tot.items()}


RATES = load_rates()


def rate(name):
    """None when sales aren't known yet; otherwise units a day (0 if none seen in a week)."""
    return RATES.get(name, 0.0) if RATES else None


def speed(name):
    """Score weight: fast sellers count more, slow ones less, unknown in between."""
    r = rate(name)
    return 0.6 if r is None else max(0.25, min(1.5, r / 20))


def slow(name, floor=2):
    r = rate(name)
    return r is not None and r < floor


def sells(name):
    r = rate(name)
    if r is None: return ""
    v = round(r, -1) if r >= 100 else round(r) if r >= 10 else round(r, 1)
    return f" · ~{v:,g}/day sold" if r >= 1 else " · under 1 sold a day"


def find(now, stats, keep, gear):
    dips, highs, sold, shifts, flips, gearb = [], [], [], [], [], []
    for name, st in stats.items():
        cur = now.get(name)
        price, qty = (cur[0], cur[1] or 0) if cur else (None, 0)
        is_gear = name in gear
        if keep is not None and name not in keep and not is_gear: continue
        m7, m1 = st["m7"], st["m1"]
        if is_gear:
            if price and m7 >= 50000 and price <= m7 * 0.7 and m7 - price >= 30000:
                gearb.append({"name": name, "price": price, "m7": m7, "save": m7 - price, "qty": qty, "score": m7 - price, "info": gear[name]})
            continue
        if m7 < MIN_MEDIAN or st["q7"] < MIN_MED_QTY: continue
        # sold out: normally well stocked, now one or none
        if st["q7"] >= 15 and qty <= 1:
            if slow(name, 1): continue
            sold.append({"name": name, "price": price, "m7": m7, "qty": qty, "q7": st["q7"], "score": m7 * min(st["q7"], 20)})
            continue
        if not price: continue
        r7 = price / m7
        # a whole market moved over the last day: report it as a shift, not a deal
        if m1 and (m1 <= m7 * 0.7 or m1 >= m7 * 1.4):
            shifts.append({"name": name, "m1": m1, "m7": m7, "price": price, "score": abs(m1 - m7) * min(st["q7"], 50)})
            continue
        if r7 <= 0.8 and (m1 is None or price <= m1 * 0.85) and r7 >= 0.2:
            save = m7 - price
            if not slow(name):  # a bargain you can't resell isn't much of a deal
                dips.append({"name": name, "price": price, "m7": m7, "save": save, "qty": qty, "score": save * min(qty, 10) * speed(name)})
        elif 1.35 <= r7 <= 5 and not slow(name):  # "list yours" only helps if it actually sells
            highs.append({"name": name, "price": price, "m7": m7, "qty": qty, "score": (price - m7) * min(st["q7"], 10) * speed(name)})
    # craft flips: profit now well above what this craft usually makes
    costs = craft_costs(now)
    for item, (cost, pname, trainer, spec) in costs.items():
        st, cur = stats.get(item), now.get(item)
        if not st or not cur or not cur[0] or st["q7"] < 3 or slow(item, 3): continue
        profit = cur[0] * (1 - CUT) - cost
        usual = st["m7"] * (1 - CUT) - cost
        if profit >= 20000 and profit >= cost * 0.3 and profit >= max(usual, 0) * 1.5 + 5000 and cur[0] <= st["m7"] * 2.5:
            flips.append({"name": item, "price": cur[0], "cost": cost, "profit": profit, "usual": usual, "prof": pname,
                          "trainer": trainer, "spec": spec, "score": profit * 5 * speed(item)})
    for lst in (dips, highs, sold, shifts, flips, gearb): lst.sort(key=lambda x: -x["score"])
    return dips, highs, sold, shifts, flips, gearb


def fresh(state, key, price, hours, rising=False):
    """True if this item wasn't posted recently, or its price moved at least REPEAT_MOVE further."""
    seen = state.get("seen", {}).get(key)
    if not seen: return True
    ts, old = seen
    if time.time() - ts >= hours * 3600: return True
    if not old or not price: return False
    return price >= old * (1 + REPEAT_MOVE) if rising else price <= old * (1 - REPEAT_MOVE)


def link(n): return f"**[{n}]({chart(n)})**"


def pct(a, b): p = round((a / b - 1) * 100); return f"{'+' if p > 0 else ''}{p}%"


def build(at, dips, highs, sold, shifts, flips, gearb, state):
    pick = lambda lst, kind, n, rising=False, hours=REPEAT_H: [x for x in lst if fresh(state, kind + ":" + x["name"], x.get("price") or x.get("m1"), hours, rising)][:n]
    dips, highs, sold = pick(dips, "dip", 5), pick(highs, "high", 4, True), pick(sold, "sold", 3)
    flips, gearb, shifts = pick(flips, "flip", 3, True), pick(gearb, "gear", 3), pick(shifts, "shift", 3, hours=SHIFT_REPEAT_H)
    embeds, posted, big = [], [], []
    def em(title, color, lines, desc=None):
        if lines: embeds.append({"title": title, "color": color, "description": ((desc + "\n") if desc else "") + "\n".join(lines)[:3900]})
    em("🔥 Fresh dips: buy", 0x4CC27F, [f"{link(x['name'])} {money(x['price'])} · {pct(x['price'], x['m7'])} vs usual {money(x['m7'])} · saves {money(x['save'])} each · {x['qty']} listed{sells(x['name'])}" for x in dips],
       "Cheap against both its week and its last day, so it's a fresh drop, not a slide.")
    em("💰 Selling high: list yours", 0xE6B84A, [f"{link(x['name'])} {money(x['price'])} · {pct(x['price'], x['m7'])} vs usual {money(x['m7'])}{sells(x['name'])}" for x in highs], "Only items that sell at least twice a day, so yours won't sit.")
    em("🛒 Sold out", 0x5B8DEF, [f"{link(x['name'])} {'none listed' if not x['qty'] else 'only 1 listed'} (usually about {round(x['q7'])}) · usual price {money(x['m7'])}" for x in sold],
       "Anyone holding these can name their price for a while.")
    em("⚗️ Craft flips", 0xB07CE8, [f"{link(x['name'])} sells {money(x['price'])}, mats {money(x['cost'])} → **{money(x['profit'])} profit** after the cut (usually {money(x['usual'])}) · {x['prof']}{' · trainer recipe' if x['trainer'] else ''}{' · ' + x['spec'] + ' only' if x['spec'] else ''}{sells(x['name'])}" for x in flips])
    em("🛡️ Gear bargains", 0x9AA5B1, [f"{link(x['name'])} {money(x['price'])} · {pct(x['price'], x['m7'])} vs usual {money(x['m7'])}{' · ' + x['info'] if x['info'] else ''}" for x in gearb], "Bind on Equip, so you can wear it or resell it.")
    em("📊 Market shifts", 0x7A8794, [f"{link(x['name'])} {'down' if x['m1'] < x['m7'] else 'up'} to about {money(x['m1'])} over the last day (week was {money(x['m7'])})" for x in shifts],
       "Whole markets that moved. These won't show as deals until they settle.")
    for kind, lst, rising in (("dip", dips, False), ("high", highs, True), ("sold", sold, False), ("flip", flips, True), ("gear", gearb, False), ("shift", shifts, False)):
        for x in lst: posted.append((kind + ":" + x["name"], x.get("price") or x.get("m1")))
    for x in dips:
        if x["save"] * min(x["qty"], 10) >= PING_GOLD: big.append(f"{x['name']} at {money(x['price'])} ({pct(x['price'], x['m7'])})")
    for x in gearb:
        if x["save"] >= PING_GOLD: big.append(f"{x['name']} at {money(x['price'])}")
    for x in flips:
        if x["profit"] * 5 >= PING_GOLD: big.append(f"{x['name']} craft flip, {money(x['profit'])} each")
    if not embeds: return None, posted
    embeds[0]["author"] = {"name": "AH deals: US Horde PvP", "url": DASH}
    embeds[-1]["footer"] = {"text": "Prices move fast, so check in game before you buy. Click any item for its chart."}
    embeds[-1]["timestamp"] = at
    body = {"username": "PingAh and Pals", "embeds": embeds[:10], "allowed_mentions": {"parse": []}}
    role = (os.environ.get("DISCORD_DEALS_ROLE") or "").strip()
    if big and role.isdigit():
        body["content"] = f"<@&{role}> Big one: " + "; ".join(big[:3])
        body["allowed_mentions"] = {"roles": [role]}
    return body, posted


def gear_names():
    try: d = json.load(open(os.path.join(ROOT, "data", "equip.json"), encoding="utf-8"))["items"]
    except Exception: return {}
    out = {}
    for x in d:
        if (x.get("bind") or "").startswith("Binds when picked") or not x.get("name") or (x.get("ilvl") or 0) < 50: continue
        st = x.get("stats") or {}
        bits = [f"{x.get('type')}" if x.get("type") else "", f"ilvl {x['ilvl']}" if x.get("ilvl") else "", f"level {x['req']}" if x.get("req") else ""]
        out[x["name"]] = " · ".join(b for b in bits if b)
    return out


INTRO = {"username": "PingAh and Pals", "allowed_mentions": {"parse": []}, "embeds": [{
    "title": "🆕 #ah-deals has been upgraded", "url": DASH, "color": 0xE6B84A,
    "description": "Deals now post at **7am, 12pm and 5pm** (Brisbane time), and only when there's something new. "
                   "Items won't repeat within 24 hours unless the price moves another 10%.\n\n"
                   "🔥 **Fresh dips**: cheap against both its week and its last day, so it's a real drop, not a falling market\n"
                   "💰 **Selling high**: time to list what you have\n"
                   "🛒 **Sold out**: normally well stocked, now one or none listed\n"
                   "⚗️ **Craft flips**: crafting it pays far more than usual right now\n"
                   "🛡️ **Gear bargains**: BoE gear well under its usual price\n"
                   "📊 **Market shifts**: a whole market that moved, mentioned once\n\n"
                   "Big ones will soon ping a **@deals** role you can opt into. Click any item for its price chart."}]}


def post(hook, body):
    req = urllib.request.Request(hook + "?wait=true", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ping-ah-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r: return r.status


def main():
    dry, force = "--dry-run" in sys.argv, "--force" in sys.argv
    if "--intro" in sys.argv:
        hook = (os.environ.get("DISCORD_WEBHOOK_DEALS") or "").strip()
        if dry or not hook: print(json.dumps(INTRO, indent=1, ensure_ascii=False))
        else: print("Posted intro:", post(hook, INTRO)); time.sleep(2)
    hook = (os.environ.get("DISCORD_WEBHOOK_DEALS") or "").strip()
    if not hook and not dry:
        print("DISCORD_WEBHOOK_DEALS not set; skipping deal alerts."); return 0
    try: state = json.load(open(STATE, encoding="utf-8"))
    except Exception: state = {}
    now_b = datetime.now(BRIS)
    slot = next((h for h in SLOTS if h <= now_b.hour < h + LATE_H + 1), None)
    key = f"{now_b:%Y-%m-%d}-{slot}"
    if not (dry or force):
        if slot is None: print(f"Not a posting slot ({now_b:%H:%M} Brisbane; posts at 7am, 12pm, 5pm)."); return 0
        if state.get("deals_slot") == key: print("Already posted this slot."); return 0
    at, now, stats = series()
    body, posted = build(at, *find(now, stats, relevant(), gear_names()), state)
    if dry:
        print(json.dumps(body, indent=1, ensure_ascii=False) if body else "Nothing new worth posting."); return 0
    if body:
        print("Posted deals card:", post(hook, body))
        seen = state.setdefault("seen", {})
        for k, p in posted: seen[k] = [int(time.time()), p]
        cutoff = time.time() - 7 * 86400
        state["seen"] = {k: v for k, v in seen.items() if v[0] >= cutoff}
    else:
        print("Nothing new worth posting this slot.")
    state["deals_slot"] = key
    state["deals_at"] = int(time.time())
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(state, open(STATE, "w", encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
