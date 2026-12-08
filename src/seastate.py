"""Sea state at a place and hour: wave height and wind, from Open-Meteo (free, no key; CC BY 4.0).

Radar sees ships less well in rough sea, so every 'no ship' image carries the sea state it was taken in.
Model values for the nearest grid cell, about 5 to 10 km.
"""

from datetime import datetime, timedelta
from functools import lru_cache

import requests

MARINE = 'https://marine-api.open-meteo.com/v1/marine'
WEATHER = 'https://api.open-meteo.com/v1/forecast'


@lru_cache(maxsize=256)
def _day(url: str, var: str, lat: float, lon: float, day: str) -> dict:
    params = {'latitude': lat, 'longitude': lon, 'hourly': var, 'start_date': day, 'end_date': day, 'timezone': 'UTC'}
    if var.startswith('wind'):
        params['wind_speed_unit'] = 'ms'
    resp = requests.get(url, params=params, timeout=20)
    resp.raise_for_status()
    h = resp.json().get('hourly', {})
    return dict(zip(h.get('time', []), h.get(var, [])))


def at(lat: float, lon: float, t: datetime) -> dict | None:
    """{'wave_m', 'wind_ms'} for the hour nearest t, or None if the service has nothing."""
    hour = (t + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
    key, day, la, lo = hour.strftime('%Y-%m-%dT%H:00'), hour.strftime('%Y-%m-%d'), round(lat, 2), round(lon, 2)
    try:
        wave = _day(MARINE, 'wave_height', la, lo, day).get(key)
        wind = _day(WEATHER, 'wind_speed_10m', la, lo, day).get(key)
    except Exception:
        return None
    if wave is None and wind is None:
        return None
    return {'wave_m': None if wave is None else round(wave, 1), 'wind_ms': None if wind is None else round(wind)}
