#!/usr/bin/env python3
"""
Scheduled posts for the Discord server's #gold-making channel.

  python tools/discord_daily.py farm     "What to farm today": opens the dashboard in a hidden browser and
                                         reads the same pick its Farming tab makes (level 60, any professions)
  python tools/discord_daily.py weekly   Weekly market recap: the biggest risers and fallers among mats and
                                         consumables over the last 7 days
  python tools/discord_daily.py craft    "Cost to level today": each crafting profession 1-300 at today's AH
                                         prices, read from the dashboard's Leveling tab (posts to #crafting-orders)
  python tools/discord_daily.py top      Most profitable crafts today (#crafting-orders)
  python tools/discord_daily.py raid     Raid bag cost per role today, with cheaper swaps (#raid-prep, DISCORD_WEBHOOK_RAID)
  add --dry-run to print the card instead of posting it

Needs DISCORD_WEBHOOK_GOLD (the #gold-making webhook URL), or DISCORD_WEBHOOK_CRAFT for "craft".
"farm" and "craft" also need Playwright:
  pip install playwright && python -m playwright install --with-deps chromium
"""
import json, os, statistics, sys, threading, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DASH = "https://pingah.github.io/Forever-prices/dashboard/"
sys.path.insert(0, HERE)
from discord_deals import money, relevant  # noqa: E402

# Runs inside the dashboard page: the same maths as its farmPick(), for a level 60 with no
# Skinning or Mining assumed and 300 Herbalism, returned as data instead of HTML.
FARM_JS = r"""() => {
  const lvl = 60, herb = 300;
  const pr = (m) => lastP[m.toLowerCase()];
  const tr = (m) => { const p = pr(m); return p ? trendFor(m.toLowerCase(), p.price) : null; };
  // every class's best farm, from the same FARMS list and farmValue() maths as the Farming tab (level 60, no
  // profession extras assumed), plus the open-world farms and which farms are paying more or less than usual
  const CLASSES = ["Druid", "Hunter", "Mage", "Paladin", "Priest", "Rogue", "Shaman", "Warlock", "Warrior"];
  const none = () => false, cutR = 0.05;
  const val = FARMS.filter(f => lvl >= f.lv - 1 && !f.need).map(f => {
    const v = farmValue(f, none, cutR);
    return { name: f.name, zone: f.zone, kind: f.kind, lv: [f.lv, 60], classes: f.classes, lo: v.lo, hi: v.hi, mid: v.mid, change: v.change, ah: v.ah,
             key: v.parts.slice(0, 3).map(x => ({ m: x.m, price: x.price, t: x.usual ? (x.price - x.usual) / x.usual : null })) };
  });
  const byClass = CLASSES.map(c => { const best = val.filter(x => !x.classes.length || x.classes.includes(c)).sort((a, b) => b.mid - a.mid)[0]; return best ? { c, name: best.name, mid: best.mid, kind: best.kind } : null; }).filter(Boolean);
  const open = val.filter(x => !x.classes.length).sort((a, b) => b.mid - a.mid);
  const movers = val.filter(x => Math.abs(x.change) >= 3).sort((a, b) => b.change - a.change);
  const spots = open;
  const herbs = FARM.filter(f => f.skill && herb >= f.skill && f.item !== "Black Lotus").map(f => ({ f, p: pr(f.item), t: tr(f.item) })).filter(x => x.p);
  const zones = {};
  for (const x of herbs) for (const z of x.f.where.split(",").map(z => z.replace(/^and /, "").trim())) {
    (zones[z] = zones[z] || { z, v: 0, herbs: [] }).v += x.p.price; zones[z].herbs.push({ m: x.f.item, price: x.p.price, t: x.t });
  }
  const best = Object.values(zones).sort((a, b) => b.v - a.v)[0] || null;
  if (best) best.herbs.sort((a, b) => b.price - a.price);
  const watch = [...new Set([...SPOTS.flatMap(s => s.key || []), ...FARM.map(f => f.item)])].map(m => ({ m, p: pr(m), t: tr(m) })).filter(x => x.p && x.t !== null);
  const up = watch.filter(x => x.t >= 0.15).sort((a, b) => b.t - a.t).slice(0, 4).map(x => ({ m: x.m, t: x.t }));
  const down = watch.filter(x => x.t <= -0.15).sort((a, b) => a.t - b.t).slice(0, 4).map(x => ({ m: x.m, t: x.t }));
  // best ore at 300 Mining: whichever sells for more, the ore or its bar
  const ores = (typeof ORES !== "undefined" ? ORES : []).map(([ore, req, bar, where]) => {
    const po = pr(ore), pb = bar ? pr(bar) : null;
    return { ore, bar, where, ore_p: po ? po.price : null, bar_p: pb ? pb.price : null, val: Math.max(po ? po.price : 0, pb ? pb.price : 0), t: tr(ore) };
  }).filter(x => x.val > 0).sort((a, b) => b.val - a.val);
  return { spots: spots.slice(0, 4), byClass, moreM: movers.filter(x => x.change > 0).slice(0, 3), lessM: movers.filter(x => x.change < 0).slice(-3).reverse(), herb: best, ore: ores[0] || null, up, down, history: history.length, stamp: document.getElementById("stampText").textContent };
}"""


