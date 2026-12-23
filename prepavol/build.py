"""Assemble arrivées, météo et fonds de carte : une page et un jeu de fichiers par terrain.

site/index.html        la page (historique et direct)
site/liste.json        terrains, compagnies, jours couverts
site/h/<OACI>.json     historique d'un terrain
site/m/<OACI>.json     fond de carte
site/d/<OACI>.json     dernier relevé direct (écrit par live.py)
"""
import csv
import io
import json
import shutil
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import routes
from .airports import AirportIndex
from .basemap import basemap
from .ingest import read_day
from .tracks import Extractor, stitch

HERE = Path(__file__).parent
AIRLINES = "https://raw.githubusercontent.com/vradarserver/standing-data/main/airlines/schema-01/airlines.csv"


def dump(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def tracked():
    return sorted({w for line in (HERE / "terrains.txt").read_text().splitlines()
                   if not line.startswith("#") for w in line.split()})


def airport_card(ap):
    return {"icao": ap.icao, "iata": ap.iata, "name": ap.name, "city": ap.city.split(" (")[0], "lat": ap.lat, "lon": ap.lon,
            "rw": [[a.ident, round(a.lat, 5), round(a.lon, 5), b.ident, round(b.lat, 5), round(b.lon, 5)]
                   for a, b in zip(ap.runways[::2], ap.runways[1::2])]}


def airline_names(ref: Path):
    f = ref / "airlines.csv"
    if not f.exists():
        f.write_bytes(urllib.request.urlopen(AIRLINES, timeout=30).read())
    return {r["ICAO"]: r["Name"] for r in csv.DictReader(io.StringIO(f.read_text("utf-8-sig"))) if r["ICAO"]}


def all_arrivals(data: Path, idx, days):
    """{terrain: lignes triées}, vols à cheval sur minuit recollés."""
    ex, out = Extractor(idx, tracked()), defaultdict(list)
    for d in sorted(days):
        day = read_day(data / "jours" / f"{d}.json.gz")
        prev = data / "jours" / f"{d - timedelta(days=1)}.json.gz"
        tails = read_day(prev)["tails"] if prev.exists() else {}
        for h, icao, t1, row in day["arrivals"]:
            head, tail = day["heads"].get(h), tails.get(h)
            if head and tail and head[0] == t1:  # déjà en vol à minuit
                new = stitch(ex, h, tail, head) if head[1] else []
                row = new[0][2] if new else row
                row[3], row[6] = row[3] or tail[0] or "", round((t1 - tail[1]) / 60)
            out[icao].append(row)
    for rows in out.values():
        rows.sort(key=lambda r: r[0])
    return out


def lost_flights(flights, prefixes, idx, ref, days):
    """Vols de la compagnie disparus des récepteurs avant l'arrivée : {terrain: [[indicatif, t]]}."""
    known, out = routes.load(prefixes, ref), defaultdict(list)
    first = datetime(*min(days).timetuple()[:3], tzinfo=timezone.utc).timestamp()
    end = datetime(*max(days).timetuple()[:3], tzinfo=timezone.utc).timestamp() + 86400
    for f in flights:
        if first <= f["t1"] <= end - 1800 and (not f["arr"] or f.get("inferred")):
            dest = f["arr"] or routes.expected(f, known, idx)
            if dest:
                out[dest].append([f["cs"], f["t1"]])
    return out


def build(data: Path, flights, days, prefixes, wx, site: Path):
    ref = data / "ref"
    idx = AirportIndex(ref)
    rows = all_arrivals(data, idx, days)
    lost = lost_flights(flights, prefixes, idx, ref, days)
    wanted = [i for i in tracked() if rows.get(i) or lost.get(i)]
    wx.prepare(wanted, days)
    wx.prepare_series(wanted, days)
    names, seen, cards = airline_names(ref), Counter(), {}
    for old in ("h", "m"):
        shutil.rmtree(site / old, ignore_errors=True)
    for icao in wanted:
        ap = idx.by_icao[icao]
        cards[icao] = [ap.iata, ap.name, ap.city.split(" (")[0], len(rows[icao])]
        seen.update(r[1][:3] for r in rows[icao])
        dump(site / "h" / f"{icao}.json", {"ap": airport_card(ap), "f": rows[icao], "lost": lost.get(icao, []),
                                           "metar": wx.metars.get(icao, []), "taf": wx.series.get(icao, [])})
        fond = data / "fonds" / f"{icao}.json"
        if not fond.exists():
            dump(fond, basemap(ap, ref))
        (site / "m").mkdir(parents=True, exist_ok=True)
        shutil.copy(fond, site / "m" / fond.name)
    dump(site / "liste.json", {"built": datetime.now(timezone.utc).isoformat(timespec="minutes"),
                               "days": [d.isoformat() for d in sorted(days)], "company": prefixes[0],
                               "airlines": {c: names.get(c, "") for c, _ in seen.most_common()}, "airports": cards,
                               "direct": sorted(f.stem for f in (site / "d").glob("*.json"))})
    shutil.copy(HERE / "page.html", site / "index.html")
    return rows
