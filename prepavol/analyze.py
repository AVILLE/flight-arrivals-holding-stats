"""Reconstruit les vols à partir des traces : atterrissage, piste, attentes, remises de gaz.

Point compact : [t, lat, lon, alt ft | "ground" | None, gs, route, drapeaux, indicatif, alt géométrique]
"""
import gzip
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import median

from .airports import AirportIndex, angle, bearing, dist

NM = 1852.0
T, LAT, LON, ALT, GS, TRK, FLG, CS, GEO = range(9)


def height(p):
    """Altitude en ft : géométrique si possible (l'altitude pression ignore le QNH)."""
    if p[ALT] == "ground":
        return 0
    return p[GEO] if p[GEO] is not None else p[ALT]


def ground(p):
    return p[ALT] == "ground"


def split_legs(pts):
    """Découpe une suite de points en vols (listes de points, sol inclus de part et d'autre)."""
    air = [i for i, p in enumerate(pts) if not ground(p) and height(p) is not None]
    if not air:
        return []
    cs, last = {}, None
    for i, p in enumerate(pts):
        last = p[CS] or last
        cs[i] = last
    # À l'instant d'un nouveau départ l'indicatif arrive parfois quelques points plus tard.
    def cs_after(i):
        for j in range(i, min(i + 40, len(pts))):
            if pts[j][CS]:
                return pts[j][CS]
        return cs[i]

    legs, start = [], air[0]
    for a, b in zip(air, air[1:]):
        gap = pts[b][T] - pts[a][T]
        cut = False
        if b > a + 1:  # passage au sol entre les deux
            cut = gap > 180
        if not cut and gap > 600:
            changed = cs_after(b) != cs[a]
            low_a, low_b = height(pts[a]) < 6000, height(pts[b]) < 6000
            nxt = [height(q) for q in pts[b:b + 8] if not ground(q) and height(q) is not None]
            climbing = nxt[-1] > nxt[0] + 300
            cut = changed or (low_a and gap > 1200) or (low_b and climbing)
        if cut:
            legs.append((start, a))
            start = b
    legs.append((start, air[-1]))
    return legs


def match_runway(points, apts, elev_max=4500):
    """Piste la mieux alignée avec des points de finale / roulage à l'atterrissage.

    Renvoie (aéroport, piste, qualité) ; qualité « sure » si la trajectoire a été
    vue jusqu'à moins de 600 ft ou sur la piste, sinon « probable ».
    """
    best = None
    for _, ap in apts:
        for rw in ap.runways:
            aligned = []
            for p in points:
                along, cross = rw.project(p[LAT], p[LON])
                if not -22000 < along < rw.length + 200 or p[TRK] is None:
                    continue
                h = height(p) - ap.elev if not ground(p) else 0
                if h > elev_max or abs(angle(p[TRK], rw.hdg)) > 12:
                    continue
                if abs(cross) < 70 + max(0, -along) * 0.03:
                    aligned.append((max(0, -along), abs(cross), h))
            if len(aligned) < 2:
                continue
            aligned.sort()
            near = aligned[:6]
            # Écart latéral moyen au plus près du seuil : départage les pistes parallèles.
            score = sum(c for _, c, _ in near) / len(near) + near[0][0] * 0.02
            if best is None or score < best[0]:
                best = (score, ap, rw, "sure" if min(h for *_, h in near) < 600 else "probable")
    return best[1:] if best else None


def climbing_out(pts, i0, i1):
    """Vrai si la trace s'arrête en montée : départ perdu de vue, pas une arrivée."""
    hs = [height(q) for q in pts[i0:i1 + 1]
          if not ground(q) and height(q) is not None and pts[i1][T] - q[T] <= 90]
    return len(hs) > 1 and hs[-1] > hs[0] + 200


def find_end(pts, i0, i1, idx, arrival):
    """Aéroport (et piste à l'arrivée) à une extrémité du vol."""
    p = pts[i1 if arrival else i0]
    apts = idx.near(p[LAT], p[LON], 25000)
    if not apts:
        return None, None, None
    if arrival and climbing_out(pts, i0, i1):
        return None, None, None
    if arrival:
        fin, j = [], i1
        while j >= i0 and p[T] - pts[j][T] < 420:
            if height(pts[j]) is not None:
                fin.append(pts[j])
            j -= 1
        j = i1 + 1
        while j < len(pts) and pts[j][T] - p[T] < 60 and ground(pts[j]) and (pts[j][GS] or 0) > 40:
            fin.append(pts[j])
            j += 1
        m = match_runway(fin, apts)
        if m:
            return m
    # Sans piste identifiée : l'aéroport le plus proche, seulement si l'avion était bas.
    for d, ap in apts:
        if height(p) - ap.elev < max(1500, d / NM * 450):
            return ap, None, None
    return None, None, None


