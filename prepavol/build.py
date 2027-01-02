"""Assemble arrivées, météo et fonds de carte.

site/index.html        la page (historique et direct)
site/liste.json        terrains (avec leur lot), compagnies, jours couverts
site/p/<lot>.json      {terrain: fiche, météo, déroutements} sur toute la période ; terrains groupés en lots
site/a/<semaine>/<lot>.json  {terrain: {f: arrivées, rain, bolt}} de la semaine (lundi 00 h UTC, en jours depuis 1970)
site/q/<semaine>/<lot>.json  {terrain: départs}
site/g/plan-<OACI>.json  plan OpenStreetMap (voir plans.py)
site/refs.json         temps d'approche et de roulage « fluides » par terrain et piste
site/m/<OACI>.json     fond de carte
site/terrains.json     aéroports du monde et pistes, pour le direct
site/d/<OACI>.json     dernier relevé direct, fond compris (écrit par live.py)
"""
import base64
import csv
import gzip
import io
import json
import shutil
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from . import diversions, lightning, rain, routes
from .airports import AirportIndex
from .basemap import basemap
from .ingest import read_day
from .tracks import Extractor, references, stitch

HERE = Path(__file__).parent
ZONES = "https://raw.githubusercontent.com/jpatokal/openflights/master/data/airports.dat"
LOT = 2_500_000  # taille visée d'un fichier de la semaine la plus chargée, en octets
AIRLINES = "https://raw.githubusercontent.com/vradarserver/standing-data/main/airlines/schema-01/airlines.csv"


def zipped(x):
    """Images radar et éclairs compressés : la moitié du poids du site, sinon."""
    return {"z": base64.b64encode(gzip.compress(json.dumps(x, separators=(",", ":")).encode(), 9)).decode()}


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


def world(idx, wanted):
    """Terrains du monde pour le direct dans la page ; pistes des terrains suivis et de leurs voisins."""
    keep = {a.icao for i in wanted for _, a in idx.near(idx.by_icao[i].lat, idx.by_icao[i].lon, 60000)}
    return {"all": [[a.icao, round(a.lat, 4), round(a.lon, 4), a.elev] for a in idx.by_icao.values()],
            "rw": {i: [[r.ident, round(r.lat, 6), round(r.lon, 6), round(r.hdg, 2), round(r.length)]
                       for r in idx.by_icao[i].runways] for i in sorted(keep)}}


