"""Ce qui se passe maintenant sur un terrain, toutes compagnies.

python -m prepavol.live EGLL [--heures 3]

1. Une requête à l'API adsb.lol : tous les avions à moins de 60 NM. Donne les
   avions en finale à l'instant.
2. Une requête par avion, dans la limite de --max : trajectoire du jour des avions
   en approche (attentes en cours), puis de ceux au sol ou qui repartent
   (atterrissages des dernières heures).

Un avion garé transpondeur coupé n'apparaît plus à l'étape 1 : la liste des
atterrissages est un échantillon, pas un décompte.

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
from .airports import AirportIndex, angle, dist
from .analyze import NM, analyze_docs, find_holds, ground, height
from .basemap import basemap
from .ingest import compact
from .weather import Unavailable, Weather

API = "https://api.adsb.lol"
AIRLINE = "^[A-Z]{3}[0-9]"
INBOUND = 15  # avions en approche vérifiés, au plus
RADIUS = 60   # NM autour du terrain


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


def around(ap):
    """Avions de ligne à moins de 60 NM, avec leur distance `d` en NM."""
    out = []
    for a in json.loads(get(f"/v2/point/{ap.lat:.4f}/{ap.lon:.4f}/60"))["ac"]:
        a["cs"] = (a.get("flight") or "").strip()
        if "lat" not in a or not re.match(AIRLINE, a["cs"]) or a["hex"].startswith("~") \
                or a.get("category") in ("A1", "A7") or a.get("seen_pos", 0) > 60:
            continue
        a["d"] = dist(ap.lat, ap.lon, a["lat"], a["lon"]) / NM
        a["rate"] = a.get("baro_rate") or a.get("geom_rate") or 0
        out.append(a)
    return out


def on_final(ac, ap):
    """Piste vers laquelle l'avion est aligné en descente à moins de 12 NM, sinon None."""
    alt = ac.get("alt_geom", ac.get("alt_baro"))
    if ac.get("alt_baro") == "ground" or alt is None or ac.get("track") is None or ac["rate"] > 200:
        return None
    best = None
    for rw in ap.runways:
        along, cross = rw.project(ac["lat"], ac["lon"])
        nm = -along / NM
        # Plan de 3 degrés : environ 320 ft par NM, avec de la marge.
        if 0 < nm < 12 and abs(angle(ac["track"], rw.hdg)) < 8 and abs(cross) < 80 + nm * 40 \
                and alt - ap.elev < 900 + nm * 420 and (best is None or abs(cross) < best[0]):
            best = (abs(cross), rw.ident, round(nm, 1))
    return best and best[1:]


def current_holds(doc, ap, now):
    """Attente non terminée dans la trajectoire d'un avion en vol."""
    pts = [p for p in doc["trace"] if now - p[0] < 5400]
    holds = find_holds(pts, 0, len(pts) - 1, ap) if pts else []
    # Le dernier tour n'est compté qu'une fois bouclé : 5 min de tolérance.
    return holds[-1] if holds and now - holds[-1]["end"] < 300 else None


def survey(ap, idx, limit, now):
    """État du terrain : finales, attentes en cours, vols analysés, avions non vérifiés."""
    acs = around(ap)
    finals = sorted((*f, a["cs"]) for a in acs if (f := on_final(a, ap)))
    final_cs = {f[2] for f in finals}
    parked, climbing, landing, inbound = [], [], [], []
    for a in sorted(acs, key=lambda a: a["d"]):
        if a.get("alt_baro") == "ground":
            if a["d"] < 5:
                parked.append(a)
        elif a["rate"] > 500:
            climbing.append(a)
        elif a["cs"] in final_cs:
            landing.append(a)
        elif a["d"] > 5 and 3000 < (a.get("alt_baro") or 0) - ap.elev < 22000:
            inbound.append(a)
    # Un avion en attente est en palier ou descend doucement : ceux-là d'abord.
    inbound.sort(key=lambda a: abs(a["rate"]) > 1200)
    first = (landing + inbound)[:min(len(landing) + INBOUND, limit)]
    rest = parked + climbing
    rest, skipped = rest[:limit - len(first)], len(rest) - max(0, limit - len(first))

    def one(a):
        try:
            raw = get(f"/1/trace/full/{a['hex']}")
        except (Quota, OSError):
            return None
        doc = raw and compact(raw, re.compile(b""))
        return json.loads(doc) if doc else {}

    with ThreadPoolExecutor(4) as ex:
        docs = list(ex.map(one, first + rest))
    holding, checked, tracks = [], 0, {}
    for a, d in zip(first, docs):
        if not d:
            continue
        final = a["cs"] in final_cs
        h = None if final else current_holds(d, ap, now)
        checked += not final
        if h:
            holding.append((a, h))
        if h or final:
            tracks[a["hex"]] = (a, d, next((f[0] for f in finals if f[2] == a["cs"]), None))
    flights = [f for d in docs[len(first):] if d for f in analyze_docs([d], idx, AIRLINE)]
    return {"finals": finals, "holding": holding, "checked": checked, "inbound": len(inbound),
            "flights": flights, "tracks": tracks, "docs": {d["icao"]: d for d in docs if d}, "missed": sum(d is None for d in docs) + max(0, skipped)}


