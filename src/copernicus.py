"""Copernicus Data Space: login, Sentinel-1 pass search, radar image download."""

import io
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import requests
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
    """Sentinel-1 images intersecting bbox in a time window: [{'time', 'bbox'}], oldest first."""
    resp = requests.post(f'{API}/catalog/1.0.0/search', timeout=60,
                         headers={'Authorization': f'Bearer {token}'},
                         json={'bbox': bbox, 'limit': 100, 'datetime': f'{start_iso}/{end_iso}',
                               'collections': ['sentinel-1-grd']})
    resp.raise_for_status()
    found = {f['properties']['datetime']: f['bbox'] for f in resp.json().get('features', [])}
    return [{'time': t, 'bbox': b} for t, b in sorted(found.items())]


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