def thin_days(rows, days):
    """Journées où un terrain compte moins de 60 % de ses arrivées habituelles : [[début du jour, captées, habituelles]]."""
    count = Counter(r[0] // 86400 for r in rows)
    out = []
    for d in sorted(days):
        k = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()) // 86400
        others = [count[int(datetime(x.year, x.month, x.day, tzinfo=timezone.utc).timestamp()) // 86400] for x in days if x != d]
        usual = median(others) if len(others) >= 3 else 0
        if usual >= 20 and count[k] < 0.6 * usual:
            out.append([k * 86400, count[k], round(usual)])
    return out


def timezones(ref: Path):
    """Fuseau IANA par terrain (OpenFlights, ODbL)."""
    f = ref / "openflights.dat"
    if not f.exists():
        f.write_bytes(urllib.request.urlopen(ZONES, timeout=30).read())
    return {r[5]: r[11] for r in csv.reader(io.StringIO(f.read_text("utf-8"))) if len(r) > 11 and "/" in r[11]}


def plans(site: Path):
    """Terrains dont le plan OpenStreetMap a été déposé dans site/g."""
    return sorted(f.stem[5:] for f in (site / "g").glob("plan-*.json"))


def static(site: Path, data: Path, idx, icaos=None):
    """Page, analyse du direct, terrains du monde et fonds de carte."""
    site.mkdir(parents=True, exist_ok=True)
    shutil.copy(HERE / "page.html", site / "index.html")
    shutil.copy(HERE / "direct.js", site / "direct.js")
    zones, wanted = timezones(data / "ref"), tracked()
    dump(site / "terrains.json", {**world(idx, wanted), "tz": {i: zones[i] for i in wanted if i in zones}})
    for i in icaos or wanted:
        if not (site / "m" / f"{i}.json").exists():
            dump(site / "m" / f"{i}.json", background(idx.by_icao[i], data))


def background(ap, data: Path):
    f = data / "fonds-300" / f"{ap.icao}.json"
    if not f.exists():
        dump(f, basemap(ap, data / "ref"))
    return json.loads(f.read_text())


def airline_names(ref: Path):
    f = ref / "airlines.csv"
    if not f.exists():
        f.write_bytes(urllib.request.urlopen(AIRLINES, timeout=30).read())
    return {r["ICAO"]: r["Name"] for r in csv.DictReader(io.StringIO(f.read_text("utf-8-sig"))) if r["ICAO"]}


def cut(t):
    """Vrai dans les 15 dernières secondes de la journée UTC, où les traces sont coupées."""
    return t % 86400 >= 86385


def all_arrivals(data: Path, idx, days):
    """({terrain: arrivées triées}, {terrain: départs triés}, tous les vols), vols à cheval sur minuit recollés."""
    ex, out, gone, trips, open_ = Extractor(idx, tracked()), defaultdict(list), defaultdict(list), [], {}
    for d in sorted(days):
        day = read_day(data / "jours" / f"{d}.json.gz")
        prev = data / "jours" / f"{d - timedelta(days=1)}.json.gz"
        tails = read_day(prev)["tails"] if prev.exists() else {}
        heads = day["heads"]
        for f in day["flights"]:  # origine des vols déjà en l'air à minuit
            head, tail = heads.get(f[0]), tails.get(f[0])
            if head and tail and head[0] == f[5]:
                f[2], f[4] = f[2] or tail[0], tail[1]
            trips.append(f)
        for f in day["flights"]:  # destination des départs de la veille encore en l'air à minuit
            head, row = heads.get(f[0]), open_.get(f[0])
            if head and row and head[0] == f[5]:
                row[3], row[6] = f[3], round((f[5] - row[0]) / 60)
        open_ = {}
        for h, icao, t, row in day.get("departures", []):
            gone[icao].append(row)
            if h in day["tails"] and day["tails"][h][1] == t:
                open_[h] = row
        for h, icao, t1, row in day["arrivals"]:
            if cut(t1) and h in day["tails"]:
                continue  # encore en vol quand le fichier du jour s'arrête : départ ou approche, pas un atterrissage
            head, tail = heads.get(h), tails.get(h)
            if head and tail and head[0] == t1:  # déjà en vol à minuit
                new = stitch(ex, h, tail, head) if head[1] else []
                row = new[0][2] if new else row
                row[3], row[6] = row[3] or tail[0] or "", round((t1 - tail[1]) / 60)
            out[icao].append(row)
    for rows in [*out.values(), *gone.values()]:
        rows.sort(key=lambda r: r[0])
    return out, gone, trips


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


def week(t):
    """Début (lundi 00 h UTC) de la semaine de l'instant t : clé stable des fichiers de vols."""
    return t - (t - 345600) % 604800


def in_lots(size, limit=LOT):
    """{terrain: numéro de lot}, chaque lot pesant environ `limit` octets."""
    lots = []
    for icao in sorted(size, key=lambda i: -size[i]):
        lot = next((x for x in lots if x[0] + size[icao] <= limit), None)
        if not lot:
            lots.append(lot := [0, []])
        lot[0] += size[icao]
        lot[1].append(icao)
    return {i: f"{n:02d}" for n, (_, members) in enumerate(lots, 1) for i in members}


def build(data: Path, flights, days, prefixes, wx, site: Path, offline=False):
    ref = data / "ref"
    idx = AirportIndex(ref)
    rows, gone, trips = all_arrivals(data, idx, days)
    diverted = diversions.find(trips, {i: (a.lat, a.lon) for i, a in idx.by_icao.items()}, set(tracked()))
    zones = timezones(ref)
    lost = lost_flights(flights, prefixes, idx, ref, days)
    wanted = [i for i in tracked() if rows.get(i) or lost.get(i) or gone.get(i)]
    wx.prepare(wanted, days)
    wx.prepare_series(wanted, days)
    sky = rain.History(data / "pluie-4", offline)
    falls = [sky.day(d, [idx.by_icao[i] for i in wanted]) for d in sorted(days)]
    bolts = {d: lightning.day(data / "eclairs", d, [idx.by_icao[i] for i in wanted], offline) for d in sorted(days)}
    names, seen, cards = airline_names(ref), Counter(), {}
    text = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    base, refs, parts, size = {}, {}, defaultdict(dict), {}
    at = {d: int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()) for d in days}
    weeks = sorted({week(t) for t in at.values()})
    for icao in wanted:
        ap = idx.by_icao[icao]
        cards[icao] = [ap.iata, ap.name, ap.city.split(" (")[0], len(rows[icao])]
        seen.update(r[1][:3] for r in rows[icao])
        one = {"ap": airport_card(ap), "lost": lost.get(icao, []),
               "div": sorted(diversions.row(f, ap) for f in diverted.get(icao, [])), "tz": zones.get(icao, ""), "low": thin_days(rows[icao], days),
               "metar": wx.metars.get(icao, []), "taf": wx.series.get(icao, [])}
        base[icao], refs[icao] = text(one), references(rows[icao], gone[icao])
        for w in weeks:
            part = {"f": [r for r in rows[icao] if week(r[0]) == w]}
            if wet := rain.merge([f.get(icao) for d, f in zip(sorted(days), falls) if week(at[d]) == w]):
                part["rain"] = zipped(wet)
            if flashes := [[at[d], b[icao]] for d, b in bolts.items() if icao in b and week(at[d]) == w]:
                part["bolt"] = zipped(flashes)
            parts[w][icao] = text(part), text([r for r in gone[icao] if week(r[0]) == w])
            size[icao] = max(size.get(icao, 0), *map(len, parts[w][icao]))
    lots = in_lots(size)
    for folder in "paq":
        shutil.rmtree(site / folder, ignore_errors=True)
    for lot in sorted(set(lots.values())):
        mine = [i for i in lots if lots[i] == lot]
        bundle = lambda path, get: (path.parent.mkdir(parents=True, exist_ok=True),
                                    path.write_text("{" + ",".join(f'"{i}":{get(i)}' for i in mine) + "}"))
        bundle(site / "p" / f"{lot}.json", base.get)
        for w in weeks:
            bundle(site / "a" / str(w // 86400) / f"{lot}.json", lambda i: parts[w][i][0])
            bundle(site / "q" / str(w // 86400) / f"{lot}.json", lambda i: parts[w][i][1])
    for i, lot in lots.items():
        cards[i] += [lot, len(gone[i])]
    dump(site / "refs.json", refs)
    dump(site / "liste.json", {"built": datetime.now(timezone.utc).isoformat(timespec="minutes"),
                               "days": [d.isoformat() for d in sorted(days)], "weeks": [w // 86400 for w in weeks], "plans": plans(site), "company": prefixes[0],
                               "airlines": {c: names.get(c, "") for c, _ in seen.most_common()}, "airports": cards,
                               "direct": sorted(f.stem for f in (site / "d").glob("*.json"))})
    static(site, data, idx)
    return rows
