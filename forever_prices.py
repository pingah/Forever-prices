#!/usr/bin/env python3
"""
Forever AH prices -> Auctionator-style export for the Ping Ah Dashboard.

Pulls the live WoW: Forever auction house from Blizzard's Game Data API and writes
prices.csv in the same format as Auctionator's "Export Results", so you can paste it
straight into the dashboard's Prices tab.

Needs only Python 3.8+ (no installs). Set your Battle.net API client first:
  Windows (PowerShell):  $env:BNET_ID="..."; $env:BNET_SECRET="..."
  Mac / Linux:           export BNET_ID=... BNET_SECRET=...
or put them in a file called bnet.txt next to this script (ID on line 1, secret on line 2).

Usage:
  python forever_prices.py            prices for every item in items.txt (or every item if there's no items.txt)
  python forever_prices.py --all      every item on the auction house
  python forever_prices.py --house 113 --region us
"""
import argparse, base64, csv, io, json, os, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
# Horde houses by ruleset (community-mapped, Nov 2026): PvP 113, Normal 114, Hardcore 115, RP 120, RP-PvP 124
DEFAULT_HOUSE, DEFAULT_RULESET = 113, 1


def creds():
    cid, sec = os.environ.get("BNET_ID"), os.environ.get("BNET_SECRET")
    p = os.path.join(HERE, "bnet.txt")
    if (not cid or not sec) and os.path.exists(p):
        lines = [l.strip() for l in open(p, encoding="utf-8-sig") if l.strip()]
        if len(lines) >= 2: cid, sec = lines[0], lines[1]
    if not cid or not sec:
        sys.exit("No API client found. Set BNET_ID and BNET_SECRET, or create bnet.txt (ID on line 1, secret on line 2).")
    return cid, sec


