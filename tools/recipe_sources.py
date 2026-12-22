"""Where each non-trainer recipe comes from, for the dashboard's "Where to get them" view.

Reads data/recipes.json, looks up each recipe's item ("Formula: ...", "Pattern: ...") on Wowhead's
WoW: Forever database (item XML: source types, the mobs/vendors/quests and their zones) and writes
data/recipe_sources.json. Run by .github/workflows/recipes.yml after the recipe list.
"""
import html, json, re, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = {"User-Agent": "forever-prices (github.com/pingah/forever-prices)"}
PREFIX = {"Enchanting": ["Formula: "], "Tailoring": ["Pattern: "], "Leatherworking": ["Pattern: "],
          "Blacksmithing": ["Plans: "], "Engineering": ["Schematic: ", "Plans: "], "Cooking": ["Recipe: "],
          "Mining": ["Book of ", "Manual: "], "Alchemy": ["Recipe: "], "First Aid": ["Manual: "]}
KIND = {1: "crafted", 2: "drop", 3: "pvp", 4: "quest", 5: "vendor", 6: "trainer", 7: "discovery", 11: "event", 15: "disenchant", 16: "fishing", 17: "gathered", 21: "pickpocket", 23: "skinning"}


def get(url, tries=4):
    for a in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            if a == tries - 1:
                print("fail", url, e, file=sys.stderr)
                return ""
            time.sleep(1.5 * (a + 1))


def item_xml(name):
    x = get("https://www.wowhead.com/forever/item=" + urllib.parse.quote(name) + "&xml")
    if "<item id=" not in x:
        return None
    js = re.search(r"<json><!\[CDATA\[(.*?)\]\]></json>", x, re.S)
    tt = re.search(r"<htmlTooltip><!\[CDATA\[(.*?)\]\]></htmlTooltip>", x, re.S)
    eq = re.search(r"<jsonEquip><!\[CDATA\[(.*?)\]\]></jsonEquip>", x, re.S)
    try:
        j = json.loads("{" + js.group(1) + "}") if js else {}
    except ValueError:
        j = {}
    try:
        e = json.loads("{" + eq.group(1) + "}") if eq else {}
    except ValueError:
        e = {}
    t = tt.group(1) if tt else ""
    txt = lambda c: html.unescape(re.sub("<[^>]+>", "", c.group(1))).strip() if c else None
    return {"id": int(re.search(r'<item id="(\d+)"', x).group(1)), "item": j.get("name") or name,
            "kinds": [KIND.get(s, str(s)) for s in j.get("source", [])], "more": j.get("sourcemore", []),
            "by": txt(re.search(r'whtt-droppedby">Dropped by: (.*?)</div>', t)),
            "chance": txt(re.search(r'whtt-dropchance">Drop Chance: (.*?)</div>', t)),
            "boe": "Binds when picked up" not in t, "ah": bool(e.get("avgbuyout"))}


def main():
    data = json.load(open("data/recipes.json"))["professions"]
    jobs = []
    for prof, rows in data.items():
        for r in rows:
            if r.get("trainer") or r.get("fav"):
                continue
            jobs.append((prof, r["name"]))
    print(len(jobs), "recipes not from a trainer or Merchant's Favor")

    def one(job):
        prof, name = job
        tries = [p + name for p in PREFIX.get(prof, ["Recipe: "])]
        if prof == "Enchanting" and not name.startswith("Enchant"):
            tries.append("Formula: " + name)
        for t in tries:
            got = item_xml(t)
            if got:
                return job, got
        return job, None

    out, miss = {}, []
    with ThreadPoolExecutor(6) as ex:
        for (prof, name), got in ex.map(one, jobs):
            if got:
                out.setdefault(prof, {})[name] = got
            else:
                miss.append((prof, name))
    zones = sorted({m.get("z") for p in out.values() for v in p.values() for m in v["more"] if m.get("z")})
    zname = {}
    def zone(z):
        try:
            return z, json.loads(get(f"https://nether.wowhead.com/forever/tooltip/zone/{z}") or "{}").get("name")
        except ValueError:
            return z, None
    with ThreadPoolExecutor(6) as ex:
        for z, n in ex.map(zone, zones):
            if n:
                zname[z] = n
    # faction of vendor NPCs: the tooltip's reaction colours (react [alliance, horde]; -1 hostile)
    vend = sorted({m["ti"] for p in out.values() for v in p.values() for m in v["more"] if m.get("t") == 1 and "vendor" in v["kinds"] and m.get("ti")})
    react = {}
    def npc(i):
        try:
            return i, json.loads(get(f"https://nether.wowhead.com/forever/tooltip/npc/{i}") or "{}")
        except ValueError:
            return i, {}
    with ThreadPoolExecutor(6) as ex:
        for i, j in ex.map(npc, vend):
            react[i] = j
    if vend:
        print("sample npc tooltip keys:", list(react[vend[0]].keys()), json.dumps(react[vend[0]])[:400])
    for p in out.values():
        for v in p.values():
            for m in v["more"]:
                if m.get("z") in zname:
                    m["zone"] = zname[m["z"]]
                j = react.get(m.get("ti"))
                if j and "tooltip" in j:
                    tt = j["tooltip"]
                    if re.search(r"Alliance", tt) and not re.search(r"Horde", tt):
                        m["side"] = "A"
                    elif re.search(r"Horde", tt) and not re.search(r"Alliance", tt):
                        m["side"] = "H"
    json.dump({"updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "sources": out, "missing": miss},
              open("data/recipe_sources.json", "w"), ensure_ascii=False, indent=0, sort_keys=True)
    from collections import Counter
    print("found", sum(len(p) for p in out.values()), "missing", len(miss), "zones", len(zname))
    print("kinds:", Counter(k for p in out.values() for v in p.values() for k in v["kinds"]))
    print("missing sample:", miss[:40])


if __name__ == "__main__":
    main()
