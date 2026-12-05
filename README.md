# Forever prices

Live Horde auction house prices for WoW: Forever (US PvP), fetched from Blizzard's API every hour (cron-job.org triggers the GitHub Action).

- `index.html`: phone page with every current price and a copy button
- `dashboard/`: the Ping Ah Dashboard, which loads prices and history from this repo
- `history/`: one snapshot of every item per run (`history/index.json` lists them)
- `forever_prices.py`: the fetch script (also runs on a PC with `bnet.txt`)
