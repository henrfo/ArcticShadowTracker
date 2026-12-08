"""BarentsWatch AIS API: login, latest positions, and historic tracks."""

import os
from pathlib import Path

import requests
import yaml

BASE_DIR = Path(__file__).parent.parent


def load_credentials() -> dict:
    """GitHub Actions: BARENTSWATCH_CLIENT_ID and BARENTSWATCH_CLIENT_SECRET (repository secrets). Locally: config.yaml."""
    secret = os.getenv('BARENTSWATCH_CLIENT_SECRET')
    if secret:
        client_id = os.getenv('BARENTSWATCH_CLIENT_ID')
        if not client_id:
            raise RuntimeError("BARENTSWATCH_CLIENT_ID not set")
        return {'client_id': client_id, 'client_secret': secret}
    config_path = BASE_DIR / 'config.yaml'
    if not config_path.exists():
        raise RuntimeError("No config.yaml found and BARENTSWATCH_CLIENT_SECRET not set")
    bw = yaml.safe_load(config_path.read_text())['barentswatch']
    return {'client_id': bw['client_id'], 'client_secret': bw['client_secret']}


def get_token() -> str:
    creds = load_credentials()
    resp = requests.post(
        'https://id.barentswatch.no/connect/token',
        data={**creds, 'scope': 'ais', 'grant_type': 'client_credentials'},
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"BarentsWatch login failed: {resp.text}")
    return resp.json()['access_token']


def fetch_latest(token: str) -> list:
    """Latest position + static data (IMO, destination) for every ship in coverage."""
    resp = requests.get(
        'https://live.ais.barentswatch.no/v1/latest/combined?modelType=Full&modelFormat=Json',
        headers={'Authorization': f'Bearer {token}'}, timeout=120)
    resp.raise_for_status()
    return resp.json()


def fetch_mmsi_in_area(token: str, ring: list, start_iso: str, end_iso: str) -> list:
    """MMSIs of ships heard inside a polygon ([[lon, lat], ...], closed) in a time window."""
    resp = requests.post(
        'https://historic.ais.barentswatch.no/v1/historic/mmsiinarea',
        headers={'Authorization': f'Bearer {token}'},
        json={'msgtimefrom': start_iso, 'msgtimeto': end_iso,
              'polygon': {'type': 'Polygon', 'coordinates': [ring]}},
        timeout=120)
    resp.raise_for_status()
    return resp.json()


def fetch_track(token: str, mmsi, start_iso: str, end_iso: str) -> list:
    """All positions for one ship between two UTC times ('YYYY-MM-DDTHH:MM:SSZ')."""
    resp = requests.get(
        f'https://historic.ais.barentswatch.no/v1/historic/tracks/{mmsi}/{start_iso}/{end_iso}',
        headers={'Authorization': f'Bearer {token}'}, timeout=60)
    resp.raise_for_status()
    return resp.json()
