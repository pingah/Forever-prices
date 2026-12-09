#!/usr/bin/env python3
"""Builds data/recipes.json (every profession recipe with reagents) from Blizzard's Game Data API.

Runs in the GitHub Action. Writes data/recipes-probe.txt either way, so a failed run says why.
"""
import csv, glob, io, json, os, re, subprocess, sys, tempfile, time, urllib.request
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


ITEM_TAUGHT = set()
REAGENT_IDS = {}  # reagent name -> item ID
# Trade-supply items every vendor sells, whether or not someone also lists them on the AH
KNOWN_VENDOR = {"Coarse Thread", "Fine Thread", "Silken Thread", "Heavy Silken Thread", "Rune Thread", "Red Dye", "Blue Dye",
    "Gray Dye", "Black Dye", "Green Dye", "Yellow Dye", "Orange Dye", "Purple Dye", "Pink Dye", "Bleach", "Salt", "Weak Flux",
    "Strong Flux", "Simple Wood", "Star Wood", "Copper Rod", "Empty Vial", "Leaded Vial", "Crystal Vial", "Imbued Vial",
    "Mild Spices", "Hot Spices", "Soothing Spices", "Stormwind Seasoning Herbs", "Simple Flour", "Refreshing Spring Water",
    "Ice Cold Milk", "Rhapsody Malt", "Holiday Spirits", "Holiday Spices", "Fishing Line", "Spool of Light Chartreuse Silk Thread", "Fine Sand", "Coal"}
WAGO_BUILD = None
WAGO_PREV = ""
# Profession specializations, by the skill/spell ID AllTheThings uses for them
SPEC_IDS = {20219: "Gnomish", 20222: "Goblin", 10656: "Dragonscale", 10658: "Elemental", 10660: "Tribal",
            9788: "Armorsmith", 9787: "Weaponsmith", 17039: "Master Swordsmith", 17040: "Master Hammersmith", 17041: "Master Axesmith"}
SPEC = {}  # spell ID -> specialization needed to learn/craft it
FAVOR = {}  # spell ID -> (Merchant's Favor cost, minimum reputation value)


def http(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": "forever-prices recipe builder"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8-sig")


def wago_table(name, build=None):
    """A DB2 table for WoW Forever from wago.tools, as a list of dicts (or None)."""
    global WAGO_BUILD, WAGO_PREV
    if WAGO_BUILD is None:
        try:
            builds = json.loads(http("https://wago.tools/api/builds"))
            say("wago products:", [k for k in builds][:60])
            cands = []
            for prod, lst in builds.items():
                for b in lst if isinstance(lst, list) else []:
                    v = b.get("version") if isinstance(b, dict) else str(b)
                    if v and (v.startswith("1.60.") or "forever" in prod.lower()):
                        cands.append((prod, v))
            say("forever builds:", cands[:10])
            # live Forever is product "wowf"; fall back to the beta builds
            live = [b for b in builds.get("wowf") or [] if isinstance(b, dict) and b.get("version")]
            say("wowf builds:", [b.get("version") for b in live[:5]])
            WAGO_BUILD = live[0]["version"] if live else (cands[0][1] if cands else "")
            WAGO_PREV = live[1]["version"] if len(live) > 1 else ""
        except Exception as e:  # noqa: BLE001
            say("wago builds failed:", repr(e)); WAGO_BUILD = ""
    b = build or WAGO_BUILD
    if not b:
        return None
    try:
        rows = list(csv.DictReader(io.StringIO(http(f"https://wago.tools/db2/{name}/csv?build={b}", 300))))
        say("wago", name, b, len(rows), "rows; columns:", list(rows[0])[:20] if rows else None)
        return rows
    except Exception as e:  # noqa: BLE001
        say("wago", name, "failed:", repr(e)); return None