def arrivals(flights, ap, since, now):
    # Moins de 3 min : l'avion est peut-être encore en finale.
    return sorted((f for f in flights if f["arr"] == ap.icao and not f.get("inferred")
                   and since <= f["t1"] <= now - 180), key=lambda f: -f["t1"])


def replay_path(doc, ap, start, end, since):
    """Points [t, lat, lon, ft] de l'arrivée : entrée dans le rayon, ou première attente, jusqu'à `end`."""
    pts = [p for p in doc["trace"] if since <= p[0] <= end and height(p) is not None]
    first = len(pts)
    while first and (dist(pts[first - 1][1], pts[first - 1][2], ap.lat, ap.lon) < RADIUS * NM
                     or (start and pts[first - 1][0] > start - 120)):
        first -= 1
    out = []
    for p in pts[first:]:
        if not out or p[0] - out[-1][0] >= 4 or p is pts[-1]:
            out.append([round(p[0]), round(p[1], 4), round(ap.lon + angle(p[2], ap.lon), 4),
                        0 if ground(p) else max(50, round(height(p) - ap.elev))])
    return out


def replay_data(ap, st, found, hours, now, wx, lines, ref):
    """Données de la page animée."""
    since, flights = now - hours * 3600, []

    def add(cs, typ, dep, rwy, t1, holds, path):
        if len(path) > 5:
            flights.append({"cs": cs, "type": typ, "dep": dep, "rwy": rwy, "t1": t1, "p": path, "holds": [
                {k: h[k] for k in ("start", "end", "min", "lat")} | {"lon": ap.lon + angle(h["lon"], ap.lon)}
                for h in holds if h["end"] > since and h.get("nm", 0) < 150]})

    for f in found:
        holds = [h for h in f["holds"] if h["nm"] < 150]
        add(f["cs"], f["type"], f["dep"], f["rwy"], f["t1"], f["holds"],
            replay_path(st["docs"][f["hex"]], ap, holds and holds[0]["start"], f["t1"] + 40, max(since, f["t0"])))
    for a, d, rwy in st["tracks"].values():
        pts = [p for p in d["trace"] if now - p[0] < 5400]
        holds = find_holds(pts, 0, len(pts) - 1, ap) if pts else []
        path = replay_path(d, ap, holds and holds[0]["start"], now, since)
        # La trace de l'API a parfois quelques minutes de retard sur la position en direct.
        if path and 5 < now - path[-1][0] < 600:
            alt = a.get("alt_geom", a["alt_baro"])
            path.append([round(now), round(a["lat"], 4), round(ap.lon + angle(a["lon"], ap.lon), 4),
                         max(50, round(alt - ap.elev))])
        add(a["cs"], a.get("t"), None, rwy, None, holds, path)
    return {"ap": {"icao": ap.icao, "name": ap.name, "lat": ap.lat, "lon": ap.lon,
                   "rw": [[a.ident, a.lat, a.lon, b.lat, b.lon] for a, b in zip(ap.runways[::2], ap.runways[1::2])]},
            "t0": round(since), "t1": round(now), "flights": flights, "metar": wx["metar_t"], "taf": "\n".join(wx["taf"]),
            "now": [re.sub(r"^- |\*\*", "", x) for x in lines], "map": basemap(ap, ref)}


def taf_lines(t):
    return re.sub(r" (?=BECMG|FM\d{6}|PROB\d\d|(?<!PROB\d\d )TEMPO)", "\n  ", t)