def chart(name):
    return DASH + "?item=" + urllib.parse.quote(name) + "#history"


def pct(t):
    return f"{'+' if t > 0 else ''}{round(t * 100)}%"


CRAFT_JS = r"""() => {
  const names = {A: "Alchemy", B: "Blacksmithing", N: "Enchanting", E: "Engineering", L: "Leatherworking",
                 T: "Tailoring", C: "Cooking", F: "First Aid"};
  const out = [];
  for (const [v, name] of Object.entries(names)) {
    const set = (id, x) => { const e = document.getElementById(id); e.value = x; };
    set("lvProf", v); set("lvFrom", 1); set("lvTo", 300);
    for (const id of ["lvProf", "lvFrom", "lvTo"]) document.getElementById(id).dispatchEvent(new Event("change", {bubbles: true}));
    const lines = document.getElementById("lvSummary").innerText.split("\n").map(x => x.trim()).filter(Boolean);
    const after = (re) => { const i = lines.findIndex(x => re.test(x)); return i >= 0 ? lines[i + 1] : null; };
    const steps = (lines.find(x => /steps$/.test(x)) || "").replace(/ steps$/, "");
    const crafting = lines.findIndex(x => /^CRAFTING$/i.test(x));
    out.push({name, mats: after(/^(MATS )?COST$/i), recipes: after(/^RECIPES$/i), steps,
              time: crafting >= 0 ? lines[crafting + 1] : null, crafts: crafting >= 0 ? lines[crafting + 2] : null});
  }
  return {profs: out, stamp: document.getElementById("stampText").textContent};
}"""

# Runs inside the dashboard page: captures the recipe results that run() works out (by briefly
# wrapping renderRaid), then prices each role's raid bag and picks today's best crafts.
RESULTS_JS = r"""() => {
  const orig = renderRaid; let R = null;
  renderRaid = function (r) { R = r; return orig.apply(this, arguments); };
  try { run(); } finally { renderRaid = orig; }
  return R;
}"""

RAID_JS = r"""() => {
  const R = (""" + RESULTS_JS + r""")();
  const roles = [["tank", "🛡️"], ["heal", "💚"], ["caster", "🔮"], ["str", "⚔️"], ["agi", "🗡️"], ["hunter", "🏹"]];
  const bags = roles.map(([k, icon]) => {
    let cost = 0, unpriced = 0, top = null;
    for (const [item, per, slot, note, core] of ROLE_BAGS[k].items) {
      if (!core) continue;
      const { unit, how } = raidUnit(item, R);
      if (unit === null) { if (how !== "vendor") unpriced++; continue; }
      const c = unit * per; cost += c;
      if (!top || c > top.c) top = { item, per, c };
    }
    return { label: ROLE_BAGS[k].label, icon, cost: Math.round(cost), unpriced, top };
  });
  const seen = new Set(), swaps = [];
  for (const k of Object.keys(ROLE_BAGS)) for (const [item, per, slot, note, core] of ROLE_BAGS[k].items) {
    if (!core || seen.has(item)) continue; seen.add(item);
    const u = raidUnit(item, R).unit; if (u === null) continue;
    for (const [n, kind] of RAID_STEP[item] || []) {
      const v = raidUnit(n, R).unit;
      if (v !== null && v < u * 0.8) { swaps.push({ item, n, kind, save: Math.round(u - v), u: Math.round(u), v: Math.round(v) }); break; }
    }
  }
  swaps.sort((a, b) => b.save - a.save);
  return { bags, swaps: swaps.slice(0, 4), stamp: document.getElementById("stampText").textContent };
}"""