WAGO_BUILD = None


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
    pat = re.compile(r"\br\((\d+),\{([^\n]*)")  # rest of the line: cost={{...}} has braces
    out = {}
    for f in sorted(glob.glob(os.path.join(d, "db/Camelot/Categories/*.lua"))):
        if "NeverImplemented" in f:
            continue
        trainer = os.path.basename(f) == "Professions.lua"
        for sid, body in pat.findall(open(f, encoding="utf-8-sig").read()):
            la, rs = re.search(r"learnedAt=(\d+)", body), re.search(r"requireSkill=(\d+)", body)
            if "itemID=" in body:
                ITEM_TAUGHT.add(int(sid))
            fv = re.search(r'"c",3402,(\d+)', body)
            if fv:
                mr = re.search(r"minReputation=\{\d+,(\d+)\}", body)
                FAVOR[int(sid)] = (int(fv.group(1)), int(mr.group(1)) if mr else 0)
            if rs and int(rs.group(1)) in SPEC_IDS:
                SPEC[int(sid)] = SPEC_IDS[int(rs.group(1))]
            if la and rs:
                k = int(sid)
                if k not in out or trainer:
                    out[k] = (int(la.group(1)), int(rs.group(1)), trainer)
        # crafted items that need a specialization name the spell that makes them
        for spec_id, spell in re.findall(r"\bi\(\d+,\{[^\n]*?requireSkill=(\d+)[^\n]*?spellID=(\d+)", open(f, encoding="utf-8-sig").read()):
            if int(spec_id) in SPEC_IDS:
                SPEC.setdefault(int(spell), SPEC_IDS[int(spec_id)])
    say("ATT recipes with a skill level:", len(out), "; needing a specialization:", len(SPEC))
    return out


