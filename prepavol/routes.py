"""Destination habituelle d'un indicatif (base communautaire Virtual Radar Server).

Sert uniquement à signaler les vols dont l'arrivée n'a pas été captée. Les
indicatifs changent de ligne au fil des saisons : toute destination incompatible
avec la trajectoire observée est rejetée.
"""
import csv
import io
import urllib.error
import urllib.request
from pathlib import Path

from .airports import dist

URL = "https://raw.githubusercontent.com/vradarserver/standing-data/main/routes/schema-01/{}/{}-{}.csv"


def load(prefixes, ref_dir: Path):
    out = {}
    for px in prefixes:
        for d in "123456789":
            f = ref_dir / f"routes-{px}-{d}.csv"
            if not f.exists():
                try:
                    f.write_bytes(urllib.request.urlopen(URL.format(px[0], px, d), timeout=30).read())
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
                    f.write_text("")
            for r in csv.DictReader(io.StringIO(f.read_text("utf-8-sig"))):
                out[r["Callsign"]] = r["AirportCodes"].split("-")
    return out


def expected(flight, routes, idx):
    cs = flight["cs"]
    stops = routes.get(cs[:3] + cs[3:].lstrip("0")) or []
    if flight["dep"] not in stops[:-1]:
        return None
    dest = stops[stops.index(flight["dep"]) + 1]
    a, b = idx.by_icao.get(flight["dep"]), idx.by_icao.get(dest)
    if not a or not b:
        return None
    lat, lon, _ = flight["last"]
    direct = dist(a.lat, a.lon, b.lat, b.lon)
    flown = dist(a.lat, a.lon, lat, lon)
    if flown + dist(lat, lon, b.lat, b.lon) > 1.12 * direct + 80000 or flown < 0.25 * direct:
        return None
    return dest
