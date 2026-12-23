"""Fond de carte vectoriel autour d'un terrain (Natural Earth 1:10M, domaine public).

Les tracés sont découpés et intégrés à la page : ni tuiles, ni clé, ni quota.
"""
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from math import cos, radians
from pathlib import Path

URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_{}.geojson"
POLYGONS = {"land": ("land", "minor_islands"), "lake": ("lakes",), "town": ("urban_areas",)}
LINES = {"river": ("rivers_lake_centerlines", "rivers_europe"), "border": ("admin_0_boundary_lines_land",)}
PLACES = "populated_places_simple"


@lru_cache(maxsize=None)
def _load(ref, name):
    f = ref / f"ne-{name}.json"
    if not f.exists():
        body = urllib.request.urlopen(URL.format(name), timeout=120).read()
        json.loads(body)
        f.write_bytes(body)
    return json.loads(f.read_bytes())["features"]


def _clip_ring(ring, box):
    """Sutherland-Hodgman : découpe un polygone par un rectangle."""
    for axis, limit, sign in ((0, box[0], 1), (0, box[2], -1), (1, box[1], 1), (1, box[3], -1)):
        out = []
        for i, b in enumerate(ring):
            a = ring[i - 1]
            ina, inb = (a[axis] - limit) * sign >= 0, (b[axis] - limit) * sign >= 0
            if ina != inb:
                k = (limit - a[axis]) / (b[axis] - a[axis])
                out.append((a[0] + k * (b[0] - a[0]), a[1] + k * (b[1] - a[1])))
            if inb:
                out.append(b)
        ring = out
        if not ring:
            return []
    return ring


def _shifts(pts, box):
    """Décalages de longitude pour lesquels le tracé touche la zone (antiméridien)."""
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    if y1 < box[1] or y0 > box[3]:
        return []
    return [k for k in (-360, 0, 360) if x1 + k >= box[0] and x0 + k <= box[2]]


def _round(pts):
    out = []
    for p in pts:
        q = [round(p[0], 3), round(p[1], 3)]
        if not out or out[-1] != q:
            out.append(q)
    return out


def basemap(ap, ref: Path, nm=100):
    dy = nm / 60
    dx = dy / max(0.15, cos(radians(ap.lat)))
    box = (ap.lon - dx, ap.lat - dy, ap.lon + dx, ap.lat + dy)
    names = [n for v in (*POLYGONS.values(), *LINES.values()) for n in v] + [PLACES]
    with ThreadPoolExecutor(5) as ex:
        data = dict(zip(names, ex.map(lambda n: _load(ref, n), names)))
    out = {}
    for key, files in POLYGONS.items():
        polys = []
        for f in (x for n in files for x in data[n]):
            g = f["geometry"]
            if not g:
                continue
            for poly in [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]:
                if not poly or not poly[0]:
                    continue
                for k in _shifts(poly[0], box):
                    rings = [_round(_clip_ring([(p[0] + k, p[1]) for p in r], box)) for r in poly if r]
                    if len(rings[0]) > 2:
                        polys.append([r for r in rings if len(r) > 2])
        out[key] = polys
    for key, files in LINES.items():
        lines = []
        for f in (x for n in files for x in data[n]):
            g = f["geometry"]
            if not g:
                continue
            for line in [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]:
                for k in _shifts(line, box) if line else []:
                    cur = []
                    for x, y in ((p[0] + k, p[1]) for p in line):
                        if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                            cur.append((x, y))
                        elif cur:
                            lines.append(_round(cur))
                            cur = []
                    if cur:
                        lines.append(_round(cur))
        out[key] = [x for x in lines if len(x) > 1]
    places = []
    for f in data[PLACES]:
        p, (x, y) = f["properties"], f["geometry"]["coordinates"][:2]
        for k in (-360, 0, 360):
            if box[0] <= x + k <= box[2] and box[1] <= y <= box[3]:
                places.append([p["name"], round(x + k, 3), round(y, 3), p.get("pop_max") or 0])
    out["place"] = sorted(places, key=lambda p: -p[3])[:40]
    return out
