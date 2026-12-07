#!/usr/bin/env python3
"""
How full are the piers at the Northern Fleet's bases? Measured from every Sentinel-1 pass.

No pier is drawn by hand. Each site is a box. For every pixel, its own history (ice-free months, one orbit
track at a time, because the radar sees a harbour differently from each direction) says what it is:
    bright in nearly every pass   land, pier, quay
    never bright                  open water
    bright in some passes         a berth: water where a ship sometimes lies
Per pass, the measure is how much of the berth water returns a strong echo (VV above 0 dB: steel), divided by
the usual amount on that track. 1.0 = as full as usual.

Tested on Severomorsk, 286 passes in 2026: two passes on different tracks within 14 h of each other differ by
0.15 (median), against a range of 0.5 to 1.5 over the year. So it shows large changes, not small ones.
On 27-29 Aug 2026 three passes on three tracks read 0.48, 0.39, 0.41.

    python scripts/berths.py fetch  --out DIR [--since 2026-01-01]     # download, about 1 unit per pass per site
    python scripts/berths.py series --out DIR                          # DIR/berths.json

Harbour ice looks like a ship to this method, so sites that freeze are left out.
"""

import argparse
import io
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests
import tifffile

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from src import copernicus  # noqa: E402

SITES = {                    # centre of the box (lat, lon), its side in km, pixels a side
    'severomorsk': (69.080, 33.400, 6, 600),       # 10 m pixels; piers checked by eye 2026-12-07
    'kola_north': (69.225, 33.390, 18, 300),       # 60 m overview of Polyarny, Olenya Bay and Gadzhiyevo: the second
                                                   # radar channel is often washed out by radio interference here
}
DB_MIN, DB_STEP = -45.0, 0.25   # stored as one byte per pixel: 0 = no data, else DB_MIN + (v - 1) * DB_STEP


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def box(site: str) -> list:
    lat, lon, side_km, _ = SITES[site]
    dlat = side_km / 2 / 111.32
    dlon = dlat / math.cos(math.radians(lat))
    return [round(lon - dlon, 5), round(lat - dlat, 5), round(lon + dlon, 5), round(lat + dlat, 5)]


def passes(token: str, site: str, since: datetime, until: datetime) -> list:
    """One entry per pass over the site (scenes within two minutes of each other are one pass)."""
    out, t = [], since
    while t < until:
        t1 = min(t + timedelta(days=20), until)                      # the catalogue returns at most 100 scenes
        for s in copernicus.find_scenes(token, box(site), iso(t), iso(t1)):
            if 'VH' not in (s['polarizations'] or []):
                continue
            if out and parse(s['time']) - parse(out[-1]['time']) <= timedelta(minutes=2):
                continue
            out.append({'time': s['time'], 'orbit': s['orbit'], 'direction': s['direction']})
        t = t1
    return out


def download(token: str, bbox: list, time_iso: str, px: int) -> np.ndarray:
    """VV and VH in decibels as bytes, shape (px, px, 2)."""
    t0 = parse(time_iso)
    body = {
        'input': {'bounds': {'bbox': bbox, 'properties': {'crs': 'http://www.opengis.net/def/crs/EPSG/0/4326'}},
                  'data': [{'type': 'sentinel-1-grd', 'dataFilter': {
                      'timeRange': {'from': (t0 - timedelta(minutes=1)).isoformat(), 'to': (t0 + timedelta(minutes=2)).isoformat()},
                      'mosaickingOrder': 'mostRecent'}}]},
        'output': {'width': px, 'height': px, 'responses': [{'identifier': 'default', 'format': {'type': 'image/tiff'}}]},
        'evalscript': "//VERSION=3\nfunction setup(){return{input:[{bands:['VV','VH','dataMask'],units:['LINEAR_POWER','LINEAR_POWER','DN']}],"
                      "output:{bands:2,sampleType:'UINT8'}}}\n"
                      f"function e(v){{return Math.min(255,Math.max(1,Math.round((10*Math.log10(Math.max(v,1e-6))-({DB_MIN}))/{DB_STEP})+1))}}\n"
                      "function evaluatePixel(s){if(!s.dataMask)return[0,0];return[e(s.VV),e(s.VH)]}",
    }
    for attempt in range(4):
        resp = requests.post(f'{copernicus.API}/process', json=body, timeout=300, headers={'Authorization': f'Bearer {token}'})
        if resp.status_code != 429:
            break
        import time
        time.sleep(5 * (attempt + 1))
    resp.raise_for_status()
    return tifffile.imread(io.BytesIO(resp.content)).astype(np.uint8)


def decibels(raw: np.ndarray) -> np.ndarray:
    return np.where(raw == 0, np.nan, DB_MIN + (raw.astype(np.float32) - 1) * DB_STEP)


BRIGHT_VH_DB = -13           # a pixel 'is bright' (defines berth water)
WATER_VH_DB = -21            # darker than this in nearly every pass: open water
DARK_VH_DB = -20             # a berth pixel must be this dark when empty
STEEL_VV_DB = 0              # strong echo inside berth water: a hull
MIN_PATCH_PX = 15            # berth patches smaller than 1,500 m2 are speckle
ICE_FREE_MONTHS = range(6, 11)
INTERFERENCE_DB, INTERFERENCE_SHARE = 8, 0.2    # VH this far above the pixel's usual value, over this share of the box


