# Arctic Shadow Tracker

Satellite images checked against where ships say they are in Arctic waters.

Technically: Copernicus Sentinel-1 radar compared with AIS in Norwegian and Barents waters, to find ships that are not
where their AIS says, and ships that are not on AIS at all.

**Live:** https://arcticshadowtracker.eu (mirror: https://henrfo.github.io/ArcticShadowTracker/) ·
**Method:** [methodology.html](https://arcticshadowtracker.eu/methodology.html) ·
**Feed:** [feed.xml](https://arcticshadowtracker.eu/feed.xml)

## Findings

A finding is radar contradicting AIS. Each one has its own page with every radar image, the scene it came from, the
sea state, and a check that radar was seeing ships in that image.

- **No ship at the AIS position.** Example:
  [AST-2026-005](https://arcticshadowtracker.eu/finding/AST-2026-005.html), JASMINE 8.
  - Radar showed the ship at its broadcast position on 26 and 27 November 2026.
  - It then showed empty sea there in every image from 29 November.
  - In the same images, radar found 22 of 22 nearby control ships.
- **A ship that is not on AIS.** Example:
  [AST-2026-007](https://arcticshadowtracker.eu/finding/AST-2026-007.html): a ship not on AIS stayed about 1 nm from the
  coast guard ship KV BARENTSHAV in six radar images, 1 to 7 December 2026.

Weaker signals stay in the log on the page and get no issue:
- AIS gaps without a radar image;
- slowdowns over subsea cables and pipelines;
- invalid IMO numbers.

Radar does not show whose ship an echo is. Findings record what the data shows, not intent.

## How it runs

Nothing is run by hand. A timer on the Fly.io server (`app.py`) starts the GitHub Actions jobs, because GitHub's own
schedule runs them hours late.

| Job | Every | Scripts | Does |
|---|---|---|---|
| AIS (`arctic_monitor.yml`) | 15 min | `scripts/suspicious_activity_detection/detect_anomalies.py` | Ships on AIS in Norwegian waters by category; AIS gaps inside reliable coverage; behaviour over subsea infrastructure; identity checks |
| | | `scripts/export.py`, `scripts/pages.py` | Builds the site: downloads, one page per finding with its link-preview image, `feed.xml` |
| Radar (`satellite_monitor.yml`) | 3 h | `scripts/verify_watched.py` | Every cargo ship and tanker of 100 m or more in Norwegian zones, compared with each new Sentinel-1 image of its AIS position. Each image without the ship also checks the nearest other ships in the same image (controls) and records the sea state |
| | | `scripts/scan.py --job` | Sea scan of five areas (Bear Island ground, Varanger approaches, North Cape approaches, Andøya and Vesterålen offshore, the Svalbard cable corridor): every ship-sized object radar sees, minus ships on AIS and fixed objects |
| | | `scripts/beside.py --follow` | Ships on AIS with an object without AIS close by: looks back along their track and opens a case when it is there twice |
| | | `scripts/investigate.py`, `scripts/crosscheck_dk.py` | Radar images during AIS gaps; Danish AIS cross-check for gaps south of 60°N |
| | | `scripts/notify.py` | One GitHub issue per finding; comments on new images; closes it when the finding ends |
| Sanctions (`shadow-fleet-update.yml`) | weekly | `src/shadow_fleet_crawler.py` | Sanctions and shadow-fleet lists from OpenSanctions, matched by IMO |

Corrections: reply to GitHub's email about a finding with `not a finding: <reason>` (only the owner's account counts),
or close its issue with the label `not a finding` and a one-line comment; within 15 minutes the case is set aside with
that reason and stays in the log. Findings go to Bluesky
([@arcticshadowtrack.bsky.social](https://bsky.app/profile/arcticshadowtrack.bsky.social)) only after standing for 24 hours;
a post about a finding set aside later gets a reply.

Findings end on their own:
- radar shows the ship at its AIS position again;
- the ship has been off AIS in Norwegian coverage for 3 days;
- 10 days pass without an image of the position;
- for a ship not on AIS: it is missing from 3 images in a row.

The monthly Copernicus quota is counted in `data/units.json`, and the jobs stop below the limit.

Also in the repository:
- `scripts/berths.py`: pier changes at Severomorsk from same-satellite, same-track radar pairs; tested, not scheduled.
- `scripts/backtest.py`: replays the AIS rules over 14 days.

## Data

| Source | Used for | Licence |
|---|---|---|
| BarentsWatch AIS (Norwegian Coastal Administration) | Positions, tracks, coverage, Norwegian satellite AIS | NLOD |
| Kystdatahuset (Norwegian Coastal Administration) | All AIS positions in an area at once, for the sea scan | NLOD |
| Danish Maritime Authority AIS | Cross-check of gaps south of 60°N | As published |
| Copernicus Sentinel-1 (Copernicus Data Space Ecosystem) | Radar images | Copernicus licence; contains modified Copernicus Sentinel data 2026 |
| OpenSanctions | Sanctions and shadow-fleet lists | CC BY-NC 4.0, non-commercial |
| Open-Meteo | Wave height and wind for each radar image | CC BY 4.0 |
| Global Fishing Watch | Names, flags and owners of finding ships; AIS presence and port visits in an area (by hand) | Non-commercial; credit Global Fishing Watch |
| gpsjam.org | GPS interference reported by aircraft, map layer | Credit gpsjam.org |
| TeleGeography, EMODnet, Kartverket, OurAirports | Cables, pipelines, zones, airports | As published |

Published data:
- [ships.csv](https://arcticshadowtracker.eu/ships.csv) and [ships.geojson](https://arcticshadowtracker.eu/ships.geojson);
- [cases.csv](https://arcticshadowtracker.eu/cases.csv) and [cases.geojson](https://arcticshadowtracker.eu/cases.geojson);
- the feed;
- the radar pictures on the [`radar-images`](https://github.com/henrfo/ArcticShadowTracker/tree/radar-images) branch.

Because of the OpenSanctions fields, the combined data is for non-commercial use.

## Limits

- **Radar:** Sentinel-1 does not image every place every day. It misses small ships, and detection gets weaker in rough
  sea, so each image carries its sea state and control ships.
- **AIS:** Norwegian receivers do not hear everything near the edge of their range; the coverage rules exist for this.
- **Sea scan:** it covers five areas, not all Norwegian waters.
- **The page:** it shows the categories it follows, so a ship outside them (such as JASMINE 8) appears through its
  finding only.

## Setup

GitHub secrets:
- `BARENTSWATCH_CLIENT_SECRET`
- `SENTINEL_CLIENT_ID`, `SENTINEL_CLIENT_SECRET`
- `ACTIONS_DEPLOY_KEY`
- `FLY_API_TOKEN`

Fly secret: `GH_DISPATCH_TOKEN`, a fine-grained token for this repository with Actions read and write.

Locally, `config.yaml` (git-ignored):

```yaml
barentswatch: {client_id: "you@example.com:ClientName", client_secret: "..."}
copernicus: {username: "...", password: "..."}
```

Useful by hand:
- `python scripts/verify_watched.py --ship <MMSI> --since <date> [--write]`: any ship, every image since a date.
- `python scripts/beside.py --ship <MMSI> --since <date> [--write]`: a ship not on AIS next to this one.
- `python scripts/scan.py --bbox ... --start ... --end ... --out DIR`: the sea scan for any box.

The page is one file, `web/index.html`, with `web/methodology.html` beside it. Both are served by GitHub Pages and
the same Flask app on Fly.io.

Made by . Contact: [GitHub issues](https://github.com/henrfo/ArcticShadowTracker/issues/new).
