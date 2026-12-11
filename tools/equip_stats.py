#!/usr/bin/env python3
"""Stats for every piece of gear on the AH (plus a few named items), from Blizzard's API. Writes data/equip.json."""
import glob, json, os, re, sys
from concurrent.futures import ThreadPoolExecutor
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from forever_prices import creds, token, get  # noqa: E402

EXTRA_IDS = [22267, 270126, 18681, 19121, 272415, 18385, 226929, 226930, 226934, 16687, 11822, 272406, 18314, 274641, 18468, 13968, 18353, 276735]

def main():
    names = json.load(open(os.path.join(ROOT, "names.json")))
    snap = sorted(glob.glob(os.path.join(ROOT, "history/*/*.json")))
    snap = [f for f in snap if not f.endswith("index.json")][-1]
    listed = set(json.load(open(snap))["p"])
    ids = sorted({int(i) for i, n in names.items() if i.isdigit() and n in listed} | set(EXTRA_IDS))
    tok = token(*creds())
    def one(i):
        for ns in ("static-forever", "static-classic1x"):
            try:
                d = get("us", f"/data/wow/item/{i}", ns, tok)
            except Exception:  # noqa: BLE001
                d = None
            if d:
                break
        if not d:
            if i not in EXTRA_IDS:
                return None
            # new Forever items Blizzard's API doesn't list: read Wowhead's tooltip instead
            import urllib.request, html as _h
            try:
                req = urllib.request.Request(f"https://nether.wowhead.com/forever/tooltip/item/{i}", headers={"User-Agent": "forever-prices"})
                tt = json.loads(urllib.request.urlopen(req, timeout=30).read())
            except Exception:  # noqa: BLE001
                return None
            txt = re.sub(r"<[^>]+>", " | ", tt.get("tooltip", ""))
            lv = re.search(r"Item Level\D*(\d+)", txt)
            return {"id": i, "name": tt.get("name"), "ilvl": int(lv.group(1)) if lv else None, "source": "wowhead",
                    "text": re.sub(r"(\s*\|\s*)+", " | ", _h.unescape(txt))[:600], "stats": {}, "sp": 0, "crit": 0, "hit": 0, "mp5": 0, "spells": []}
        cls = (d.get("item_class") or {}).get("name")
        if cls not in ("Armor", "Weapon") and i not in EXTRA_IDS:
            return None
        pv = d.get("preview_item") or {}
        stats = {s["type"]["name"]: s["value"] for s in pv.get("stats") or [] if s.get("type")}
        spells = [s.get("description", "") for s in pv.get("spells") or []]
        sp = 0
        for t in spells:
            m = re.search(r"damage and healing done by magical spells and effects by up to (\d+)", t)
            if m: sp += int(m.group(1))
        crit = sum(int(x) for t in spells for x in re.findall(r"critical strike with spells by (\d+)%", t))
        hit = sum(int(x) for t in spells for x in re.findall(r"hit with spells by (\d+)%", t))
        mp5 = sum(int(x) for t in spells for x in re.findall(r"Restores (\d+) mana per 5 sec", t))
        return {"id": i, "name": d.get("name"), "slot": (d.get("inventory_type") or {}).get("name"),
                "type": (d.get("item_subclass") or {}).get("name"), "ilvl": d.get("level"), "req": d.get("required_level"),
                "bind": (pv.get("binding") or {}).get("name"), "stats": stats, "sp": sp, "crit": crit, "hit": hit, "mp5": mp5,
                "spells": spells, "unique": bool(pv.get("unique_equipped"))}
    with ThreadPoolExecutor(16) as ex:
        out = [x for x in ex.map(one, ids) if x]
    print("listed ids", len(ids), "gear", len(out))
    json.dump({"snapshot": os.path.basename(os.path.dirname(snap)) + "/" + os.path.basename(snap), "items": out},
              open(os.path.join(ROOT, "data/equip.json"), "w"), separators=(",", ":"))

main()
