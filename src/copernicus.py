"""Copernicus Data Space: login, Sentinel-1 pass search, radar image download."""

import io
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import requests
from shapely.geometry import Point, shape
import tifffile
import yaml

BASE_DIR = Path(__file__).parent.parent
TOKEN_URL = 'https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token'
API = 'https://sh.dataspace.copernicus.eu/api/v1'
MAX_PX = 2500  # Process API limit per side


def get_token() -> str:
    """GitHub Actions: OAuth client (SENTINEL_CLIENT_ID/SECRET). Locally: Copernicus login in config.yaml."""
    cid, secret = os.getenv('SENTINEL_CLIENT_ID'), os.getenv('SENTINEL_CLIENT_SECRET')
    if cid and secret:
        data = {'grant_type': 'client_credentials', 'client_id': cid, 'client_secret': secret}
    else:
        cop = yaml.safe_load((BASE_DIR / 'config.yaml').read_text())['copernicus']
        data = {'grant_type': 'password', 'client_id': 'cdse-public',
                'username': cop['username'], 'password': cop['password']}
    resp = requests.post(TOKEN_URL, data=data, timeout=30)
    resp.raise_for_status()
    return resp.json()['access_token']


def find_passes(token: str, bbox: list, start_iso: str, end_iso: str) -> list:
    """Sentinel-1 images intersecting bbox in a time window: [{'time', 'bbox', 'id'}], oldest first (id: product name)."""
    resp = requests.post(f'{API}/catalog/1.0.0/search', timeout=60,
                         headers={'Authorization': f'Bearer {token}'},
                         json={'bbox': bbox, 'limit': 100, 'datetime': f'{start_iso}/{end_iso}',
                               'collections': ['sentinel-1-grd']})
    resp.raise_for_status()
    found = {f['properties']['datetime']: {'time': f['properties']['datetime'], 'bbox': f['bbox'], 'id': f.get('id')}
             for f in resp.json().get('features', [])}
    return [found[t] for t in sorted(found)]


def box_size_px(bbox: list, res_m: float) -> tuple:
    min_lon, min_lat, max_lon, max_lat = bbox
    w = (max_lon - min_lon) * 111_320 * math.cos(math.radians((min_lat + max_lat) / 2)) / res_m
    h = (max_lat - min_lat) * 111_320 / res_m
    scale = max(w, h) / MAX_PX
    if scale > 1:
        w, h = w / scale, h / scale
    return max(int(w), 1), max(int(h), 1)


def download_vh(token: str, bbox: list, time_iso: str, res_m: float = 40) -> np.ndarray:
    """VH radar backscatter (linear power, NaN = no data) for bbox, from the image taken at time_iso."""
    w, h = box_size_px(bbox, res_m)
    t0 = datetime.fromisoformat(time_iso.replace('Z', '+00:00'))
    body = {
        'input': {'bounds': {'bbox': bbox, 'properties': {'crs': 'http://www.opengis.net/def/crs/EPSG/0/4326'}},
                  'data': [{'type': 'sentinel-1-grd', 'dataFilter': {
                      'timeRange': {'from': (t0 - timedelta(minutes=1)).isoformat(),
                                    'to': (t0 + timedelta(minutes=2)).isoformat()},
                      'mosaickingOrder': 'mostRecent'}}]},
        'output': {'width': w, 'height': h, 'responses': [{'identifier': 'default', 'format': {'type': 'image/tiff'}}]},
        'evalscript': "//VERSION=3\nfunction setup(){return{input:[{bands:['VH'],units:'LINEAR_POWER'}],"
                      "output:{bands:1,sampleType:'FLOAT32'}}}\nfunction evaluatePixel(s){return [s.VH]}",
    }
    resp = requests.post(f'{API}/process', json=body, timeout=300, headers={'Authorization': f'Bearer {token}'})
    resp.raise_for_status()
    arr = tifffile.imread(io.BytesIO(resp.content)).astype(np.float32)
    return arr[..., 0] if arr.ndim == 3 else arr


