#!/usr/bin/env python3
"""One-off: why do some auction items have no name? Writes data/name-probe.txt."""
import csv, io, json, os, sys, urllib.error, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from forever_prices import creds, token  # noqa: E402
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
names = json.load(open(os.path.join(HERE, "names.json")))
miss = sorted((k for k, v in names.items() if not v and k != "_meta"), key=int)
log = [f"{len(miss)} nameless: {miss[:8]} ... {miss[-8:]}"]
tok = token(*creds())
for iid in miss[:4] + miss[-4:]:
    for ns in ("static-forever", "static-classic1x"):
        for path in (f"/data/wow/item/{iid}", f"/data/wow/media/item/{iid}"):
            url = f"https://us.api.blizzard.com{path}?" + urllib.parse.urlencode({"namespace": f"{ns}-us", "locale": "en_US"})
            try:
                r = urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"}), timeout=30)
                log.append(f"{iid} {ns} {path.split('/')[3]} 200 {r.read()[:200]!r}")
            except urllib.error.HTTPError as e:
                log.append(f"{iid} {ns} {path.split('/')[3]} {e.code}")
hdr = {"User-Agent": "forever-prices"}
b = json.loads(urllib.request.urlopen(urllib.request.Request("https://wago.tools/api/builds", headers=hdr), timeout=60).read())
live = [x["version"] for x in b.get("wowf") or []][:3]
log.append(f"wowf builds {live}")
ids = set(int(x) for x in miss)
for table in ("ItemSparse", "ItemSearchName", "Item"):
    for q in ("", "&hotfixes=true"):
        try:
            raw = urllib.request.urlopen(urllib.request.Request(f"https://wago.tools/db2/{table}/csv?build={live[0]}{q}", headers=hdr), timeout=300).read().decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(raw)))
            hit = [r for r in rows if r.get("ID", "").isdigit() and int(r["ID"]) in ids]
            mx = max((int(r["ID"]) for r in rows if r.get("ID", "").isdigit()), default=0)
            log.append(f"wago {table}{q}: {len(rows)} rows, max ID {mx}, cols {list(rows[0])[:8] if rows else None}, matches {len(hit)} e.g. {[ (r.get('ID'), r.get('Display_lang') or r.get('Display')) for r in hit[:3]]}")
        except Exception as e:  # noqa: BLE001
            log.append(f"wago {table}{q} failed {e!r}")
os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
open(os.path.join(HERE, "data", "name-probe.txt"), "w").write("\n".join(log) + "\n")
print("\n".join(log))
