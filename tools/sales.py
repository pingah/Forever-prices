#!/usr/bin/env python3
"""
Estimate what sold on the AH since the last price run, by comparing listings hour to hour.
Blizzard's API never says "sold", only that a listing is gone, so each vanished listing is judged:

  - it had SHORT time left        -> may have expired: not counted
  - a cheaper listing of the same item survived from last hour -> nobody buys over a cheaper one: cancelled
  - a new listing of the same item with the same quantity appeared at a lower price -> a repost: cancelled
  - otherwise (it was at or near the bottom of the market) -> counted as sold
  - a listing that kept its ID but lost quantity -> those units definitely sold

Reads listings/prev.json (last run, restored from GitHub's cache) and listings/now.json (this run),
adds this hour's counts to data/sales.json, then makes now.json the new prev.json.
data/sales.json: {"updated": time, "days": {"YYYY-MM-DD": {item name: [units sold, listings sold]}},
                  "hours": {"YYYY-MM-DD": hours compared that day}}   (last 14 days)
"""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
LD = os.path.join(ROOT, "listings")
OUT = os.path.join(ROOT, "data", "sales.json")
KEEP_DAYS = 14


def main():
    try: now = json.load(open(os.path.join(LD, "now.json")))
    except Exception: print("No listings this run."); return 0
    prev = None
    try: prev = json.load(open(os.path.join(LD, "prev.json")))
    except Exception: pass
    try: sales = json.load(open(OUT, encoding="utf-8"))
    except Exception: sales = {"days": {}, "hours": {}}
    names = json.load(open(os.path.join(ROOT, "names.json"), encoding="utf-8"))
    from datetime import datetime
    gap_h = None
    if prev:
        t0 = datetime.fromisoformat(prev["at"].replace("Z", "+00:00")); t1 = datetime.fromisoformat(now["at"].replace("Z", "+00:00"))
        gap_h = (t1 - t0).total_seconds() / 3600
    if prev and gap_h is not None and gap_h <= 0.2:
        # two runs minutes apart (cron-job.org and GitHub's backup): keep comparing from the older one
        os.remove(os.path.join(LD, "now.json")); print(f"Runs only {gap_h * 60:.0f} min apart; waiting for the next one."); return 0
    if not prev or gap_h is None or gap_h > 3:
        print("No usable previous run" + (f" ({gap_h:.1f}h gap)" if gap_h else "") + "; starting fresh.")
    else:
        P, N = prev["l"], now["l"]
        survivors_min, new_by_item = {}, {}
        for aid, (iid, q, unit, tl) in N.items():
            if aid in P: survivors_min[iid] = min(survivors_min.get(iid, unit), unit)
            else: new_by_item.setdefault(iid, []).append([q, unit, False])
        day = now["at"][:10]
        today = sales["days"].setdefault(day, {})
        sold_l = sold_u = cancelled = expired = 0
        def add(iid, units, listings):
            n = names.get(str(iid))
            if not n: return
            cur = today.setdefault(n, [0, 0]); cur[0] += units; cur[1] += listings
        for aid, (iid, q, unit, tl) in P.items():
            if aid in N:
                q2 = N[aid][1]
                if q2 < q: add(iid, q - q2, 0); sold_u += q - q2
                continue
            if tl <= 1: expired += 1; continue
            if survivors_min.get(iid, unit + 1) < unit * 0.999: cancelled += 1; continue
            rep = next((x for x in new_by_item.get(iid, []) if not x[2] and x[0] == q and x[1] < unit), None)
            if rep: rep[2] = True; cancelled += 1; continue
            add(iid, q, 1); sold_l += 1; sold_u += q
        sales["hours"][day] = round(sales["hours"].get(day, 0) + gap_h, 2)
        print(f"Compared {len(P):,} -> {len(N):,} listings over {gap_h:.1f}h: about {sold_l:,} listings ({sold_u:,} units) sold, "
              f"{cancelled:,} cancelled or reposted, {expired:,} near expiry")
    keep = sorted(sales["days"])[-KEEP_DAYS:]
    sales["days"] = {d: sales["days"][d] for d in keep}
    sales["hours"] = {d: sales["hours"][d] for d in keep if d in sales["hours"]}
    sales["updated"] = now["at"]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(sales, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    os.replace(os.path.join(LD, "now.json"), os.path.join(LD, "prev.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
