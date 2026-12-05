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
for u in ["https://nether.wowhead.com/forever/tooltip/item/287014", "https://nether.wowhead.com/tooltip/item/287014?dataEnv=17", "https://nether.wowhead.com/tooltip/item/287014?dataEnv=4"]:
    try:
        r = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read()[:160]
        log.append(f"{u} -> {r!r}")
    except Exception as e:  # noqa: BLE001
        log.append(f"{u} -> {e!r}")
os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
open(os.path.join(HERE, "data", "name-probe.txt"), "w").write("\n".join(log) + "\n")
print("\n".join(log))
