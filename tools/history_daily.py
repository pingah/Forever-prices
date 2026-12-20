"""Daily price summaries for the dashboard's long-range charts.

The hourly snapshots (history/<day>/<HHMM>.json) are about 230 KB each, so loading months of them would be
hundreds of megabytes. This folds each finished day into one file, history/daily/<day>.json, holding every
item's median lowest price and median listing count for that day. The dashboard loads hourly snapshots for
the last week and these daily files for everything before it.

Only days that are finished (before today, UTC) and not yet summarised are built, so a run is quick.
Run with --all to rebuild every day.
"""
import json, os, statistics, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(HERE, "..", "history")
OUT = os.path.join(HIST, "daily")


def build_day(day):
    files = sorted(f for f in os.listdir(os.path.join(HIST, day)) if f.endswith(".json"))
    prices, avails = {}, {}
    for f in files:
        try:
            snap = json.load(open(os.path.join(HIST, day, f), encoding="utf-8"))
        except Exception:
            continue
        for name, v in (snap.get("p") or {}).items():
            if not v or not v[0]:
                continue
            prices.setdefault(name, []).append(v[0])
            avails.setdefault(name, []).append(v[1] if len(v) > 1 and v[1] is not None else 0)
    p = {n: [round(statistics.median(ps)), round(statistics.median(avails[n]))] for n, ps in prices.items()}
    return {"at": day + "T12:00:00Z", "daily": True, "snaps": len(files), "p": p}


def main():
    rebuild = "--all" in sys.argv
    os.makedirs(OUT, exist_ok=True)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    days = sorted(d for d in os.listdir(HIST) if len(d) == 10 and d[4] == "-" and os.path.isdir(os.path.join(HIST, d)))
    built = 0
    for day in days:
        if day >= today:
            continue
        dest = os.path.join(OUT, day + ".json")
        if os.path.exists(dest) and not rebuild:
            continue
        doc = build_day(day)
        if not doc["p"]:
            continue
        json.dump(doc, open(dest, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        built += 1
    index = []
    for f in sorted(os.listdir(OUT)):
        if f.endswith(".json") and f != "index.json":
            index.append({"d": f[:-5], "at": f[:-5] + "T12:00:00Z", "f": "daily/" + f})
    json.dump({"days": index}, open(os.path.join(OUT, "index.json"), "w", encoding="utf-8"), separators=(",", ":"))
    print(f"Daily summaries: {built} built, {len(index)} days in total")


if __name__ == "__main__":
    main()