def load(out: Path, site: str, p: dict) -> np.ndarray:
    return decibels(np.load(out / site / f"{p['time'].replace(':', '').replace('-', '')}.npy"))


def berth_water(vh: np.ndarray, ice_free: np.ndarray) -> np.ndarray:
    """Pixels that are water when empty and bright in 10-90% of the ice-free passes, next to open water."""
    from scipy.ndimage import binary_dilation, label, sum as nd_sum
    s = vh[ice_free]
    p10, p90 = np.nanpercentile(s, [10, 90], axis=0)
    often = np.nanmean(s > BRIGHT_VH_DB, axis=0)
    m = (p10 < DARK_VH_DB) & (often >= 0.1) & (often <= 0.9) & binary_dilation(p90 < WATER_VH_DB, iterations=10)
    lab, n = label(m)
    sizes = nd_sum(m, lab, range(1, n + 1))
    return np.isin(lab, [i + 1 for i, size in enumerate(sizes) if size >= MIN_PATCH_PX])


def series(out: Path) -> None:
    """berths.json: per site, one row per pass: how full the berths are (1.0 = usual), and radio interference."""
    index = json.loads((out / 'passes.json').read_text())
    result = {}
    for site in SITES:
        tracks = {}
        for p in index.get(site, []):
            if (out / site / f"{p['time'].replace(':', '').replace('-', '')}.npy").exists():
                tracks.setdefault(p['orbit'], []).append(p)
        rows = []
        for orbit, ps in sorted(tracks.items()):
            both = np.stack([load(out, site, p) for p in ps])
            vv, vh = both[..., 0], both[..., 1]
            usual = np.nanmedian(vh, axis=0)
            ice_free = np.array([int(p['time'][5:7]) in ICE_FREE_MONTHS for p in ps])
            mask = berth_water(vh, ice_free)
            np.save(out / site / f'berth_water_{orbit}.npy', mask)
            area = np.array([float(((a > STEEL_VV_DB) & mask).sum()) for a in vv])
            norm = float(np.median(area)) or 1.0
            for p, a, b in zip(ps, area, vh):
                washed = float(np.nanmean(b > usual + INTERFERENCE_DB))
                rows.append({'time': p['time'], 'orbit': orbit, 'full': round(a / norm, 2),
                             'interference': round(washed, 3), 'usable': washed < INTERFERENCE_SHARE})
            print(f"{site} track {orbit}: {len(ps)} passes, berth water {mask.sum() / 100:.0f} ha")
        result[site] = sorted(rows, key=lambda r: r['time'])
    (out / 'berths.json').write_text(json.dumps(result, indent=0))


def fetch(out: Path, since: datetime, sites: list, only: int = 0) -> None:
    token = copernicus.get_token()
    started = datetime.now(timezone.utc)
    index = json.loads((out / 'passes.json').read_text()) if (out / 'passes.json').exists() else {}
    jobs = []
    for site in sites:
        (out / site).mkdir(parents=True, exist_ok=True)
        found = passes(token, site, since, started)
        index[site] = found
        todo = [p for p in found if not (out / site / f"{p['time'].replace(':', '').replace('-', '')}.npy").exists()]
        jobs += [(site, p) for p in (todo[-only:] if only else todo)]
        print(f"{site}: {len(found)} passes since {since:%Y-%m-%d}, {len(todo)} to download", flush=True)
    (out / 'passes.json').write_text(json.dumps(index, indent=1))

    state = {'token': token, 'at': started, 'done': 0, 'failed': 0, 'units': 0.0}

    def one(job):
        site, p = job
        if (datetime.now(timezone.utc) - state['at']) > timedelta(minutes=8):     # tokens last 10 minutes
            state['token'], state['at'] = copernicus.get_token(), datetime.now(timezone.utc)
        try:
            raw = download(state['token'], box(site), p['time'], SITES[site][3])
            np.save(out / site / f"{p['time'].replace(':', '').replace('-', '')}.npy", raw)
            state['done'] += 1
            state['units'] += copernicus.units(SITES[site][3], SITES[site][3], bands=2)
        except Exception as exc:
            state['failed'] += 1
            print(f"  {site} {p['time']}: {exc}", flush=True)
        if (state['done'] + state['failed']) % 50 == 0:
            print(f"  {state['done']} downloaded, {state['failed']} failed", flush=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, jobs))
    print(f"{state['done']} downloaded ({state['units']:.0f} units), {state['failed']} failed", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('what', choices=['fetch', 'series'])
    ap.add_argument('--out', required=True)
    ap.add_argument('--since', default='2026-01-01')
    ap.add_argument('--only', type=int, default=0, help='download only the newest N passes per site (to try it out)')
    ap.add_argument('--sites', default=','.join(SITES))
    a = ap.parse_args()
    out = Path(a.out)
    if a.what == 'fetch':
        fetch(out, parse(a.since + 'T00:00:00Z'), a.sites.split(','), a.only)
    else:
        series(out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
