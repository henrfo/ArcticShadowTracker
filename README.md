# Arctic Shadow Tracker

Shows which Russian, Chinese and shadow-fleet ships are off the Norwegian coast right now,
and flags the ones that switch off their AIS transponder to hide. Made by .

**Live:** https://henrfo.github.io/ArcticShadowTracker/

## How it works

| Job (GitHub Actions) | Script | Output |
|---|---|---|
| AIS, several times a day | `scripts/suspicious_activity_detection/detect_anomalies.py` | `watch.json`: watched ships, 48 h tracks, AIS-off events |
| Radar, daily | `scripts/collect_satellite.py` → `detect_vessels_cfar.py` → `correlate_detections.py` | `radar.json`: Sentinel-1 ship detections matched with AIS |
| Sanctions list, weekly | `src/shadow_fleet_crawler.py` | `src/shadow_fleet.json` (OpenSanctions, by IMO) |

The page is one file, `web/index.html`, reading `watch.json` and `radar.json`.
GitHub Pages serves it; `app.py` serves the same page on Fly.io.

- **Watched ships** (`src/watchlist.py`): on a sanctions/shadow-fleet list (by IMO), Russian- or
  Chinese-flagged, or tankers under flags typical of the shadow fleet.
- **AIS off**: a silence over 3 h that began while Norwegian coast stations should still hear the ship.
  Ships sailing out of range are not flagged.
- **Radar**: ships found in the VH channel of Sentinel-1 (40 m pixels), matched to BarentsWatch AIS
  positions interpolated to the image time. Big, bright objects with no AIS are listed as "on radar, no AIS".

## Setup

GitHub secrets: `BARENTSWATCH_CLIENT_SECRET`, `SENTINEL_CLIENT_ID`, `SENTINEL_CLIENT_SECRET`,
`ACTIONS_DEPLOY_KEY`, `FLY_API_TOKEN`. Locally, put the same in `config.yaml` (git-ignored):

```yaml
barentswatch: {client_id: "you@example.com:ClientName", client_secret: "..."}
sentinel_hub: {client_id: "...", client_secret: "..."}
```

```bash
pip install -r requirements.txt
python scripts/suspicious_activity_detection/detect_anomalies.py   # writes data/watch.json
cd web && cp ../data/watch.json . && python -m http.server          # open http://localhost:8000
```

Data: BarentsWatch / Norwegian Coastal Administration (NLOD), OpenSanctions (CC BY-NC 4.0),
Copernicus Sentinel-1 (ESA).
