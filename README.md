# Arctic Shadow Tracker

Watches Russian, Chinese and shadow-fleet ships off Norway and investigates the ones that switch AIS off:
when a watched ship goes dark it opens a case, checks satellite radar images taken during the silence
("is the ship still there?"), and posts the findings as a GitHub issue. Made by .

**Live:** https://arcticshadowtracker.eu (mirror: https://henrfo.github.io/ArcticShadowTracker/)

## How it works

| Job (GitHub Actions) | Script | Does |
|---|---|---|
| AIS, several times a day | `scripts/suspicious_activity_detection/detect_anomalies.py` | Finds watched ships that went silent inside coast-station coverage, opens/closes cases in `data/cases.json`, writes `watch.json` for the page |
| Radar, every 6 h (only if a case is open) | `scripts/investigate.py` | For each case: Sentinel-1 images during the silence → expected position → ship-sized echo without AIS there? |
| Radar job | `scripts/crosscheck_dk.py` | Cases south of 60°N: if Danish AIS (published ~3 days later) heard the ship during its silence, the case is cleared |
| Both | `scripts/notify.py` | One GitHub issue per case: opened, radar verdicts as comments, closed when the ship is back or cleared |
| Sanctions list, weekly | `src/shadow_fleet_crawler.py` | `src/shadow_fleet.json` from OpenSanctions (matched by IMO) |

A silence only opens a case where Norwegian receivers reliably hear every ship (`src/zones.py`: territorial
waters + 15 km, or 25 km around offshore platforms) and other ships right there were heard at the same time.
Near the edge of Norwegian range a ship that sails away looks exactly like one that switched AIS off; the
14-day backtest (`scripts/backtest.py`) found three such cases, and Danish AIS showed one of them transmitting
all along.

Modules: `src/watchlist.py` (which ships), `src/cases.py` (case file), `src/radar.py` (ship detection in
Sentinel-1 VH), `src/barentswatch.py` and `src/copernicus.py` (APIs).

The page is one file, `web/index.html`, reading `watch.json` and `cases.json` from GitHub Pages; radar
pictures are on the `radar-images` branch (replaced each run, no history). `app.py` serves the same page on Fly.io.

## Setup

GitHub secrets: `BARENTSWATCH_CLIENT_SECRET`, `SENTINEL_CLIENT_ID`, `SENTINEL_CLIENT_SECRET`,
`ACTIONS_DEPLOY_KEY`, `FLY_API_TOKEN`. Locally, `config.yaml` (git-ignored):

```yaml
barentswatch: {client_id: "you@example.com:ClientName", client_secret: "..."}
copernicus: {username: "...", password: "..."}
```

```bash
pip install -r requirements.txt
python scripts/suspicious_activity_detection/detect_anomalies.py   # watch.json + cases.json
python scripts/investigate.py                                      # radar checks for open cases
python scripts/notify.py --dry-run                                 # print what would be posted
```

Data: BarentsWatch / Norwegian Coastal Administration (NLOD), OpenSanctions (CC BY-NC 4.0),
Copernicus Sentinel-1 (ESA).
