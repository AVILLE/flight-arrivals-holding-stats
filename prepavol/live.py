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
import random
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from math import cos, radians
from pathlib import Path

from . import airports, lightning, rain
from .airports import AirportIndex, angle, bearing, dist
from .analyze import NM, analyze_docs, find_holds
from .build import airport_card, background, dump, plans, static, timezones
from .ingest import compact
from .tracks import AIRLINE, arrival_path, departure_row, flight_row, row
from .weather import Unavailable, Weather

API = "https://api.adsb.lol"
QUOTA = ("Quota adsb.lol atteint pour cette adresse. Réessayez plus tard ou fournissez une clé gratuite "
         "dans ADSBLOL_KEY (https://www.adsb.lol/request).")
INBOUND = 15  # avions en approche vérifiés, au plus
RADIUS = 60   # NM autour du terrain


class Quota(Exception):
    pass


class BadKey(Exception):
    pass


quota = {}  # état du relevé en cours

# Limites d'une clé gratuite : 20 requêtes / 30 s, 120 / min, 300 / h, 1 000 / jour. Des refus répétés
# peuvent la faire révoquer : on reste en dessous, avec une marge, au lieu d'attendre le refus.
WINDOWS = ((30, 18), (60, 100), (3600, 280), (86400, 950))
sent, turn = deque(), threading.Lock()


def delay(now):
    """Secondes à attendre avant la prochaine requête ; Quota si la limite horaire ou journalière est atteinte."""
    while sent and now - sent[0] > 86400:
        sent.popleft()
    wait = 0
    for span, most in WINDOWS:
        if len(sent) >= most and now - sent[-most] < span:
            if span > 60:
                raise Quota
            wait = max(wait, span - (now - sent[-most]))
    return wait


def book():
    """Réserve un créneau : une seule requête à la fois franchit ce point."""
    with turn:
        if quota.get("stop"):
            raise Quota
        while (wait := delay(time.time())) > 0:
            time.sleep(wait + 0.2)
        sent.append(time.time())


def pause(headers):
    """Après un refus malgré tout : attend une fois le délai demandé, puis renonce pour ce relevé."""
    quota["refus"] = headers.get("Retry-After")
    try:
        wait = float(headers.get("Retry-After") or 0)
    except ValueError:
        wait = 0
    if quota.get("seen") or not 0 < wait <= 60:
        quota["stop"] = True
        return None
    quota["seen"] = True
    return wait + random.random()


