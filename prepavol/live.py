"""Atterrissages des dernières heures sur un terrain.

python -m prepavol.live EGLL                    # toutes compagnies
python -m prepavol.live EGLL --compagnie AFR    # une compagnie

1. Avions captés autour du terrain : une requête à l'API adsb.lol.
2. Trajectoire du jour de chacun : une requête par avion, analysée comme l'historique.

Un avion garé transpondeur coupé n'apparaît plus à l'étape 1 : la liste est un
échantillon, suffisant pour connaître la piste en service, pas un décompte.

Quota : 500 requêtes par jour et par adresse IP sans clé, 1 000 avec une clé
gratuite (https://www.adsb.lol/request), lue dans la variable ADSBLOL_KEY.
Ne pas utiliser les fichiers de la carte adsb.lol/globe_history : l'exploitant
les réserve aux visiteurs et demande aux programmes de passer par l'API.
"""
import argparse
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import airports
from .airports import AirportIndex, dist
from .analyze import NM, analyze_docs
from .ingest import compact
from .weather import Unavailable, Weather

API = "https://api.adsb.lol"


class Quota(Exception):
    pass


def get(path):
    headers = {"User-Agent": "prepa-vol/1.0"}
    if os.environ.get("ADSBLOL_KEY"):
        headers["x-api-key"] = os.environ["ADSBLOL_KEY"]
    for n in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(API + path, headers=headers), timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429:
                raise Quota from e
            err = e
        except OSError as e:
            err = e
        time.sleep(1 + n)
    raise err


def candidates(ap, callsign):
    """Avions au sol sur le terrain, du plus proche au plus lointain, puis ceux qui en repartent."""
    ground, climbing = [], []
    for a in json.loads(get(f"/v2/point/{ap.lat:.4f}/{ap.lon:.4f}/60"))["ac"]:
        cs = (a.get("flight") or "").strip()
        if "lat" not in a or not re.match(callsign, cs) or a.get("category") in ("A1", "A7"):
            continue
        d = dist(ap.lat, ap.lon, a["lat"], a["lon"]) / NM
        if a.get("alt_baro") == "ground":
            if d < 5:
                ground.append((d, a["hex"]))
        elif (a.get("baro_rate") or a.get("geom_rate") or 0) > 500:
            climbing.append((d, a["hex"]))
    return [h for _, h in sorted(ground) + sorted(climbing) if not h.startswith("~")]


def analyze_api(ap, idx, callsign, limit):
    """Renvoie (vols, nombre d'avions non vérifiés)."""
    def one(h):
        try:
            raw = get(f"/1/trace/full/{h}")
        except (Quota, OSError):
            return None
        doc = raw and compact(raw, re.compile(b""))
        return analyze_docs([json.loads(doc)], idx, callsign) if doc else []

    hexes = candidates(ap, callsign)
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, hexes[:limit]))
    return [f for r in res if r for f in r], sum(r is None for r in res) + len(hexes[limit:])


def arrivals(flights, ap, since, now):
    # Moins de 3 min : l'avion est peut-être encore en finale.
    return sorted((f for f in flights if f["arr"] == ap.icao and not f.get("inferred")
                   and since <= f["t1"] <= now - 180), key=lambda f: -f["t1"])