TOP_JS = r"""async () => {
  // every profession: wait for Blizzard's recipe data so Tailoring, Leatherworking and the rest are priced too
  for (let i = 0; i < 60 && !(typeof lastAllCrafts !== "undefined" && lastAllCrafts.some(r => r.other)); i++) await new Promise(r => setTimeout(r, 500));
  const pool = (typeof lastAllCrafts !== "undefined" && lastAllCrafts.length) ? lastAllCrafts : (""" + RESULTS_JS + r""")().map(r => ({ ...r, profName: r.prof === "F" ? "First Aid" : "Alchemy" }));
  const perProf = {}, top = [];
  // at most two per profession so one profession can't fill the post; thin markets (under 5 listed) left out
  for (const r of pool.filter(r => r.profit !== null && r.profit > 0 && r.mats && r.matsKnown && r.sell && (r.sell.avail || 0) >= 5 && !/not announced/i.test(r.src || ""))
      .sort((a, b) => b.profit - a.profit)) {
    const pn = r.profName || (r.prof === "F" ? "First Aid" : "Alchemy");
    if ((perProf[pn] = (perProf[pn] || 0) + 1) > 2) continue;
    top.push({ name: r.name, prof: pn, profit: Math.round(r.profit), cost: Math.round(r.cost),
               sell: r.sell.name, price: r.sell.price, avail: r.sell.avail || 0, cd: !!r.cooldown, req: r.req, src: r.src,
               pattern: !!(r.other && !r.learnable) });
    if (top.length >= 8) break;
  }
  return { top, stamp: document.getElementById("stampText").textContent };
}"""


# copper from "1g 2s 3c" text
def copper(t):
    if not t: return 0
    n = 0
    for part in t.split():
        if part.endswith("g"): n += int(part[:-1].replace(",", "")) * 10000
        elif part.endswith("s"): n += int(part[:-1]) * 100
        elif part.endswith("c"): n += int(part[:-1])
    return n


def farm_data(js=None, tab="farm"):
    from playwright.sync_api import sync_playwright
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=ROOT))
    SimpleHTTPRequestHandler.log_message = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page()
            pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
            pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/dashboard/#{tab}", wait_until="domcontentloaded")
            # wait for live prices and the 7-day history to load, the same as a visitor's browser
            pg.wait_for_function("() => Object.keys(lastP).length > 100 && history.length > 10", timeout=90000)
            data = pg.evaluate(js or FARM_JS)
            b.close()
            return data
    finally:
        srv.shutdown()


def farm_card(d):
    fields = []
    if d.get("byClass"):
        fields.append({"name": "⚔️ Best farm for each class",
                       "value": "\n".join(f"**{x['c']}**: {x['name']} · about {round(x['mid'])}g/h" for x in d["byClass"])})
    if d["spots"]:
        top = d["spots"][0]
        g = lambda x: round(x)
        drops = ", ".join(f"[{k['m']}]({chart(k['m'])}) {money(k['price'])}" + (f" ({pct(k['t'])} vs usual)" if k["t"] is not None and abs(k["t"]) >= 0.1 else "")
                          for k in top["key"] if k["price"])
        fields.append({"name": f"🏆 Best open-world farm (any class): {top['name']}",
                       "value": f"**About {g(top['lo'])}–{g(top['hi'])}g an hour** at today's prices · {top['zone']}, level {top['lv'][0]}+"
                                + (f"\nPays in: {drops}" if drops else "")})
    if d.get("moreM") or d.get("lessM"):
        lines = []
        if d.get("moreM"): lines.append("📈 Paying more than usual: " + "; ".join(f"**{x['name']}** (+{round(x['change'])}g/h)" for x in d["moreM"]))
        if d.get("lessM"): lines.append("📉 Paying less than usual: " + "; ".join(f"**{x['name']}** (−{round(-x['change'])}g/h)" for x in d["lessM"]))
        fields.append({"name": "What changed today", "value": "\n".join(lines)})
    if d.get("herb"):
        h = d["herb"]
        fields.append({"name": f"🌿 Best herb run: {h['z']}",
                       "value": ", ".join(f"[{x['m']}]({chart(x['m'])}) {money(x['price'])}" + (f" ({pct(x['t'])})" if x["t"] is not None else "") for x in h["herbs"][:5])})
    o = d.get("ore")
    if o:
        bar = o["bar_p"] and (not o["ore_p"] or o["bar_p"] > o["ore_p"] * 1.05)
        fields.append({"name": f"⛏️ Best mining run: {o['ore']}",
                       "value": f"[{o['ore']}]({chart(o['ore'])}) {money(o['ore_p']) if o['ore_p'] else 'no price'}"
                                + (f" ({pct(o['t'])})" if o["t"] is not None else "")
                                + (f", [{o['bar']}]({chart(o['bar'])}) {money(o['bar_p'])}" if o["bar_p"] else "")
                                + f"\n{o['where']}. " + ("Smelt it first: the bars sell for more." if bar else "Sell it as ore.")})
    if d["up"]:
        fields.append({"name": "📈 Sell now", "value": ", ".join(f"[{x['m']}]({chart(x['m'])}) {pct(x['t'])}" for x in d["up"]) + "\nAbove their usual price, so list what you have."})
    if d["down"]:
        fields.append({"name": "📉 Hold", "value": ", ".join(f"[{x['m']}]({chart(x['m'])}) {pct(x['t'])}" for x in d["down"]) + "\nCheaper than usual, so bank them or craft with them."})
    return {"username": "PingAh and Pals", "embeds": [{
        "title": "🌾 What to farm today", "url": DASH + "#farm", "color": 0x4CC27F,
        "description": "For a level 60 at today's US Horde PvP prices: each farm's timed coin and vendor gold plus its AH drops at today's prices. "
                       "Set your class, level and professions on the dashboard's Farming tab for your own pick.\n\n"
                       "💡 This post assumes no Skinning, Mining or Enchanting. Check the dashboard's Farming tab for profession-specific farms, like Hyjal stags or Devilsaurs with Skinning.",
        "fields": [{"name": f["name"][:256], "value": f["value"][:1024]} for f in fields],
        "footer": {"text": d["stamp"]}}]}