def find_scenes(token: str, bbox: list, start_iso: str, end_iso: str) -> list:
    """Sentinel-1 scenes intersecting bbox: [{'time', 'geometry', 'orbit', 'direction'}], oldest first."""
    resp = requests.post(f'{API}/catalog/1.0.0/search', timeout=60,
                         headers={'Authorization': f'Bearer {token}'},
                         json={'bbox': bbox, 'limit': 100, 'datetime': f'{start_iso}/{end_iso}',
                               'collections': ['sentinel-1-grd']})
    resp.raise_for_status()
    found = {f['properties']['datetime']: {'time': f['properties']['datetime'], 'geometry': f['geometry'], 'id': f.get('id'),
                                           'orbit': f['properties'].get('sat:relative_orbit'),
                                           'direction': f['properties'].get('sat:orbit_state'),
                                           'polarizations': f['properties'].get('sar:polarizations'),
                                           'platform': f['properties'].get('platform')}
             for f in resp.json().get('features', [])}
    return [found[t] for t in sorted(found)]


def scene_at(token: str, lat: float, lon: float, t: datetime) -> str | None:
    """Name of the Sentinel-1 scene that covers this very point at time t. A pass is cut into slices, so the first slice
    over a wider area is often not the one the point is in."""
    d = 0.002
    near = [s for s in find_scenes(token, [lon - d, lat - d, lon + d, lat + d], (t - timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                                   (t + timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%SZ')) if s.get('id')]
    near = [s for s in near if shape(s['geometry']).contains(Point(lon, lat))] or near
    return min(near, key=lambda s: abs((datetime.fromisoformat(s['time'].replace('Z', '+00:00')) - t).total_seconds()))['id'] if near else None


def units(width_px: int, height_px: int, bands: int = 1, float32: bool = False) -> float:
    """Processing units one Process API request costs (quota: 10,000 a month)."""
    return max(width_px * height_px / (512 * 512) * bands / 3 * (2 if float32 else 1), 0.005)


def download_vh16(token: str, bbox: list, time_iso: str, res_m: float = 40) -> np.ndarray:
    """Same as download_vh at half the quota cost: fetched as 16-bit decibels (0.002 dB steps), returned
    as linear power with NaN for no data. For wide-area scans (scripts/scan.py)."""
    w, h = box_size_px(bbox, res_m)
    t0 = datetime.fromisoformat(time_iso.replace('Z', '+00:00'))
    body = {
        'input': {'bounds': {'bbox': bbox, 'properties': {'crs': 'http://www.opengis.net/def/crs/EPSG/0/4326'}},
                  'data': [{'type': 'sentinel-1-grd', 'dataFilter': {
                      'timeRange': {'from': (t0 - timedelta(minutes=1)).isoformat(),
                                    'to': (t0 + timedelta(minutes=2)).isoformat()},
                      'mosaickingOrder': 'mostRecent'}}]},
        'output': {'width': w, 'height': h, 'responses': [{'identifier': 'default', 'format': {'type': 'image/tiff'}}]},
        'evalscript': "//VERSION=3\nfunction setup(){return{input:[{bands:['VH','dataMask'],units:['LINEAR_POWER','DN']}],"
                      "output:{bands:1,sampleType:'UINT16'}}}\n"
                      "function evaluatePixel(s){if(!s.dataMask)return[0];"
                      "var d=10*Math.log10(Math.max(s.VH,1e-6));"
                      "return[Math.min(65535,Math.max(1,Math.round((d+60)*500)+1))]}",
    }
    resp = requests.post(f'{API}/process', json=body, timeout=300, headers={'Authorization': f'Bearer {token}'})
    resp.raise_for_status()
    raw = tifffile.imread(io.BytesIO(resp.content))
    raw = raw[..., 0] if raw.ndim == 3 else raw
    return np.where(raw == 0, np.nan, 10 ** (((raw.astype(np.float32) - 1) / 500 - 60) / 10)).astype(np.float32)
