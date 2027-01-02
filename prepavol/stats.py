"""Statistiques sur un an : par terrain, mois et heure locale.

L'archive d'un jour est lue une fois, réduite à un résumé d'environ 1 Mo (une ligne courte par vol, sans
trajectoire), puis oubliée. Les résumés et les bilans mensuels sont gardés dans la release « stats » du dépôt.

python -m prepavol.stats jours 2026-01-01 2026-01-15 --sortie res   # lit les archives, écrit resume-<jour>.json.gz
python -m prepavol.stats cache --sortie res                         # mêmes résumés, depuis data/jours
python -m prepavol.stats mois res                                   # resume-*.json.gz -> mois-<AAAA-MM>.json
python -m prepavol.stats site res                                   # mois-*.json -> site/st/<OACI>.json
"""
import argparse
import gzip
import json
import shutil
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from . import airports
from .build import cut, dump, timezones, tracked
from .ingest import ingest_day, read_day
from .tracks import decode, direct_time, low, sector

LONG = 5   # minutes au-delà du temps fluide, ou à l'arrêt au roulage : mêmes seuils que la page
MONTHS = 12


def condense(day):
    """{terrain: {"a": arrivées, "d": départs}}.
    Arrivée : [t, compagnie, piste, min depuis 40 NM hors attente ou 0, secteur ou -1, min d'attente, remises de gaz].
    Départ : [t, compagnie, piste, min de roulage ou 0, min à l'arrêt]."""
    out = defaultdict(lambda: {"a": [], "d": []})
    for h, icao, t, r in day["arrivals"]:
        if cut(t) and h in day.get("tails", {}):
            continue
        s = sector(decode(r[10], r[0])) if r[7] else None
        out[icao]["a"].append([t, r[1][:3], r[4], round(direct_time(r), 1) if r[7] else 0, -1 if s is None else s,
                               round(sum(h[1] for h in r[8]) / 60, 1), len(r[9])])
    for _, icao, t, r in day["departures"]:
        out[icao]["d"].append([t, r[1][:3], r[4], r[7], round(sum(x[1] for x in r[8]) / 60, 1)])
    return out


def write(folder: Path, d, summary):
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"resume-{d}.json.gz"
    f.write_bytes(gzip.compress(json.dumps(summary, separators=(",", ":")).encode(), 6))
    return f


def mid(v):
    return round(median(v), 1) if v else 0


def month(days, zones):
    """Bilan d'un mois. days : {date: résumé}. Chaque série compte 25 valeurs : 24 heures locales, puis la journée."""
    out = {}
    for icao in sorted({i for s in days.values() for i in s}):
        tz = ZoneInfo(zones.get(icao, "UTC"))
        arr = [r for s in days.values() for r in s.get(icao, {}).get("a", []) if not cut(r[0])]
        dep = [r for s in days.values() for r in s.get(icao, {}).get("d", [])]
        into, gone = defaultdict(list), defaultdict(list)
        for r in arr:
            if r[2] and r[3] and r[4] >= 0:
                into[r[2], r[4]].append(r[3])
        for r in dep:
            if r[2] and r[3]:
                gone[r[2]].append(r[3])
        into, gone = {k: low(v) for k, v in into.items()}, {k: low(v) for k, v in gone.items()}
        A, D = [[] for _ in range(25)], [[] for _ in range(25)]
        for rows, into_hours in ((arr, A), (dep, D)):
            for r in rows:
                into_hours[datetime.fromtimestamp(r[0], tz).hour].append(r)
                into_hours[24].append(r)
        a = defaultdict(list)
        for rows in A:
            holds = [r[5] for r in rows if r[5]]
            extra = [max(0, r[3] - into[r[2], r[4]]) for r in rows if r[3] and into.get((r[2], r[4]))]
            for k, v in (("n", len(rows)), ("h", len(holds)), ("hm", mid(holds)), ("hx", round(max(holds, default=0))),
                         ("e", len(extra)), ("e5", sum(x >= LONG for x in extra)), ("em", mid(extra)),
                         ("g", sum(bool(r[6]) for r in rows))):
                a[k].append(v)
        d = defaultdict(list)
        for rows in D:
            taxi = sorted(r[3] for r in rows if r[3])
            extra = [max(0, r[3] - gone[r[2]]) for r in rows if r[3] and gone.get(r[2])]
            for k, v in (("n", len(rows)), ("t", len(taxi)), ("tm", mid(taxi)),
                         ("t9", taxi[int(len(taxi) * .9)] if taxi else 0),
                         ("w", sum(r[4] >= LONG for r in rows if r[3])), ("e", len(extra)),
                         ("e5", sum(x >= LONG for x in extra))):
                d[k].append(v)
        for x, hours in ((a, A), (d, D)):
            seen = defaultdict(int)
            for r in hours[24]:
                seen[r[2]] += 1
            # Pistes : la dizaine la plus utilisée suffit, le reste tient du bruit.
            x["r"] = {rw: [sum(r[2] == rw for r in h) for h in hours]
                      for rw, _ in sorted(seen.items(), key=lambda y: -y[1])[:10] if rw}
        out[icao] = {"a": a, "d": d}
    return {"days": sorted(d.isoformat() for d in days), "airports": out}