def report(ap, st, found, hours, now, wx):
    def hm(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M")

    def fr(x):
        return str(x).replace(".", ",")

    def runways(fl):
        return ", ".join(f"{r} ({c})" for r, c in Counter(f["rwy"] for f in fl if f["rwy"]).most_common()) or "?"

    o = [f"## {ap.icao} {ap.name}", "", f"### En ce moment, {hm(now)} UTC", ""]
    if st["finals"]:
        by = {}
        for rwy, nm, cs in st["finals"]:
            by.setdefault(rwy, []).append(f"{cs} à {fr(nm)} NM")
        o += [f"- **En finale piste {r}** : {', '.join(v)}" for r, v in by.items()]
    else:
        o.append("- **En finale** : aucun avion capté")
    if st["holding"]:
        o += [f"- **En attente ou tout juste sorti** : {a['cs']}, {fr(h['min'])} min de circuit, {a['alt_baro']} ft, à {round(a['d'])} NM "
              "(destination non confirmée)" for a, h in st["holding"]]
    elif st["checked"]:
        o.append(f"- **En attente** : aucun sur {st['checked']} avions vérifiés, "
                 f"{st['inbound']} volant à moins de 60 NM sans être en finale ni en montée")
    else:
        o.append("- **En attente** : non vérifié, aucun avion en approche capté")

    o += ["", f"### Atterrissages des {hours} dernières heures" if hours > 1 else "### Atterrissages de la dernière heure", ""]
    if found:
        o += ["| Il y a | Captés | Pistes | Avec attente |", "|---|---|---|---|"]
        for h in range(hours):
            fl = [f for f in found if h * 3600 <= now - f["t1"] < (h + 1) * 3600]
            held = [f"{f['cs']} {fr(round(sum(x['min'] for x in f['holds']), 1))} min" for f in fl if f["holds"]]
            o.append(f"| {'moins de 1 h' if not h else f'{h} à {h + 1} h'} | {len(fl)} | {runways(fl) if fl else ''} | "
                     f"{', '.join(held) or ('aucun' if fl else '')} |")
    else:
        o.append("Rien de capté : couverture insuffisante ou aucun trafic. Cela ne dit rien des pistes en service.")
    ga = [(f, g) for f in found for g in f["ga"]]
    if ga:
        o += ["", "**Remises de gaz :** " + ", ".join(f"{f['cs']} piste {g['rwy']} à {hm(g['t'])}" for f, g in ga)]
    if st["missed"]:
        o += ["", f"⚠ {st['missed']} avions au sol ou au départ non vérifiés (limite, quota ou panne)."]

    for title, rows in (("METAR", wx["metar"][:4]), ("TAF en vigueur", wx["taf"])):
        o += ["", f"### {title}", "", "```", *(rows or ["Non disponible"]), "```"]
    if found:
        o += ["", "### Détail", "", "| Posé UTC | Vol | Type | De | Piste | 40 NM | Attente |", "|---|---|---|---|---|---|---|"]
        for f in found:
            h = f"{fr(round(sum(x['min'] for x in f['holds']), 1))} min" if f["holds"] else ""
            tma = f"{fr(f['tma'])} min" if f.get("tma") else ""
            o.append(f"| {hm(f['t1'])} | {f['cs']} | {f['type'] or ''} | {f['dep'] or '?'} | {f['rwy'] or '?'} | {tma} | {h} |")
    o += ["", "Échantillon : les avions garés transpondeur coupé manquent. Ne remplace pas l'ATIS. "
              "Données adsb.lol (ODbL), NOAA."]
    return "\n".join(o)


def current_weather(icao, hours):
    with tempfile.TemporaryDirectory() as d:
        w, out = Weather(Path(d)), {"metar_t": []}
        for key, params, field in (("metar", {"hours": hours + 1}, "rawOb"), ("taf", {}, "rawTAF")):
            try:
                rows = w._get(key, ids=icao, **params)
            except Unavailable:
                rows = []
            out[key] = [r[field] if key == "metar" else taf_lines(r[field]) for r in rows]
            if key == "metar":
                out["metar_t"] = sorted((r["obsTime"], r["rawOb"]) for r in rows)
        return out


def main():
    p = argparse.ArgumentParser(prog="prepavol.live")
    p.add_argument("terrain", help="code OACI ou IATA")
    p.add_argument("--heures", type=int, default=3, choices=range(1, 13), metavar="1-12")
    p.add_argument("--max", type=int, default=50, help="nombre maximal d'avions vérifiés, une requête chacun")
    p.add_argument("--data", type=Path, default=Path("data"))
    p.add_argument("--page", type=Path, default=Path("site/direct.html"), help="page animée à écrire")
    a = p.parse_args()
    code = a.terrain.strip().upper()
    airports.fetch(a.data / "ref")
    idx = AirportIndex(a.data / "ref")
    ap = idx.by_icao.get(code) or next((x for x in idx.by_icao.values() if code and x.iata == code), None)
    if not ap:
        p.error(f"terrain inconnu : {code}")
    now = time.time()
    try:
        st = survey(ap, idx, a.max, now)
    except Quota:
        raise SystemExit("Quota adsb.lol atteint pour cette adresse. Réessayez plus tard ou fournissez "
                         "une clé gratuite dans ADSBLOL_KEY (https://www.adsb.lol/request).")
    found = arrivals(st["flights"], ap, now - a.heures * 3600, now)
    wx = current_weather(ap.icao, a.heures)
    text = report(ap, st, found, a.heures, now, wx)
    print(text)
    data = replay_data(ap, st, found, a.heures, now, wx,
                       [x for x in text.split("###")[1].splitlines() if x.startswith("- ")], a.data / "ref")
    a.page.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    a.page.write_text((Path(__file__).parent / "direct.html").read_text().replace("/*DONNEES*/null", blob))


if __name__ == "__main__":
    main()
