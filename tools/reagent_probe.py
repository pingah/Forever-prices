#!/usr/bin/env python3
"""One-off probe: do Blizzard's API reagents match the hotfixed game data? Writes data/reagent-probe.txt."""
import csv, io, json, os, sys, urllib.request, re
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from forever_prices import creds, token, get  # noqa: E402
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
log = []
def say(*a):
    s = " ".join(str(x) for x in a); print(s); log.append(s)
def http(url, t=180):
    req = urllib.request.Request(url, headers={"User-Agent": "forever-prices probe"})
    with urllib.request.urlopen(req, timeout=t) as r: return r.status, r.read().decode("utf-8-sig", "replace")
def main():
    rec = json.load(open(os.path.join(ROOT, "data/recipes.json")))["professions"]
    builds = json.loads(http("https://wago.tools/api/builds")[1])
    wowf = builds.get("wowf") or []
    say("wowf builds:", [(b.get("version"), b.get("created_at")) for b in wowf[:6] if isinstance(b, dict)])
    B = wowf[0]["version"]
    def table(name, extra=""):
        try:
            st, body = http(f"https://wago.tools/db2/{name}/csv?build={B}{extra}")
            rows = list(csv.DictReader(io.StringIO(body))); say(name, extra or "(plain)", st, len(rows), list(rows[0])[:24] if rows else "")
            return rows
        except Exception as e: say(name, extra, "failed", repr(e)); return []
    for ep in ["https://wago.tools/api/hotfixes?build=" + B, "https://wago.tools/hotfixes?product=wowf", "https://wago.tools/api/hotfixes"]:
        try:
            st, body = http(ep, 60); say("endpoint", ep, st, body[:600].replace("\n", " "))
        except Exception as e: say("endpoint", ep, "failed", repr(e))
    sla = {int(r["ID"]): int(r["Spell"]) for r in table("SkillLineAbility") if r.get("ID", "").isdigit() and r.get("Spell", "").isdigit()}
    plain = table("SpellReagents"); hot = table("SpellReagents", "&hotfixes=1")
    def bys(rows):
        out = {}
        for r in rows:
            sp = int(r.get("SpellID") or 0)
            m = {}
            for i in range(8):
                it, n = int(r.get(f"Reagent_{i}") or 0), int(r.get(f"ReagentCount_{i}") or 0)
                if it > 0 and n > 0: m[it] = n
            out[sp] = m
        return out
    P, H = bys(plain), bys(hot)
    say("spells with reagents plain", len(P), "hotfix", len(H), "differ:", sum(1 for k in H if P.get(k) != H[k]))
    # map API names -> ids via Blizzard item search is slow; compare quantity multisets instead
    tok = token(*creds()); ns = "static-forever"
    names = {}
    def nm(i):
        if i not in names:
            try: names[i] = (get("us", f"/data/wow/item/{i}", ns, tok) or {}).get("name") or str(i)
            except Exception: names[i] = str(i)
        return names[i]
    diffs = []
    for prof, rows in rec.items():
        for r in rows:
            sp = sla.get(r["id"])
            if not sp: continue
            g = H.get(sp) or P.get(sp)
            if g is None: continue
            api = sorted(r["mats"].values()); db = sorted(g.values())
            if api != db: diffs.append((prof, r["name"], r["id"], sp, r["mats"], g, bool(r.get("fav"))))
    say("recipes where API quantities differ from game tables:", len(diffs))
    ids = {i for d in diffs for i in d[5]}
    with ThreadPoolExecutor(8) as ex: list(ex.map(nm, ids))
    out = []
    for prof, n, rid, sp, api, g, fav in diffs:
        new = {nm(i): c for i, c in g.items()}
        out.append({"prof": prof, "name": n, "id": rid, "spell": sp, "api": api, "game": new, "fav": fav})
        say(f"  {prof} | {n}{' [favor]' if fav else ''} | API {api} | game {new}")
    json.dump(out, open(os.path.join(ROOT, "data/reagent-diff.json"), "w"), indent=0)
    # Wowhead spot check for a few
    for d in out[:5]:
        try:
            st, body = http(f"https://nether.wowhead.com/forever/tooltip/spell/{d['spell']}", 30)
            j = json.loads(body); say("wowhead", d["name"], re.sub("<[^>]+>", " ", j.get("tooltip", ""))[:400])
        except Exception as e: say("wowhead", d["name"], repr(e))
main_ok = True
try: main()
except Exception as e: say("probe failed", repr(e))
open(os.path.join(ROOT, "data/reagent-probe.txt"), "w").write("\n".join(log))