def token(cid, sec):
    req = urllib.request.Request("https://oauth.battle.net/token", data=b"grant_type=client_credentials",
                                 headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode(),
                                          "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        if e.code in (400, 401):
            print("\nBattle.net rejected your Client ID / secret (error %d)." % e.code)
            print("  Client ID read: %s...%s  (%d characters, should be 32)" % (cid[:4], cid[-4:], len(cid)))
            print("  Secret read:    %s...%s  (%d characters, should be 32)" % (sec[:2], sec[-2:], len(sec)))
            print("  Check bnet.txt: line 1 = Client ID, line 2 = the CURRENT secret on develop.battle.net.")
            sys.exit(1)
        raise


def get(region, path, ns, tok, tries=3):
    url = f"https://{region}.api.blizzard.com{path}?" + urllib.parse.urlencode({"namespace": f"{ns}-{region}", "locale": "en_US"})
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    import gzip; raw = gzip.decompress(raw)
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            if e.code == 429 or e.code >= 500: time.sleep(2 * (i + 1)); continue
            raise
        except urllib.error.URLError:
            time.sleep(2 * (i + 1))
    return None


def wanted_names():
    """items.txt = the dashboard's 'Alch Everything' list (paste it in). Returns a set of lowercase names, or None for everything."""
    p = os.path.join(HERE, "items.txt")
    if not os.path.exists(p): return None
    text = open(p, encoding="utf-8-sig").read()
    names = set()
    for part in text.replace("\n", "^").split("^"):
        part = part.strip().strip('"').strip()
        if part and not part.lower().startswith("alch "): names.add(part.lower())
    return names or None


def wago_names(ids):
    """Names for item IDs from WoW Forever's ItemSparse table on wago.tools (the live "wowf" build)."""
    hdr = {"User-Agent": "forever-prices"}
    builds = json.loads(urllib.request.urlopen(urllib.request.Request("https://wago.tools/api/builds", headers=hdr), timeout=60).read())
    live = [b["version"] for b in builds.get("wowf") or [] if isinstance(b, dict) and b.get("version")]
    if not live: return {}
    raw = urllib.request.urlopen(urllib.request.Request(f"https://wago.tools/db2/ItemSparse/csv?build={live[0]}", headers=hdr), timeout=300).read().decode("utf-8-sig")
    out = {}
    for row in csv.DictReader(io.StringIO(raw)):
        try: i = int(row.get("ID") or 0)
        except ValueError: continue
        if i in ids:
            n = row.get("Display_lang") or row.get("Display") or ""
            if n: out[i] = n
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="us")
    ap.add_argument("--house", type=int, default=DEFAULT_HOUSE)
    ap.add_argument("--ruleset", type=int, default=DEFAULT_RULESET)
    ap.add_argument("--all", action="store_true", help="every item, ignoring items.txt")
    ap.add_argument("--out", default=os.path.join(HERE, "prices.csv"))
    a = ap.parse_args()

    tok = token(*creds())
    base = f"/data/wow/ruleset/{a.ruleset}/auctions/{a.house}"
    print(f"Fetching house {a.house} ({a.region.upper()})...")
    house = get(a.region, base, "dynamic-forever", tok) or {}
    comm = get(a.region, base + "/commodities", "dynamic-forever", tok) or {}

    # lowest price per unit and total quantity, per item id
    best, qty = {}, {}
    def add(iid, unit, q):
        if unit is None or unit <= 0: return
        if iid not in best or unit < best[iid]: best[iid] = unit
        qty[iid] = qty.get(iid, 0) + (q or 1)
    for x in comm.get("auctions", []) or []:
        add(x["item"]["id"], x.get("unit_price"), x.get("quantity"))
    for x in house.get("auctions", []) or []:
        q = x.get("quantity") or 1
        if x.get("buyout"): add(x["item"]["id"], x["buyout"] / q, q)
    print(f"  {sum(qty.values()):,} items listed across {len(best):,} different items")

    # names: cached, then Forever static data, then Classic Era static data (covers most old items Forever's API misses)
    cache_p = os.path.join(HERE, "names.json")
    names = json.load(open(cache_p, encoding="utf-8")) if os.path.exists(cache_p) else {}
    # look up new items, and every 6 hours retry the ones that had no name (new Forever items often
    # appear in the static API a while after they reach the auction house)
    meta = names.pop("_meta", {}) if isinstance(names.get("_meta"), dict) else {}
    retry = time.time() - meta.get("retried", 0) > 6 * 3600
    todo = [i for i in best if str(i) not in names or (retry and not names.get(str(i)))]
    if todo:
        print(f"  looking up {len(todo):,} item names...")
        def look(i):
            for ns in ("static-forever", "static-classic1x", "static-classic"):
                d = get(a.region, f"/data/wow/item/{i}", ns, tok, tries=2)
                if d and d.get("name"):
                    n = d["name"]; return i, n if isinstance(n, str) else n.get("en_US")
            return i, None
        with ThreadPoolExecutor(max_workers=16) as ex:
            for i, n in ex.map(look, todo):
                if n or not names.get(str(i)): names[str(i)] = n
        if retry: meta["retried"] = time.time()
    missing = [i for i in best if not names.get(str(i))]
    # still nameless: Forever's own item table from wago.tools, at most once a day
    if missing and time.time() - meta.get("wago", 0) > 20 * 3600:
        meta["wago"] = time.time()
        try:
            n0 = wago_names(set(missing))
            for i, n in n0.items(): names[str(i)] = n
            print(f"  named {len(n0)} of {len(missing)} new items from Forever's item table")
        except Exception as e:  # noqa: BLE001
            print("  item table lookup failed:", repr(e))
    json.dump({**names, "_meta": meta}, open(cache_p, "w", encoding="utf-8"), ensure_ascii=False, indent=0)

    want = None if a.all else wanted_names()
    rows, unnamed = [], 0
    for i, price in best.items():
        n = names.get(str(i))
        if not n: unnamed += 1; continue
        if want is not None and n.lower() not in want: continue
        rows.append((round(price), n, qty[i]))
    rows.sort(key=lambda r: r[1].lower())

    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_NONNUMERIC, lineterminator="\n")
    w.writerow(["Price", "Name", "Item Level", "Owned?", "Available"])
    for p, n, q in rows: w.writerow([p, n, 0, "", q])
    text = buf.getvalue()
    open(a.out, "w", encoding="utf-8").write(text)
    print(f"Wrote {len(rows):,} prices to {a.out}" + (f" ({unnamed} items skipped: no name found)" if unnamed else ""))

    # price history: one snapshot per run (every item), read by the dashboard
    if want is None:
        now = time.gmtime()
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", now)
        rel = time.strftime("%Y-%m-%d/%H%M.json", now)
        hdir = os.path.join(HERE, "history")
        os.makedirs(os.path.join(hdir, time.strftime("%Y-%m-%d", now)), exist_ok=True)
        snap = {"at": at, "p": {n: [p, q] for p, n, q in rows}}
        json.dump(snap, open(os.path.join(hdir, rel), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        idx_p = os.path.join(hdir, "index.json")
        idx = json.load(open(idx_p, encoding="utf-8")) if os.path.exists(idx_p) else {"snaps": []}
        idx["snaps"] = [s for s in idx["snaps"] if s["f"] != rel] + [{"at": at, "f": rel, "n": len(rows)}]
        idx["snaps"].sort(key=lambda s: s["at"])
        json.dump(idx, open(idx_p, "w", encoding="utf-8"), separators=(",", ":"))
        print(f"Saved history snapshot history/{rel}")

    # copy to clipboard when run on a PC
    try:
        if sys.platform == "win32": subprocess.run("clip", input=text.encode("utf-16le"), check=True, shell=True)
        elif sys.platform == "darwin": subprocess.run(["pbcopy"], input=text.encode(), check=True)
        else: raise OSError
        print("Copied to your clipboard: paste it into the dashboard's Prices tab.")
    except Exception:
        pass

    # phone-friendly page with a copy button (used by the GitHub version)
    stamp = time.strftime("%a %d %b, %H:%M UTC", time.gmtime())
    html = f"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Forever AH prices</title><style>body{{font:16px system-ui;margin:0;padding:16px;background:#13111a;color:#ece9f3}}
button{{font:inherit;font-weight:600;padding:14px 20px;border:0;border-radius:10px;background:#a98bff;color:#16121f;width:100%}}
textarea{{width:100%;height:50vh;margin-top:12px;background:#1c1925;color:#ece9f3;border:1px solid #2f2b3b;border-radius:8px;font:12px monospace}}</style></head>
<body><h1 style="font-size:20px">Horde AH prices</h1><p>Updated {stamp} · {len(rows):,} items</p>
<p><a href="dashboard/" style="color:#a98bff;font-weight:600">Open the Ping Ah Dashboard →</a></p>
<button id=b>Copy all prices</button><textarea id=t readonly>{text.replace("&", "&amp;").replace("<", "&lt;")}</textarea>
<script>b.onclick=async()=>{{try{{await navigator.clipboard.writeText(t.value);b.textContent="Copied. Now paste it into the dashboard"}}catch(e){{t.select();document.execCommand("copy");b.textContent="Copied"}}}}</script></body></html>"""
    open(os.path.join(HERE, "index.html"), "w", encoding="utf-8").write(html)


if __name__ == "__main__":
    main()