def weekly_card():
    hist = os.path.join(ROOT, "history")
    snaps = json.load(open(os.path.join(hist, "index.json"), encoding="utf-8"))["snaps"]
    end = datetime.fromisoformat(snaps[-1]["at"].replace("Z", "+00:00"))
    def window(a, b):  # median price per item across snapshots between a and b days ago
        lo, hi = (end - timedelta(days=a)).strftime("%Y-%m-%dT%H:%M:%SZ"), (end - timedelta(days=b)).strftime("%Y-%m-%dT%H:%M:%SZ")
        vals, qty = {}, {}
        for s in snaps:
            if lo <= s["at"] <= hi:
                try: p = json.load(open(os.path.join(hist, s["f"]), encoding="utf-8"))["p"]
                except Exception: continue
                for n, (price, q) in p.items():
                    if price: vals.setdefault(n, []).append(price); qty.setdefault(n, []).append(q or 0)
        return {n: (statistics.median(v), statistics.median(qty[n]), len(v)) for n, v in vals.items()}
    then, now = window(8, 6), window(1, 0)   # a day either side of a week ago vs the last day
    keep = relevant()
    moves = []
    for n, (p1, q1, c1) in now.items():
        if keep is not None and n not in keep or n not in then: continue
        p0, q0, c0 = then[n]
        if c0 < 3 or c1 < 3 or max(p0, p1) < 5000 or min(q0, q1) < 5: continue
        r = p1 / p0
        if 0.2 <= r <= 5: moves.append((r, n, p0, p1))
    up = sorted([m for m in moves if m[0] >= 1.1], reverse=True)[:6]
    down = sorted([m for m in moves if m[0] <= 0.9])[:6]
    line = lambda m: f"[{m[1]}]({chart(m[1])}) {money(m[2])} → **{money(m[3])}** ({pct(m[0] - 1)})"
    fields = []
    if up: fields.append({"name": "📈 Biggest risers", "value": "\n".join(map(line, up))[:1024]})
    if down: fields.append({"name": "📉 Biggest fallers", "value": "\n".join(map(line, down))[:1024]})
    if not fields: return None
    return {"username": "PingAh and Pals", "embeds": [{
        "title": "📊 Weekly market recap", "url": DASH + "#history", "color": 0x69CCF0,
        "description": f"Mats and consumables on the US Horde PvP auction house: last day's typical price against the same time last week ({len(moves)} items compared).",
        "fields": fields, "footer": {"text": "Risers are worth selling into; fallers are cheap to stock up on."},
        "timestamp": snaps[-1]["at"]}]}


