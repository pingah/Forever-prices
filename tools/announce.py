"""Daily #announcements roundup: every dashboard change since the last roundup, in one post.

Run every hour by prices.yml; it only posts once a day, on the first run at or after 5pm Brisbane (07:00 UTC).
The time of the last roundup is kept in data/discord.json ("announce_at"), so nothing is skipped or posted twice,
however late a run is. Flags: --now (post now, whatever the time), --since ISO (start from this time), --dry-run.
"""
import datetime as dt, json, os, subprocess, sys, urllib.request

STATE = "data/discord.json"
POST_HOUR_UTC = 7   # 5pm Brisbane
DASH = "https://pingah.github.io/Forever-prices/dashboard/"
SKIP = ("New optional Azeroth look",)  # superseded the same day


def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True).stdout


def main():
    args = sys.argv[1:]
    now = dt.datetime.now(dt.timezone.utc)
    try:
        state = json.load(open(STATE))
    except (OSError, ValueError):
        state = {}
    last = state.get("announce_at")
    last = dt.datetime.fromisoformat(last) if last else None
    today_post = now.replace(hour=POST_HOUR_UTC, minute=0, second=0, microsecond=0)
    if "--now" not in args:
        if now < today_post:
            print("Before 5pm Brisbane; the roundup waits."); return
        if last and last >= today_post:
            print("Already posted today's roundup."); return
    since = args[args.index("--since") + 1] if "--since" in args else None
    start = dt.datetime.fromisoformat(since) if since else (last or now - dt.timedelta(days=1))
    if os.path.exists(".git/shallow"):  # Actions checks out one commit; fetch the window's history
        git("fetch", "-q", f"--shallow-since={(start - dt.timedelta(hours=2)).isoformat()}", "origin", "main")
        shas = git("log", "--reverse", "--format=%H", f"--since={start.isoformat()}", f"--until={now.isoformat()}", "FETCH_HEAD", "--", "dashboard").split()
    else:
        shas = git("log", "--reverse", "--format=%H", f"--since={start.isoformat()}", f"--until={now.isoformat()}", "--", "dashboard").split()
    print(len(shas), "dashboard commits since", start.isoformat())
    lines = []
    for sha in shas:
        body = git("log", "-1", "--format=%B", sha).strip()
        if not body or "[quiet]" in body or body.startswith(SKIP):
            continue
        head, *rest = body.split("\n")
        if ("• **" + head.strip() + "**") in lines:
            continue
        lines.append("• **" + head.strip() + "**")
        lines += ["  ◦ " + l.strip()[2:] for l in rest if l.strip().startswith("- ")]
    hook = os.environ.get("HOOK", "").strip()
    if lines and "--dry-run" not in args:
        if not hook:
            print("DISCORD_WEBHOOK_ANNOUNCE not set; skipping."); return
        body = {"username": "PingAh and Pals", "embeds": [{
            "title": "🛠️ Today's dashboard updates", "url": DASH, "color": 0xE9C46A,
            "description": "\n".join(lines)[:3800] + f"\n\n**[→ Open the dashboard]({DASH})**",
            "footer": {"text": "Refresh the page to get the new version."}}]}
        req = urllib.request.Request(hook, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "ping-ah-dashboard/1.0"})
        print("posted", urllib.request.urlopen(req, timeout=30).status)
    else:
        print("Nothing to announce." if not lines else "\n".join(lines))
    if "--dry-run" not in args:
        state["announce_at"] = now.isoformat()
        json.dump(state, open(STATE, "w"), indent=1, sort_keys=True)
        if os.environ.get("GITHUB_ACTIONS"):
            # save the time straight away, so a later step that fails to push can't make tomorrow repeat today
            git("-c", "user.name=price-bot", "-c", "user.email=price-bot@users.noreply.github.com", "commit", "-q", "-m", "Roundup posted [quiet]", "--", STATE)
            for _ in range(3):
                if subprocess.run(["git", "pull", "--rebase", "-q", "origin", "main"]).returncode != 0:
                    git("rebase", "--abort"); break
                if subprocess.run(["git", "push", "-q", "origin", "HEAD:main"]).returncode == 0:
                    break


if __name__ == "__main__":
    main()
