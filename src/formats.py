"""How the page, the GitHub issues and the weekly report write distances, positions and times:
nautical miles, degrees and decimal minutes, full UTC."""

from datetime import datetime


def nm(km: float) -> str:
    """'0.8 nm', '12 nm'."""
    v = km / 1.852
    return f"{v:.1f} nm" if v < 10 else f"{v:.0f} nm"


def pos(lat: float, lon: float) -> str:
    """'70°27.6′N 016°44.4′E'."""
    def part(v, width, hemi):
        a = abs(v)
        d, m = int(a), round((abs(a) - int(a)) * 60, 1)
        if m >= 60:
            d, m = d + 1, 0.0
        return f"{d:0{width}d}°{m:04.1f}′{hemi[v < 0]}"
    return f"{part(lat, 2, 'NS')} {part(lon, 3, 'EW')}"


def utc(iso) -> str:
    """'2026-12-06 18:04 UTC'."""
    t = iso if isinstance(iso, datetime) else datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
    return t.strftime('%Y-%m-%d %H:%M UTC')