def report(ap, company, found, notes, hours, now, wx):
    def hm(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M")

    def fr(x):
        return str(x).replace(".", ",")

    who = f"compagnie {company}" if company else "toutes compagnies"
    o = [f"## {ap.icao} {ap.name}", "",
         f"{len(found)} atterrissages captés de {hm(now - hours * 3600)} à {hm(now)} UTC, {who}.", ""]
    runways = Counter(f["rwy"] for f in found if f["rwy"])
    if runways:
        n = sum(runways.values())
        o.append("**Pistes :** " + ", ".join(f"{r} ({c} sur {n})" for r, c in runways.most_common()))
        last = next(f for f in found if f["rwy"])
        o += ["", f"**Dernier posé :** {last['cs']}, piste {last['rwy']} à {hm(last['t1'])}"]
    if not found:
        o.append("Rien de capté : couverture insuffisante ou aucun trafic. Cela ne dit rien des pistes en service.")
    held = [f for f in found if f["holds"]]
    if found:
        o += ["", f"**Attentes :** {len(held)} sur {len(found)} vols captés" if held else
              "**Attentes :** aucune détectée sur ces vols"]
    ga = [(f, g) for f in found for g in f["ga"]]
    if ga:
        o += ["", "**Remises de gaz :** " + ", ".join(f"{f['cs']} piste {g['rwy']} à {hm(g['t'])}" for f, g in ga)]
    for n in notes:
        o += ["", f"⚠ {n}"]
    for title, key in (("METAR", "metar"), ("TAF en vigueur", "taf")):
        o += ["", f"**{title}**", "", "```", *(wx[key] or ["Non disponible"]), "```"]
    if found:
        o += ["", "| Posé UTC | Vol | Type | De | Piste | 40 NM | Attente |", "|---|---|---|---|---|---|---|"]
        for f in found:
            h = f"{fr(round(sum(x['min'] for x in f['holds']), 1))} min" if f["holds"] else ""
            tma = f"{fr(f['tma'])} min" if f.get("tma") else ""
            o.append(f"| {hm(f['t1'])} | {f['cs']} | {f['type'] or ''} | {f['dep'] or '?'} | {f['rwy'] or '?'} | {tma} | {h} |")
    o += ["", "Échantillon : les avions garés transpondeur coupé manquent. Ne remplace pas l'ATIS. Données adsb.lol (ODbL), NOAA."]
    return "\n".join(o)


def current_weather(icao, hours):
    with tempfile.TemporaryDirectory() as d:
        w, out = Weather(Path(d)), {}
        for key, params, field in (("metar", {"hours": hours + 1}, "rawOb"), ("taf", {}, "rawTAF")):
            try:
                rows = w._get(key, ids=icao, **params)
            except Unavailable:
                rows = []
            out[key] = [r[field] for r in rows]
        return out


def main():
    p = argparse.ArgumentParser(prog="prepavol.live")
    p.add_argument("terrain", help="code OACI ou IATA")
    p.add_argument("--compagnie", default="", help="préfixe OACI, ex. AFR (défaut : toutes)")
    p.add_argument("--heures", type=int, default=3, choices=range(1, 13), metavar="1-12")
    p.add_argument("--max", type=int, default=50, help="nombre maximal d'avions vérifiés, une requête chacun")
    p.add_argument("--data", type=Path, default=Path("data"))
    a = p.parse_args()
    code, company = a.terrain.strip().upper(), a.compagnie.strip().upper()
    if company and not re.fullmatch("[A-Z]{3}", company):
        p.error("un préfixe de compagnie compte 3 lettres (ex. AFR)")
    airports.fetch(a.data / "ref")
    idx = AirportIndex(a.data / "ref")
    ap = idx.by_icao.get(code) or next((x for x in idx.by_icao.values() if code and x.iata == code), None)
    if not ap:
        p.error(f"terrain inconnu : {code}")
    now = time.time()
    try:
        flights, missed = analyze_api(ap, idx, f"^{company or '[A-Z]{3}'}[0-9]", a.max)
    except Quota:
        raise SystemExit("Quota adsb.lol atteint pour cette adresse. Réessayez plus tard ou fournissez "
                         "une clé gratuite dans ADSBLOL_KEY (https://www.adsb.lol/request).")
    notes = [f"{missed} avions proches non vérifiés (limite de {a.max}, quota ou panne)."] if missed else []
    found = arrivals(flights, ap, now - a.heures * 3600, now)
    print(report(ap, company, found, notes, a.heures, now, current_weather(ap.icao, a.heures)))


if __name__ == "__main__":
    main()
