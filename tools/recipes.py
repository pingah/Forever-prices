#!/usr/bin/env python3
"""Builds data/recipes.json (every profession recipe with reagents) from Blizzard's Game Data API.

Runs in the GitHub Action. Writes data/recipes-probe.txt either way, so a failed run says why.
"""
import glob, json, os, re, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from forever_prices import creds, token, get  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
REGION = "us"
# Season of Discovery leftovers and camping recipes aren't part of Forever's professions
SKIP_CATS = {"SEASON OF DISCOVERY", "CAMPING"}
SKIP_PROFS = {"Test Profession [DNT]", "Skinning", "Fishing", "Herbalism"}
log = []


def say(*a):
    s = " ".join(str(x) for x in a); print(s); log.append(s)


def att_skills():
    """Skill each recipe is learned at, from AllTheThings' Forever data (MIT License, (c) AllTheThings WoW Addon).
    Returns {spellID: (learnedAt, professionID, fromTrainer)}."""
    d = tempfile.mkdtemp()
    try:
        subprocess.run(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--sparse",
                        "https://github.com/ATTWoWAddon/AllTheThings", d], check=True, timeout=600)
        subprocess.run(["git", "-C", d, "sparse-checkout", "set", "db/Camelot/Categories"], check=True, timeout=600)
    except Exception as e:  # noqa: BLE001
        say("ATT download failed:", repr(e)); return {}
    pat = re.compile(r"\br\((\d+),\{([^{}]*)")
    out = {}
    for f in sorted(glob.glob(os.path.join(d, "db/Camelot/Categories/*.lua"))):
        if "NeverImplemented" in f:
            continue
        trainer = os.path.basename(f) == "Professions.lua"
        for sid, body in pat.findall(open(f, encoding="utf-8-sig").read()):
            la, rs = re.search(r"learnedAt=(\d+)", body), re.search(r"requireSkill=(\d+)", body)
            if la and rs:
                k = int(sid)
                if k not in out or trainer:
                    out[k] = (int(la.group(1)), int(rs.group(1)), trainer)
    say("ATT recipes with a skill level:", len(out))
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    tok = token(*creds())
    ns = idx = None
    for n in ("static-forever", "static-classic1x", "static-classic"):
        try:
            idx = get(REGION, "/data/wow/profession/index", n, tok)
        except Exception as e:  # noqa: BLE001
            say(n, "profession index error:", repr(e)); idx = None
        say(n, "profession index:", "found" if idx else "none")
        if idx and idx.get("professions"):
            ns = n; break
    if not ns:
        return
    say("professions:", [(p["id"], p["name"]) for p in idx["professions"]])
    out, sample = {}, None
    for p in idx["professions"]:
        if p["name"] in SKIP_PROFS:
            continue
        prof = get(REGION, f"/data/wow/profession/{p['id']}", ns, tok) or {}
        tiers = prof.get("skill_tiers") or []
        ids = []
        for t in tiers:
            tier = get(REGION, f"/data/wow/profession/{p['id']}/skill-tier/{t['id']}", ns, tok) or {}
            for c in tier.get("categories") or []:
                for r in c.get("recipes") or []:
                    ids.append((r["id"], c.get("name", ""), t.get("name", "")))
        say(p["name"], "tiers", len(tiers), "recipes", len(ids))
        if not ids:
            continue

        def one(x):
            rid, cat, tname = x
            try:
                return x, get(REGION, f"/data/wow/recipe/{rid}", ns, tok)
            except Exception as e:  # noqa: BLE001
                return x, {"error": repr(e)}
        with ThreadPoolExecutor(8) as ex:
            res = list(ex.map(one, ids))
        rows = []
        for (rid, cat, tname), r in res:
            if not r or "error" in r:
                continue
            if sample is None:
                sample = r
            item = (r.get("crafted_item") or r.get("alliance_crafted_item") or r.get("horde_crafted_item") or {})
            q = r.get("crafted_quantity") or {}
            if cat.upper() in SKIP_CATS:
                continue
            row = {"name": r.get("name"), "cat": cat,
                   "mats": {g["reagent"]["name"]: g["quantity"] for g in r.get("reagents") or [] if g.get("reagent")}}
            if item.get("name"): row["item"] = item["name"]
            qty = q.get("value") or q.get("minimum") or 1
            if qty != 1: row["qty"] = int(qty) if float(qty).is_integer() else qty
            rows.append(row)
            time.sleep(0)
        out[p["name"]] = rows
    att = att_skills()
    if att:
        def spell(sid):
            try:
                return sid, (get(REGION, f"/data/wow/spell/{sid}", ns, tok) or {}).get("name")
            except Exception:  # noqa: BLE001
                return sid, None
        with ThreadPoolExecutor(8) as ex:
            names = dict(ex.map(spell, list(att)))
        say("spell names found:", sum(1 for v in names.values() if v), "of", len(names))
        pname = {p["id"]: p["name"] for p in idx["professions"]}
        by = {}
        for sid, (la, prof, trainer) in att.items():
            n = names.get(sid)
            if not n:
                continue
            key = (pname.get(prof), n)
            if key not in by or la < by[key][0]:
                by[key] = (la, trainer or (key in by and by[key][1]))
        for prof, rows in out.items():
            hit = 0
            for row in rows:
                m = by.get((prof, row["name"]))
                if m:
                    row["skill"] = m[0]; hit += 1
                    if m[1]: row["trainer"] = 1
            say(prof, "skill levels matched:", hit, "of", len(rows))
    say("sample recipe keys:", sorted(sample) if sample else None)
    say("sample recipe:", json.dumps(sample)[:1500] if sample else None)
    if out:
        json.dump({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ns": ns, "professions": out},
                  open(os.path.join(OUT, "recipes.json"), "w"), separators=(",", ":"))
        say("wrote", sum(len(v) for v in out.values()), "recipes")


try:
    main()
finally:
    open(os.path.join(OUT, "recipes-probe.txt"), "w").write("\n".join(log) + "\n")