def get(path):
    headers = {"User-Agent": "prepa-vol/1.0"}
    if os.environ.get("ADSBLOL_KEY"):
        headers["x-api-key"] = os.environ["ADSBLOL_KEY"]
    for n in range(3):
        book()
        try:
            with urllib.request.urlopen(urllib.request.Request(API + path, headers=headers), timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (401, 403) and "x-api-key" in headers:
                raise BadKey from e
            if e.code == 429:
                with turn:  # les autres requêtes attendent aussi
                    wait = None if quota.get("stop") else pause(e.headers)
                    if wait is None:
                        raise Quota from e
                    time.sleep(wait)
                err = Quota()
                continue
            err = e
        except OSError as e:
            err = e
        time.sleep(1 + n)
    raise err


def around(ap, radius=RADIUS):
    """Avions de ligne à moins de `radius` NM, avec leur distance `d` en NM."""
    out = []
    for a in json.loads(get(f"/v2/point/{ap.lat:.4f}/{ap.lon:.4f}/{radius}"))["ac"]:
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
    quota.clear()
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
    rest, gone = parked + climbing, []
    if len(parked) < 10 and os.environ.get("ADSBLOL_KEY"):
        # Sol mal capté : on cherche aussi les avions déjà loin qui s'éloignent du terrain. Avec une clé
        # seulement, car chacun coûte une requête et beaucoup n'en viennent pas.
        near = {a["hex"] for a in acs}
        gone = sorted((a for a in around(ap, 250) if a["hex"] not in near and a["d"] > RADIUS and a.get("track") is not None
                       and abs(angle(a["track"], bearing(ap.lat, ap.lon, a["lat"], a["lon"]))) < 25), key=lambda a: a["d"])
        rest += gone[:max(0, limit - len(first) - len(rest))]
    rest, skipped = rest[:limit - len(first)], len(rest) - max(0, limit - len(first))

    why = Counter()
    if skipped > 0:
        why[f"limite de {limit}"] = skipped

    def one(a):
        try:
            raw = get(f"/1/trace/full/{a['hex']}")
        except Quota:
            why["quota adsb.lol"] += 1
            return None
        except OSError as e:
            why[f"panne ({getattr(e, 'code', type(e).__name__)})"] += 1
            return None
        if not raw:
            why["sans trajectoire"] += 1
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
    flights = [f for d in docs[len(first):] if d for f in analyze_docs([d], idx, AIRLINE, {ap.icao})]
    return {"finals": finals, "holding": holding, "checked": checked, "inbound": len(inbound),
            "flights": flights, "tracks": tracks, "docs": {d["icao"]: d for d in docs if d}, "missed": sum(d is None for d in docs) + max(0, skipped),
            "why": ", ".join(f"{k} : {n}" for k, n in why.most_common()),
            "seen": f"{len(parked)} au sol, {len(climbing)} au départ, {len(landing)} en finale, {len(inbound)} autres en vol"
                    + (f" ; {len(gone)} qui s'éloignent, jusqu'à 250 NM" if gone else "")}


def arrivals(flights, ap, since, now):
    # Moins de 3 min : l'avion est peut-être encore en finale.
    return sorted((f for f in flights if f["arr"] == ap.icao and not f.get("inferred")
                   and since <= f["t1"] <= now - 180), key=lambda f: -f["t1"])


def direct_file(ap, st, found, hours, now, wx, lines):
    """Relevé direct au même format qu'un historique de terrain."""
    since, rows = now - hours * 3600, []
    for f in found:
        rows.append(flight_row(f, st["docs"][f["hex"]]["trace"], ap, since, RADIUS))
    for a, d, rwy in st["tracks"].values():
        pts = [p for p in d["trace"] if now - p[0] < 5400]
        holds = [h for h in (find_holds(pts, 0, len(pts) - 1, ap) if pts else []) if h["nm"] < 150]
        path = arrival_path(d["trace"], ap, holds and holds[0]["start"], now, since, RADIUS)
        # La trace de l'API a parfois quelques minutes de retard sur la position en direct.
        if path and 5 < now - path[-1][0] < 600:
            alt = a.get("alt_geom", a["alt_baro"])
            path.append((now, angle(a["lon"], ap.lon) * cos(radians(ap.lat)) * 60, (a["lat"] - ap.lat) * 60,
                         max(50, alt - ap.elev)))
        rows.append(row(a["cs"], a.get("t"), None, rwy, True, None, 0, None, holds, [], path, now))
    gone = {f["cs"]: departure_row(f, st["docs"][f["hex"]]["trace"], ap, RADIUS) for f in st["flights"]
            if f.get("out") and f["dep"] == ap.icao and since <= f["t0"] <= now}
    return {"o": sorted(gone.values(), key=lambda x: x[0]), "ap": airport_card(ap), "t0": round(since), "t1": round(now), "f": sorted(rows, key=lambda x: x[0]),
            "metar": wx["metar_t"], "taf": [[round(since), "\n".join(wx["taf"])]] if wx["taf"] else [], "lost": [], "missed": st["missed"], "why": st["why"], "seen": st["seen"],
            "now": [re.sub(r"^- |\*\*", "", x) for x in lines]}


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
    o += ["", f"Avions captés à moins de {RADIUS} NM : {st['seen']}."]
    if quota.get("refus"):
        o += ["", f"⚠ L'API a refusé une requête malgré l'espacement (attente demandée : {quota['refus']} s)."]
    if st["why"]:
        o += ["", f"⚠ Non vérifiés : {st['why']}."]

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


class Unknown(Exception):
    pass


def run(terrain, hours, limit, data: Path, site: Path, idx=None):
    """Relève un terrain ; écrit site/d/<OACI>.json. Renvoie (données, texte)."""
    airports.fetch(data / "ref")
    idx = idx or AirportIndex(data / "ref")
    code = terrain.strip().upper()
    ap = idx.by_icao.get(code) or next((x for x in idx.by_icao.values() if code and x.iata == code), None)
    if not ap:
        raise Unknown(code)
    now = time.time()
    side = ThreadPoolExecutor(2)
    sky = side.submit(rain.live, ap)  # le radar se télécharge pendant l'analyse
    storm = side.submit(lightning.live, ap, now - min(hours, 3) * 3600, now)
    st = survey(ap, idx, limit, now)
    found = arrivals(st["flights"], ap, now - hours * 3600, now)
    wx = current_weather(ap.icao, hours)
    text = report(ap, st, found, hours, now, wx)
    out = direct_file(ap, st, found, hours, now, wx, [x for x in text.split("###")[1].splitlines() if x.startswith("- ")])
    out["map"], out["div"] = background(ap, data), []
    side.shutdown()
    if wet := sky.result():
        out["rain"] = wet
    if bolts := storm.result():
        out["bolt"] = bolts
    out["tz"] = timezones(data / "ref").get(ap.icao, "")
    dump(site / "d" / f"{ap.icao}.json", out)
    return out, text


def refresh_list(site: Path, card):
    """Ajoute le relevé à liste.json, créée au besoin."""
    f = site / "liste.json"
    d = json.loads(f.read_text()) if f.exists() else {"built": "", "days": [], "company": "", "airlines": {}, "airports": {}}
    d["airports"].setdefault(card["icao"], [card["iata"], card["name"], card["city"], 0])
    d["direct"] = sorted(x.stem for x in (site / "d").glob("*.json"))
    d["plans"] = plans(site)
    dump(f, d)
    return d


def main():
    p = argparse.ArgumentParser(prog="prepavol.live")
    p.add_argument("terrain", help="code OACI ou IATA")
    p.add_argument("--heures", type=int, default=3, choices=range(1, 13), metavar="1-12")
    p.add_argument("--max", type=int, default=50, help="nombre maximal d'avions vérifiés, une requête chacun")
    p.add_argument("--data", type=Path, default=Path("data"))
    p.add_argument("--site", type=Path, default=Path("site"))
    a = p.parse_args()
    try:
        out, text = run(a.terrain, a.heures, a.max, a.data, a.site)
    except Unknown as e:
        p.error(f"terrain inconnu : {e}")
    except Quota:
        raise SystemExit(QUOTA)
    except BadKey:
        raise SystemExit("Clé adsb.lol refusée : vérifiez le secret ADSBLOL_KEY.")
    print(text)
    icao = out["ap"]["icao"]
    liste = refresh_list(a.site, out["ap"])
    page = (Path(__file__).parent / "page.html").read_text()
    static(a.site, a.data, AirportIndex(a.data / "ref"), [icao])
    # Carte autonome de ce relevé : un seul fichier, sans serveur ni réseau.
    files = {"liste.json": {**liste, "airports": {icao: liste["airports"][icao][:3] + [0]}, "days": [], "direct": [icao]},
             f"d/{icao}.json": out}
    blob = json.dumps(files, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    (a.site / "direct.html").write_text(page.replace("/*FICHIERS*/null", blob))


if __name__ == "__main__":
    main()
