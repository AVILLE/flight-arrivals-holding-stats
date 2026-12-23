"""python -m prepavol [--jours 14] [--compagnie AFR] """
import argparse
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import airports
from .analyze import analyze
from .build import build, tracked
from .ingest import ingest_day
from .weather import Weather


def main():
    ap = argparse.ArgumentParser(prog="prepavol")
    ap.add_argument("--jours", type=int, default=14, help="jours d'historique (défaut : 14)")
    ap.add_argument("--compagnie", default="AFR", help="compagnie dont on signale aussi les vols perdus de vue "
                                                       "(préfixes OACI séparés par des virgules)")
    ap.add_argument("--fin", type=date.fromisoformat, help="dernier jour (défaut : hier, UTC)")
    ap.add_argument("--data", type=Path, default=Path("data"))
    ap.add_argument("--site", type=Path, default=Path("site"))
    ap.add_argument("--sans-telechargement", action="store_true", help="n'utiliser que les jours déjà en cache")
    ap.add_argument("--sans-meteo", action="store_true", help="ne pas interroger le service météo")
    a = ap.parse_args()
    prefixes = [p.strip().upper() for p in a.compagnie.split(",")]
    if not all(len(p) == 3 and p.isalpha() for p in prefixes):
        ap.error("un préfixe de compagnie compte 3 lettres (ex. AFR)")
    raw, wanted = a.data / "raw" / "-".join(prefixes), set(tracked())
    end = a.fin or datetime.now(timezone.utc).date() - timedelta(days=1)
    # Un jour de plus pour retrouver l'origine des vols de nuit.
    span = [end - timedelta(days=i) for i in range(a.jours + 1)]
    airports.fetch(a.data / "ref")
    ok = []
    for d in span:
        if a.sans_telechargement:
            status = "cache" if (raw / d.isoformat()).is_dir() and (a.data / "jours" / f"{d}.json.gz").exists() else "absent"
        else:
            status = ingest_day(d, prefixes, wanted, a.data)
        print(d, status, flush=True)
        if status != "absent":
            ok.append(d)
    days = [d for d in ok if d != span[-1]]
    if not days:
        raise SystemExit("Aucune journée disponible.")
    limit = end - timedelta(days=35)  # le cache est long à refaire : on garde 35 jours
    for old in raw.iterdir():
        if old.is_dir() and not old.suffix and date.fromisoformat(old.name) < limit:
            shutil.rmtree(old)
    for old in (a.data / "jours").glob("*.json.gz"):
        if date.fromisoformat(old.name[:10]) < limit:
            old.unlink()
    flights = analyze(raw, a.data / "ref", prefixes, ok)
    rows = build(a.data, flights, days, prefixes, Weather(a.data / "wx", a.sans_meteo), a.site,
                 a.sans_meteo)
    n = [r for v in rows.values() for r in v]
    print(f"{len(n)} arrivées toutes compagnies sur {len(rows)} terrains, {sum(bool(r[4]) for r in n)} pistes identifiées, "
          f"{sum(bool(r[8]) for r in n)} vols avec attente -> {a.site}/index.html")


if __name__ == "__main__":
    main()