def craft_card(d):
    rows = []
    for x in d["profs"]:
        cost = copper(x["mats"]) + (copper(x["recipes"]) if x["recipes"] and x["recipes"] != "–" else 0)
        if cost: rows.append((cost, x))
    if not rows: return None
    rows.sort(key=lambda r: r[0])
    lines = []
    for i, (cost, x) in enumerate(rows):
        medal = ["🥇", "🥈", "🥉"][i] if i < 3 else "▫️"
        bits = [b for b in (x["time"], x["crafts"]) if b]
        lines.append(f"{medal} **{x['name']}**: {money(cost)}\n{' · '.join(bits)}")
    return {"username": "Crafting Bot", "embeds": [{
        "title": "⚒️ Cost to level 1–300 today", "url": DASH + "#level", "color": 0xE6B84A,
        "description": "\n\n".join(lines) + f"\n\nCheapest route at today's AH prices, mats and recipes included, "
                       f"plus small vendor items. [Open the step-by-step route]({DASH}#level).",
        "footer": {"text": d["stamp"]}}]}


def raid_card(d):
    bags = [b for b in d["bags"] if b["cost"]]
    if not bags: return None
    lines = []
    for b in sorted(bags, key=lambda b: b["cost"]):
        extra = ""
        miss = f" · {b['unpriced']} not on the AH" if b["unpriced"] else ""
        lines.append(f"{b['icon']} **{b['label']}**: {money(b['cost'])}{miss}{extra}")
    desc = "\n".join(lines)
    if d["swaps"]:
        desc += "\n\n💸 **Cheaper swaps today**\n" + "\n".join(
            f"{s['item']} → {s['n']} ({'same buff' if s['kind'] == 'same' else 'weaker'}, saves {money(s['save'])} each)" for s in d["swaps"])
    desc += (f"\n\nThe essentials for one 3-hour raid night, at the cheaper of buying or crafting. "
             f"[Tick off your own bag]({DASH}#raid).")
    return {"username": "Raid Prep", "embeds": [{"title": "🎒 Raid bag cost today", "url": DASH + "#raid", "color": 0xE74C3C,
                                                "description": desc, "footer": {"text": d["stamp"]}}]}


def top_card(d):
    if not d["top"]: return None
    lines = []
    for i, x in enumerate(d["top"]):
        medal = ["🥇", "🥈", "🥉"][i] if i < 3 else "▫️"
        bits = [f"costs {money(x['cost'])}", f"{x['avail']} on the AH"]
        if x["cd"]: bits.append("on a cooldown")
        if x.get("pattern"): bits.append("needs a pattern or drop")
        name = f"[{x['name']}]({DASH}?item={urllib.parse.quote(x['sell'])}#history)"
        lines.append(f"{medal} {name}: **+{money(x['profit'])}** each\n{x['prof']} {x['req']} · " + " · ".join(bits))
    return {"username": "Crafting Bot", "embeds": [{
        "title": "💰 Most profitable crafts today", "url": DASH + "#today", "color": 0x4CC27F,
        "description": "\n\n".join(lines) + "\n\nProfit per craft across every profession, with mats at today's prices. A high AH count means "
                       f"more competition. [Plan your own crafts]({DASH}#today).",
        "footer": {"text": d["stamp"]}}]}


def post(body, env="DISCORD_WEBHOOK_GOLD"):
    hook = (os.environ.get(env) or "").strip()
    if not hook:
        print(env, "not set; skipping."); return
    req = urllib.request.Request(hook + "?wait=true", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ping-ah-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r: print("Posted:", r.status)


def main():
    what = next((a for a in sys.argv[1:] if not a.startswith("--")), "farm")
    dry = "--dry-run" in sys.argv
    env = {"craft": "DISCORD_WEBHOOK_CRAFT", "top": "DISCORD_WEBHOOK_CRAFT", "raid": "DISCORD_WEBHOOK_RAID"}.get(what, "DISCORD_WEBHOOK_GOLD")
    if not dry and not (os.environ.get(env) or "").strip():
        print(env, "not set; skipping."); return 0
    if what == "farm": body = farm_card(farm_data())
    elif what == "craft": body = craft_card(farm_data(CRAFT_JS, "level"))
    elif what == "top": body = top_card(farm_data(TOP_JS, "today"))
    elif what == "raid": body = raid_card(farm_data(RAID_JS, "raid"))
    else: body = weekly_card()
    if not body:
        print("Nothing worth posting."); return 0
    if dry: print(json.dumps(body, indent=1, ensure_ascii=False))
    else: post(body, env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