def months(folder: Path, zones):
    """Bilans des mois dont tous les résumés présents dans `folder` ; les fichiers des autres mois ne bougent pas."""
    by = defaultdict(dict)
    for f in sorted(folder.glob("resume-*.json.gz")):
        by[f.name[7:14]][date.fromisoformat(f.name[7:17])] = f
    for m, files in by.items():
        dump(folder / f"mois-{m}.json", month({d: json.loads(gzip.decompress(f.read_bytes())) for d, f in files.items()}, zones))
        print("bilan", m, len(files), "jours", flush=True)


def publish(folder: Path, site: Path, zones):
    """site/st/<OACI>.json : {"tz", "m": [[mois, jours lus, {"a", "d"}], …]}, les 12 derniers mois."""
    files = sorted(folder.glob("mois-*.json"))[-MONTHS:]
    shutil.rmtree(site / "st", ignore_errors=True)
    if not files:
        return
    out = defaultdict(list)
    for f in files:
        x = json.loads(f.read_text())
        for icao, v in x["airports"].items():
            out[icao].append([f.name[5:12], len(x["days"]), v])
    for icao, m in out.items():
        dump(site / "st" / f"{icao}.json", {"tz": zones.get(icao, "UTC"), "m": m})
    liste = json.loads((site / "liste.json").read_text())
    liste["stats"] = [f.name[5:12] for f in files]
    dump(site / "liste.json", liste)


def main():
    p = argparse.ArgumentParser(prog="prepavol.stats")
    p.add_argument("action", choices=("jours", "cache", "mois", "site"))
    p.add_argument("args", nargs="*")
    p.add_argument("--data", type=Path, default=Path("data"))
    p.add_argument("--site", type=Path, default=Path("site"))
    p.add_argument("--sortie", type=Path, default=Path("res"))
    a = p.parse_args()
    airports.fetch(a.data / "ref")
    zones = timezones(a.data / "ref")
    if a.action == "jours":
        d, end = map(date.fromisoformat, a.args)
        while d <= end:
            status = ingest_day(d, ["AFR"], set(tracked()), a.data)
            print(d, status, flush=True)
            if status != "absent":
                f = a.data / "jours" / f"{d}.json.gz"
                write(a.sortie, d, condense(read_day(f)))
                f.unlink()
                shutil.rmtree(a.data / "raw" / "AFR" / d.isoformat(), ignore_errors=True)
            d += timedelta(days=1)
    elif a.action == "cache":
        for f in sorted((a.data / "jours").glob("*.json.gz")):
            if not (a.sortie / f"resume-{f.name}").exists() and "departures" in (day := read_day(f)):
                write(a.sortie, f.name[:10], condense(day))
    elif a.action == "mois":
        months(Path(a.args[0]), zones)
    else:
        publish(Path(a.args[0]), a.site, zones)


if __name__ == "__main__":
    main()