def find_holds(pts, i0, i1, idx_dest):
    """Circuits d'attente : au moins un tour complet, même sens, en revenant près du départ."""
    P = [p for p in pts[i0:i1 + 1] if not ground(p) and height(p) is not None and p[TRK] is not None]
    if len(P) < 8:
        return []
    cum = [0.0]
    for a, b in zip(P, P[1:]):
        cum.append(cum[-1] + (angle(b[TRK], a[TRK]) if b[T] - a[T] < 150 else 1e6))
    spans, j_end = [], -1
    n = len(P)
    for i in range(n - 1):
        # Un tour ne peut commencer que dans un virage.
        if abs(cum[i + 1] - cum[i]) < 2 or cum[i + 1] - cum[i] > 1e5:
            continue
        j = i + 1
        while j < n and P[j][T] - P[i][T] <= 780:
            turn = cum[j] - cum[i]
            if abs(turn) > 1e5:
                break
            if abs(turn) >= 340:
                if dist(P[i][LAT], P[i][LON], P[j][LAT], P[j][LON]) < 14000:
                    if spans and i <= spans[-1][1]:
                        spans[-1][1] = max(spans[-1][1], j)
                    else:
                        spans.append([i, j])
                break
            j += 1
    merged = []
    for s in spans:  # deux portions séparées de moins de 4 min au même endroit = une attente
        if merged:
            a, b = P[merged[-1][1]], P[s[0]]
            if b[T] - a[T] < 240 and dist(a[LAT], a[LON], b[LAT], b[LON]) < 30000:
                merged[-1][1] = s[1]
                continue
        merged.append(list(s))
    out = []
    for i, j in merged:
        seg = P[i:j + 1]
        alts = [height(p) for p in seg]
        elev = idx_dest.elev if idx_dest else 0
        if min(alts) - elev < 2500:  # tour de piste, remise de gaz, vol à vue
            continue
        # Moins de 90 s par tour est impossible en ligne : positions GPS brouillées.
        # Virages cumulés sans signe : une attente peut changer de sens ; les trous de réception sont ignorés.
        steps = [b - a for a, b in zip(cum[i:j], cum[i + 1:j + 1]) if 2 <= abs(b - a) < 1e5]
        turned, net = sum(map(abs, steps)), sum(steps)
        if (seg[-1][T] - seg[0][T]) / (turned / 360) < 90:
            continue
        lat, lon = sum(p[LAT] for p in seg) / len(seg), sum(p[LON] for p in seg) / len(seg)
        h = {"start": round(seg[0][T]), "end": round(seg[-1][T]),
             "min": round((seg[-1][T] - seg[0][T]) / 60, 1),
             "turns": max(1, round(turned / 360)),
             "dir": "droite" if net > 0 else "gauche",
             "alt": [round(max(alts), -2), round(min(alts), -2)],
             "lat": round(lat, 3), "lon": round(lon, 3)}
        if idx_dest:
            h["nm"] = round(dist(idx_dest.lat, idx_dest.lon, lat, lon) / NM)
            h["brg"] = round(bearing(idx_dest.lat, idx_dest.lon, lat, lon))
        step = max(1, len(seg) // 120)
        h["path"] = [[round(p[LAT], 4), round(p[LON], 4)] for p in seg[::step]]
        out.append(h)
    return out


def find_go_arounds(pts, i0, i1, ap):
    """Descente sous 1500 ft en finale puis remontée d'au moins 1000 ft."""
    P = [p for p in pts[i0:i1 + 1] if height(p) is not None]
    P = [p for p in P if dist(p[LAT], p[LON], ap.lat, ap.lon) < 40000 and p[T] - pts[i0][T] > 900]
    out, low = [], None
    for p in P:
        h = 0 if ground(p) else height(p) - ap.elev
        if low is None or h < low[0]:
            low = (h, p)
        elif h > low[0] + 1000:
            # Un nouveau circuit prend plus de 4 min ; sinon c'est un point aberrant à l'atterrissage.
            if low[0] < 1500 and pts[i1][T] - low[1][T] > 240:
                near = [q for q in P if -180 < q[T] - low[1][T] <= 0]
                m = match_runway(near, [(0, ap)])
                if m and not (out and low[1][T] - out[-1]["t"] < 300):
                    out.append({"t": round(low[1][T]), "agl": round(max(0, low[0]), -1), "rwy": m[1].ident})
            low = (h, p)
    return out


def takeoff_runway(pts, i0, i1, ap):
    """Piste de décollage : roulement rapide et première minute de vol alignés avec elle. (piste, sûre) ou None."""
    near, j = [], i0 - 1
    while j >= 0 and ground(pts[j]) and pts[i0][T] - pts[j][T] < 60:
        if (pts[j][GS] or 0) > 40:
            near.append(pts[j])
        j -= 1
    j = i0
    while j <= i1 and pts[j][T] - pts[i0][T] < 60:
        if height(pts[j]) is not None and height(pts[j]) - ap.elev < 3000:
            near.append(pts[j])
        j += 1
    best = None
    for rw in ap.runways:
        aligned = []
        for p in near:
            along, cross = rw.project(p[LAT], p[LON])
            beyond = max(0, along - rw.length)
            if p[TRK] is None or not -200 < along or beyond > 9000 or abs(angle(p[TRK], rw.hdg)) > 12:
                continue
            if abs(cross) < 70 + beyond * 0.06:
                aligned.append((beyond, abs(cross), 0 if ground(p) else height(p) - ap.elev))
        if len(aligned) < 2:
            continue
        aligned.sort()
        six = aligned[:6]
        score = sum(c for _, c, _ in six) / len(six) + six[0][0] * 0.02
        if best is None or score < best[0]:
            best = (score, rw, min(h for *_, h in six) < 600)
    return best and best[1:]


def taxi_out(pts, i0, ap, since=0):
    """Roulage avant l'envol pts[i0] : {"off": départ du parking, "at": position du poste, "stops": [[début, fin] des arrêts], "rto": décollage
    interrompu}, ou None si le départ du parking n'a pas été vu. `since` : début de la trace, si elle est coupée.

    Le parking est le lieu du plus long arrêt depuis l'atterrissage précédent ou l'allumage du transpondeur.
    Un arrêt à moins de 300 m de lui (repoussage, mise en route) n'est pas compté comme attente."""
    a = i0
    while a > 0 and ground(pts[a - 1]) and pts[a][T] - pts[a - 1][T] < 900:
        a -= 1
    g = pts[a:i0]
    if len(g) < 8 or pts[i0][T] - g[-1][T] > 120:
        return None
    far = lambda p, q: dist(p[LAT], p[LON], q[LAT], q[LON])
    # Arrêts : suites de points restant à moins de 40 m du premier.
    stops, i = [], 0
    while i < len(g):
        j = i
        while j + 1 < len(g) and far(g[i], g[j + 1]) < 40:
            j += 1
        if j > i:
            stops.append((g[j][T] - g[i][T], i, j))
        i = j + 1
    landed = a > 0 and not ground(pts[a - 1]) and g[0][T] - pts[a - 1][T] < 900
    if landed:  # escale entière dans la trace : le parking est l'arrêt le plus long, 15 min au moins
        long = max(stops, default=(0, 0, 0))
        if long[0] < 900:
            return None
        k = long[2]
    else:  # trace commencée au sol : à l'arrêt ou en repoussage lent, sinon l'avion roulait déjà
        first = stops[0] if stops and stops[0][1] == 0 else (0, 0, 0)
        if first[0] < (900 if g[0][T] - since < 600 else 20):
            return None
        k = first[2]
    # Plus de 90 min immobile ailleurs : autre poste de stationnement, pas une attente au roulage.
    # Plus de 15 min tout près (moins de 60 m) ou 30 min à moins de 300 m : l'avion n'était pas vraiment parti.
    k = max([k] + [j for d, i, j in stops if i > k and (d > 5400 or d > 900 and far(g[k], g[i]) < 60
                                                        or d > 1800 and far(g[k], g[i]) < 300)])
    # Vu pour la première fois au bord de la piste : c'est un point d'attente, pas le parking.
    for rw in ap.runways[::2]:
        along, cross = rw.project(g[k][LAT], g[k][LON])
        if -300 < along < rw.length + 300 and abs(cross) < 200:
            return None
    stand, off = g[k], g[k][T]
    # Trou de réception : 5 min et 1 km, ou une demi-heure sans nouvelles.
    if any(q[T] - p[T] > 300 and far(p, q) > 1000 or q[T] - p[T] > 1800 for p, q in zip(g[k:], g[k + 1:] + [pts[i0]])):
        return None
    halts, rto = [], 0
    for p, q in zip(g[k:], g[k + 1:]):
        d = q[T] - p[T]
        if far(stand, p) > 300 and d > 0 and far(p, q) / d < 1.5:  # moins de 3 kt
            if halts and p[T] - halts[-1][1] < 15:
                halts[-1][1] = round(q[T])
            else:
                halts.append([round(p[T]), round(q[T])])
    fast = [p[T] for p in g[k:] if (p[GS] or 0) > 80]
    if fast and pts[i0][T] - fast[0] > 180:
        rto = 1
    total = pts[i0][T] - off
    # Position au poste : médiane de l'arrêt qui précède le départ.
    seat = next((g[i:j + 1] for _, i, j in stops if i <= k <= j), [stand])
    at = [round(median(p[c] for p in seat), 5) for c in (LAT, LON)]
    return {"off": round(off), "at": at, "stops": [h for h in halts if h[1] - h[0] >= 30], "rto": rto} if 120 < total < 6 * 3600 else None


def find_departure(pts, i0, i1, ap, since=0):
    """Départ de `ap` à l'envol pts[i0], ou None si la trace commence en descente (arrivée retrouvée tardivement)."""
    hs = [height(q) for q in pts[i0:i1 + 1] if not ground(q) and height(q) is not None and q[T] - pts[i0][T] <= 90]
    if len(hs) > 1 and hs[-1] < hs[0] - 200:
        return None
    rw, taxi = takeoff_runway(pts, i0, i1, ap), taxi_out(pts, i0, ap, since)
    return {"rwy": rw and rw[0].ident, "sure": bool(rw and rw[1]), "taxi": taxi}


def analyze_aircraft(files, idx, prefixes):
    docs = [json.loads(gzip.decompress(Path(f).read_bytes())) for f in files]
    return analyze_docs(docs, idx, "^(?:" + "|".join(prefixes) + r")\d")


def analyze_docs(docs, idx, callsign, wanted=None, since=0):
    """Vols d'un avion (traces compactes d'un ou plusieurs jours) dont l'indicatif correspond.
    `wanted` limite le calcul des attentes, remises de gaz et roulages à ces terrains ; `since` : début des traces."""
    pts, meta = [], {}
    for d in docs:
        meta = d
        pts += d["trace"]
    pts = [p for p in pts if p[LAT] is not None]
    pts.sort(key=lambda p: p[0])
    rx = re.compile(callsign)
    flights = []
    for i0, i1 in split_legs(pts):
        if i1 - i0 < 5:
            continue
        names = Counter(p[CS] for p in pts[i0:i1 + 1] if p[CS])
        dep = find_end(pts, i0, i1, idx, False)[0]
        arr, rwy, quality = find_end(pts, i0, i1, idx, True)
        f = {"cs": names.most_common(1)[0][0] if names else None,
             "reg": meta.get("reg"), "type": meta.get("type"), "hex": meta["icao"],
             "dep": dep and dep.icao, "arr": arr and arr.icao,
             "t0": round(pts[i0][T]), "t1": round(pts[i1][T]),
             "rwy": rwy and rwy.ident, "q": quality,
             "last": [round(pts[i1][LAT], 2), round(pts[i1][LON], 2), height(pts[i1])]}
        if arr and (wanted is None or arr.icao in wanted):
            f["ga"] = find_go_arounds(pts, i0, i1, arr)
            enter = None
            for k in range(i1, i0 - 1, -1):
                if dist(pts[k][LAT], pts[k][LON], arr.lat, arr.lon) > 40 * NM:
                    if k < i1 and pts[k + 1][T] - pts[k][T] < 120:
                        enter = pts[k + 1][T]
                    break
            f["tma"] = round((pts[i1][T] - enter) / 60, 1) if enter else None
            # Inutile de chercher une attente à l'arrivée plus de 3 h avant l'atterrissage.
            j0 = i1
            while j0 > i0 and pts[i1][T] - pts[j0][T] < 10800:
                j0 -= 1
            f["holds"] = find_holds(pts, j0, i1, arr)
        else:
            f["holds"] = []
        if dep and wanted is not None and dep.icao in wanted:
            f["out"] = find_departure(pts, i0, i1, dep, since)
        flights.append(f)
    # Hors couverture au sol, un aéroport se déduit du vol voisin du même avion.
    for a, b in zip(flights, flights[1:]):
        if b["t0"] - a["t1"] > 48 * 3600:
            continue
        if not a["arr"] and b["dep"] and b["dep"] != a["dep"]:
            a["arr"], a["inferred"] = b["dep"], True
        elif not b["dep"] and a["arr"] and not a.get("inferred"):
            b["dep"] = a["arr"]
    return [f for f in flights if f["cs"] and rx.match(f["cs"])]


_idx = None


def _init(ref):
    global _idx
    _idx = AirportIndex(Path(ref))


def _one(args):
    return analyze_aircraft(args[0], _idx, args[1])


def analyze(raw_dir: Path, ref_dir: Path, prefixes, days, workers=4):
    by_hex = defaultdict(list)
    for day in sorted(days):
        for f in sorted((raw_dir / day.isoformat()).glob("*.json.gz")):
            by_hex[f.name.split(".")[0]].append(str(f))
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(str(ref_dir),)) as ex:
        res = ex.map(_one, [(v, prefixes) for v in by_hex.values()], chunksize=4)
        return sorted((f for r in res for f in r), key=lambda f: f["t1"])