def vendor_prices(tok, ns):
    """data/vendor.json: vendor price (copper each) for reagents bought from vendors. A reagent counts as
    vendor-bought if it is a known trade-supply item, or if it never shows up on the auction house."""
    here = os.path.dirname(OUT)
    seen = set()
    for f in sorted(glob.glob(os.path.join(here, "history", "*", "*.json")))[-48:]:
        try:
            seen.update(k.lower() for k in json.load(open(f)).get("p", {}))
        except Exception:  # noqa: BLE001
            pass
    cand = {n: i for n, i in REAGENT_IDS.items() if n in KNOWN_VENDOR or n.lower() not in seen}
    def one(kv):
        n, i = kv
        try:
            d = get(REGION, f"/data/wow/item/{i}", ns, tok) or {}
            pp, pq = d.get("purchase_price") or 0, d.get("purchase_quantity") or 1
            return n, round(pp / pq, 2) if pp else None
        except Exception:  # noqa: BLE001
            return n, None
    with ThreadPoolExecutor(8) as ex:
        res = dict(ex.map(one, cand.items()))
    # raid and rare drops also have a nominal price in the item data, so for items not on the known list
    # only trust cheap ones (a vendor sells them for pennies; a drop that never reaches the AH isn't)
    out = {n: v for n, v in sorted(res.items()) if v and (n in KNOWN_VENDOR or v <= 100)}
    json.dump(out, open(os.path.join(OUT, "vendor.json"), "w"), indent=0, ensure_ascii=False)
    say("vendor reagents:", len(out), "of", len(cand), "candidates;", {k: out.get(k) for k in ["Coarse Thread", "Rune Thread", "Salt", "Weak Flux", "Copper Rod", "Simple Flour"]})
    say("never on the AH, no vendor price:", sorted(n for n, v in res.items() if not v)[:40])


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
            row = {"id": rid, "name": r.get("name"), "cat": cat,
                   "mats": {g["reagent"]["name"]: g["quantity"] for g in r.get("reagents") or [] if g.get("reagent")}}
            for g in r.get("reagents") or []:
                if g.get("reagent") and g["reagent"].get("id"):
                    REAGENT_IDS[g["reagent"]["name"]] = g["reagent"]["id"]
            if item.get("name"): row["item"] = item["name"]
            qty = q.get("value") or q.get("minimum") or 1
            if qty != 1: row["qty"] = int(qty) if float(qty).is_integer() else qty
            rows.append(row)
            time.sleep(0)
        out[p["name"]] = rows
    att = att_skills()
    # cast time of each recipe's spell: SpellMisc.CastingTimeIndex -> SpellCastTimes.Base (ms)
    cast_of = {}
    try:
        sct = {int(r["ID"]): int(float(r.get("Base") or 0)) for r in (wago_table("SpellCastTimes") or []) if (r.get("ID") or "").isdigit()}
        for r in wago_table("SpellMisc") or []:
            sp, ci = r.get("SpellID"), r.get("CastingTimeIndex")
            if sp and ci and sp.isdigit() and ci.isdigit() and int(ci) in sct:
                cast_of[int(sp)] = sct[int(ci)] / 1000
        say("cast times for", len(cast_of), "spells")
    except Exception as e:  # noqa: BLE001
        say("cast times failed:", repr(e))
    sla = wago_table("SkillLineAbility")

    # Reagents from the game client's own tables (newest build). Blizzard's API can lag behind hotfixes
    # and client patches, so where the two disagree the game data wins. Diffs go to data/reagent-changes.json.
    def spell_reagents(build=None):
        out_ = {}
        for r in wago_table("SpellReagents", build) or []:
            try:
                sp = int(r.get("SpellID") or 0)
            except ValueError:
                continue
            m = {}
            for i in range(8):
                try:
                    it, n = int(r.get(f"Reagent_{i}") or 0), int(r.get(f"ReagentCount_{i}") or 0)
                except ValueError:
                    continue
                if it > 0 and n > 0:
                    m[it] = m.get(it, 0) + n
            if m:
                out_[sp] = m
        return out_
    game_mats = spell_reagents()
    prev_mats = spell_reagents(WAGO_PREV) if WAGO_PREV else {}
    say("game reagents for", len(game_mats), "spells (build", WAGO_BUILD, "); previous build", WAGO_PREV, len(prev_mats))
    id_name = {v: k for k, v in REAGENT_IDS.items()}
    def item_name(i):
        if i not in id_name:
            try:
                id_name[i] = (get(REGION, f"/data/wow/item/{i}", ns, tok) or {}).get("name") or ""
            except Exception:  # noqa: BLE001
                id_name[i] = ""
        return id_name[i]
    changes = []
    if prev_mats:
        moved = [sp for sp in set(game_mats) | set(prev_mats) if game_mats.get(sp) != prev_mats.get(sp)]
        say("spells whose reagents changed between", WAGO_PREV, "and", WAGO_BUILD, ":", len(moved))
    if sla:
        byid = {}
        for row in sla:
            try:
                byid[int(row.get("ID"))] = row
            except (TypeError, ValueError):
                pass
        names = None
        for prof, rows in out.items():
            hit = est = 0
            for row in rows:
                row.pop("skill", None); row.pop("trainer", None)
                m = byid.get(row["id"])
                if not m:
                    continue
                if names is None:
                    say("SkillLineAbility sample for", row["name"], row["id"], dict(list(m.items())[:20]))
                    names = True
                sp = int(m.get("Spell") or 0)
                g = game_mats.get(sp)
                if g:
                    named = {item_name(i): n for i, n in g.items()}
                    if all(named) and named != row["mats"]:
                        pm = prev_mats.get(sp)
                        prev = {item_name(i): n for i, n in pm.items()} if pm else None
                        changes.append({"prof": prof, "name": row["name"], "api": row["mats"], "game": named,
                                        "prevBuild": prev, "newThisBuild": prev is not None and prev != named})
                        row["mats"] = named
                if sp in cast_of and cast_of[sp] > 0:
                    row["cast"] = cast_of[sp]
                if sp in SPEC:
                    row["spec"] = SPEC[sp]
                try:
                    yl, gr = int(m.get("TrivialSkillLineRankLow") or 0), int(m.get("TrivialSkillLineRankHigh") or 0)
                    if yl > 1 and gr > yl:
                        row["y"], row["g"] = yl, gr  # turns yellow / grey
                except ValueError:
                    pass
                if sp in att:
                    row["skill"] = att[sp][0]; hit += 1
                else:
                    # not in AllTheThings: estimate from where it turns yellow (usually 10-25 above learn skill)
                    try:
                        low = int(m.get("TrivialSkillLineRankLow") or 0)
                    except ValueError:
                        low = 0
                    if low > 1:
                        row["skill"] = max(1, low - 15); row["est"] = 1; est += 1
                if sp in FAVOR:
                    row["fav"] = FAVOR[sp][0]
                    if FAVOR[sp][1]:
                        row["favRep"] = FAVOR[sp][1]
                if sp in att and att[sp][2]:
                    row["trainer"] = 1
            say(prof, "cast times:", sorted(__import__("collections").Counter(r.get("cast") for r in rows).items(), key=lambda x: -x[1])[:5], "favor recipes:", sum(1 for r in rows if r.get("fav")), "skill from AllTheThings:", hit, "estimated:", est, "of", len(rows), "trainer:", sum(1 for r in rows if r.get("trainer")))
    # Wowhead's tooltips carry live server hotfixes (e.g. the 8 Dec crafting cost cuts), which neither the
    # API nor the client tables have. Where every reagent parses cleanly, Wowhead's list wins.
    import html as _html
    def wh_mats(sp):
        for attempt in range(3):
            try:
                tt = json.loads(http(f"https://nether.wowhead.com/forever/tooltip/spell/{sp}", 30)).get("tooltip") or ""
                break
            except Exception:  # noqa: BLE001
                time.sleep(1 + attempt * 2)
        else:
            return None
        m = re.search(r"Reagents:<br\s*/?>\s*<div[^>]*>(.*?)</div>", tt, re.S)
        if not m:
            return None
        out_ = {}
        for nm_, cnt in re.findall(r'<a href="/forever/item=\d+[^"]*">([^<]+)</a>(?:&nbsp;\((\d+)\))?', m.group(1)):
            out_[_html.unescape(nm_)] = out_.get(_html.unescape(nm_), 0) + int(cnt or 1)
        return out_ or None
    jobs = [(prof, row, int(byid[row["id"]]["Spell"])) for prof, rows in out.items() for row in rows if row["id"] in byid and str(byid[row["id"]].get("Spell", "")).isdigit()] if sla else []
    with ThreadPoolExecutor(6) as ex:
        whs = list(ex.map(lambda j: wh_mats(j[2]), jobs))
    wh_ok = wh_changed = 0
    for (prof, row, sp), wm in zip(jobs, whs):
        if not wm:
            continue
        wh_ok += 1
        if wm != row["mats"]:
            wh_changed += 1
            changes.append({"prof": prof, "name": row["name"], "api": row["mats"], "game": wm, "source": "wowhead", "fav": row.get("fav")})
            row["mats"] = wm
    say("wowhead tooltips read:", wh_ok, "of", len(jobs), "; reagents differ from API/client:", wh_changed)
    # Known hotfixes that no feed carries yet, from patch-diff write-ups (data/reagent-hotfixes.json).
    # Each change applies only while the recipe still shows the old amount, so it retires itself once
    # Blizzard's data catches up.
    try:
        hf = json.load(open(os.path.join(OUT, "reagent-hotfixes.json")))["recipes"]
    except Exception:  # noqa: BLE001
        hf = {}
    hf_applied = hf_done = hf_conflict = 0
    for prof, rows in out.items():
        for row in rows:
            v = hf.get(row["name"])
            if not v or v.get("prof") != prof:
                continue
            before = dict(row["mats"])
            for it, (old, new) in v["changes"].items():
                cur = row["mats"].get(it)
                if (new == 0 and cur is None) or cur == new:
                    hf_done += 1
                elif old is None or cur == old:
                    if new == 0:
                        row["mats"].pop(it, None)
                    else:
                        row["mats"][it] = new
                    hf_applied += 1
                else:
                    hf_conflict += 1; say("hotfix conflict:", prof, row["name"], it, "has", cur, "expected", old, "->", new)
            if row["mats"] != before:
                changes.append({"prof": prof, "name": row["name"], "api": before, "game": dict(row["mats"]), "source": "hotfix " + str(json.load(open(os.path.join(OUT, "reagent-hotfixes.json"))).get("hotfix")), "fav": row.get("fav")})
    say("hotfix reagent changes applied:", hf_applied, "already live:", hf_done, "conflicts:", hf_conflict)
    from collections import Counter
    say("recipes needing a specialization:", dict(Counter((p_, r_.get("spec")) for p_, rows_ in out.items() for r_ in rows_ if r_.get("spec"))))
    say("reagents corrected from game data:", len(changes), "; changed in the newest build:", sum(1 for c in changes if c.get("newThisBuild")))
    for c in changes[:400]:
        say("  ", c["prof"], "|", c["name"], "| was", c["api"], "| now", c["game"], "|", c.get("source", "client"))
    json.dump({"build": WAGO_BUILD, "prev": WAGO_PREV, "changes": changes}, open(os.path.join(OUT, "reagent-changes.json"), "w"), indent=0)
    for rows in out.values():
        for row in rows:
            row.pop("id", None)
    say("sample recipe keys:", sorted(sample) if sample else None)
    say("sample recipe:", json.dumps(sample)[:1500] if sample else None)
    vendor_prices(tok, ns)
    if out:
        json.dump({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ns": ns, "professions": out},
                  open(os.path.join(OUT, "recipes.json"), "w"), separators=(",", ":"))
        say("wrote", sum(len(v) for v in out.values()), "recipes")


try:
    main()
finally:
    open(os.path.join(OUT, "recipes-probe.txt"), "w").write("\n".join(log) + "\n")
