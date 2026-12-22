"""Aéroports et pistes (OurAirports, domaine public)."""
import csv
import math
import urllib.request
from collections import defaultdict
from pathlib import Path

SOURCES = (
    "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/{}.csv",
    "https://davidmegginson.github.io/ourairports-data/{}.csv",
)
R = 6371000.0


def dist(a, b, c, d):
    """Distance orthodromique en mètres."""
    p, q = math.radians(a), math.radians(c)
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


def bearing(a, b, c, d):
    p, q, dl = math.radians(a), math.radians(c), math.radians(d - b)
    return math.degrees(math.atan2(math.sin(dl) * math.cos(q),
                                   math.cos(p) * math.sin(q) - math.sin(p) * math.cos(q) * math.cos(dl))) % 360


def angle(a, b):
    """Écart signé a-b dans [-180, 180[."""
    return (a - b + 180) % 360 - 180


class Runway:
    def __init__(self, ident, lat, lon, hdg, length):
        self.ident, self.lat, self.lon, self.hdg, self.length = ident, lat, lon, hdg, length
        self.k = math.cos(math.radians(lat))
        self.s, self.c = math.sin(math.radians(hdg)), math.cos(math.radians(hdg))

    def project(self, lat, lon):
        """(distance depuis le seuil le long de l'axe, écart latéral), en mètres."""
        y = math.radians(lat - self.lat) * R
        x = math.radians(angle(lon, self.lon)) * R * self.k
        return x * self.s + y * self.c, x * self.c - y * self.s


class Airport:
    def __init__(self, row):
        self.icao = row["icao_code"] or row["gps_code"] or row["ident"]
        self.iata, self.name, self.city = row["iata_code"], row["name"], row["municipality"]
        self.lat, self.lon = float(row["latitude_deg"]), float(row["longitude_deg"])
        self.elev = float(row["elevation_ft"] or 0)
        self.runways = []


def fetch(ref_dir: Path):
    ref_dir.mkdir(parents=True, exist_ok=True)
    for name in ("airports", "runways"):
        f = ref_dir / f"{name}.csv"
        if f.exists():
            continue
        for i, src in enumerate(SOURCES):
            try:
                body = urllib.request.urlopen(src.format(name), timeout=60).read()
                break
            except OSError:
                if i == len(SOURCES) - 1:
                    raise
        f.write_bytes(body)


class AirportIndex:
    def __init__(self, ref_dir: Path):
        by_ident = {}
        with open(ref_dir / "airports.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["type"] in ("large_airport", "medium_airport") and (r["iata_code"] or r["scheduled_service"] == "yes"):
                    by_ident[r["ident"]] = Airport(r)
        with open(ref_dir / "runways.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                ap = by_ident.get(r["airport_ident"])
                if not ap or r["closed"] == "1" or float(r["length_ft"] or 0) < 4000:
                    continue
                try:
                    le = float(r["le_latitude_deg"]), float(r["le_longitude_deg"])
                    he = float(r["he_latitude_deg"]), float(r["he_longitude_deg"])
                except ValueError:
                    continue
                length = dist(*le, *he)
                if length < 1000:
                    continue
                ap.runways += [Runway(r["le_ident"], *le, bearing(*le, *he), length),
                               Runway(r["he_ident"], *he, bearing(*he, *le), length)]
        self.by_icao = {a.icao: a for a in by_ident.values()}
        self.grid = defaultdict(list)
        for a in self.by_icao.values():
            self.grid[math.floor(a.lat), math.floor(a.lon)].append(a)

    def near(self, lat, lon, radius):
        """Aéroports à moins de `radius` mètres, du plus proche au plus lointain."""
        span = min(180, math.ceil(radius / (111000 * max(0.05, math.cos(math.radians(lat))))))
        out = []
        for i in range(math.floor(lat) - 1, math.floor(lat) + 2):
            for j in range(math.floor(lon) - span, math.floor(lon) + span + 1):
                for a in self.grid.get((i, (j + 180) % 360 - 180), ()):
                    d = dist(lat, lon, a.lat, a.lon)
                    if d <= radius:
                        out.append((d, a))
        return sorted(out, key=lambda x: x[0])
