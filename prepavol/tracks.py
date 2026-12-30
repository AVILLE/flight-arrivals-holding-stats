"""Arrivées et départs, toutes compagnies : extraction d'une journée d'archive et format compact des trajectoires."""
import re
from collections import defaultdict
from math import atan2, cos, degrees, hypot, radians

from .airports import angle, dist
from .analyze import NM, analyze_docs, find_end, find_holds, ground, height, split_legs

AIRLINE = "^[A-Z]{3}[0-9]"
# Avions légers : écoles et aéro-clubs, dont les tours de piste ne sont pas des imprévus
LIGHT = re.compile(r"(C[12]\d\d|C[TP]\w\w|P\d+|PA|DA|DR|SR2|BE[2-9]|B350|AC|TB|M20|LJ|H25|GA|R\d\d|EC|AS|H\d|S\d\d$|A1[0-7]9$|B4\d\d|PIVI|PC\d|BN2|C5\d\d|GLID)")
RADIUS = 45  # NM autour du terrain conservés dans l'historique


def arrival_path(pts, ap, start, end, since, radius=RADIUS):
    """Points [t, x, y, ft] (NM est, NM nord, ft sol) de l'entrée dans le rayon, ou de la
    première attente si elle est plus lointaine, jusqu'à `end`."""
    pts = [p for p in pts if since <= p[0] <= end and height(p) is not None]
    first = len(pts)
    while first and (dist(pts[first - 1][1], pts[first - 1][2], ap.lat, ap.lon) < radius * NM
                     or (start and pts[first - 1][0] > start - 120)):
        first -= 1
    k, out = cos(radians(ap.lat)) * 60, []
    for p in pts[first:]:
        if not out or p[0] - out[-1][0] >= 6 or p is pts[-1]:
            out.append((p[0], angle(p[2], ap.lon) * k, (p[1] - ap.lat) * 60,
                        0 if ground(p) else max(50, height(p) - ap.elev)))
    return out


def simplify(p, tol=0.12, alt=250):
    """Garde les points nécessaires pour rejouer la position à `tol` NM près au bon instant."""
    if len(p) < 3:
        return p
    keep, stack = {0, len(p) - 1}, [(0, len(p) - 1)]
    while stack:
        a, b = stack.pop()
        (ta, xa, ya, ha), (tb, xb, yb, hb) = p[a], p[b]
        worst, at = 1.0, None
        for i in range(a + 1, b):
            t, x, y, h = p[i]
            k = (t - ta) / (tb - ta) if tb > ta else 0
            e = max((abs(x - xa - k * (xb - xa)) + abs(y - ya - k * (yb - ya))) / tol,
                    abs(h - ha - k * (hb - ha)) / alt, 1.01 if (h == 0) != (ha == 0) and p[i - 1][3] else 0)
            if e > worst:
                worst, at = e, i
        if at:
            keep.add(at)
            stack += [(a, at), (at, b)]
    return [p[i] for i in sorted(keep)]


def encode(path, base):
    """Différences en base 64 (algorithme « polyline ») : t en 2 s avant `base`, x et y en 0,02 NM, 50 ft."""
    out, prev = [], (0, 0, 0, 0)
    for t, x, y, h in path:
        cur = (round((t - base) / 2), round(x * 50), round(y * 50), round(h / 50))
        for v, w in zip(cur, prev):
            n = (v - w) << 1
            n = ~n if n < 0 else n
            while n >= 32:
                out.append(chr((32 | n & 31) + 63))
                n >>= 5
            out.append(chr(n + 63))
        prev = cur
    return "".join(out).replace("\\", " ")  # évite l'échappement JSON


def decode(s, base):
    out, i, cur = [], 0, [0, 0, 0, 0]
    s = s.replace(" ", "\\")
    while i < len(s):
        for k in range(4):
            n = shift = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                n |= (b & 31) << shift
                shift += 5
                if b < 32:
                    break
            cur[k] += ~(n >> 1) if n & 1 else n >> 1
        out.append((base + cur[0] * 2, cur[1] / 50, cur[2] / 50, cur[3] * 50))
    return out


def sector(path):
    """Secteur d'entrée (0 à 7, de 45°, 0 = nord) au dernier passage des 40 NM, ou None."""
    for (_, x0, y0, _), (_, x1, y1, _) in reversed(list(zip(path, path[1:]))):
        a, b = hypot(x0, y0), hypot(x1, y1)
        if a > 40 >= b:
            k = (a - 40) / (a - b)
            x, y = x0 + k * (x1 - x0), y0 + k * (y1 - y0)
            return int((degrees(atan2(x, y)) + 360 + 22.5) % 360 // 45)
    return None


def direct_time(r):
    """Minutes des 40 NM au toucher, tours d'attente déduits. r : ligne d'arrivée."""
    lo = -60 * r[7]
    return r[7] - sum(max(0, h[0] + h[1] - max(lo, h[0])) for h in r[8]) / 60


def low(v):
    """Temps fluide : 20e centile, 0 si moins de 20 vols."""
    return round(sorted(v)[len(v) // 5], 1) if len(v) >= 20 else 0


def references(arrivals, departures):
    """Temps « fluides » d'un terrain : 20e centile observé, par piste. Un vol est rallongé quand il dépasse
    ce temps. Arrivées : {piste: [min par secteur d'entrée, 0 si trop peu de vols]} ; départs : {piste: min}."""
    into, out = defaultdict(lambda: [[] for _ in range(8)]), defaultdict(list)
    for r in arrivals:
        if r[4] and r[7] and (s := sector(decode(r[10], r[0]))) is not None:
            into[r[4]][s].append(direct_time(r))
    for r in departures:
        if r[4] and r[7]:
            out[r[4]].append(r[7])
    return {"a": {k: v for k, x in sorted(into.items()) if any(v := [low(s) for s in x])},
            "d": {k: low(x) for k, x in sorted(out.items()) if low(x)}}


def hold_row(h, base):
    return [round(h["start"] - base), round(h["end"] - h["start"]), h["turns"], int(h["dir"] == "droite"),
            *map(round, h["alt"]), h["lat"], h["lon"]]


def row(cs, typ, dep, rwy, sure, t0, t1, tma, holds, ga, path, base=None):
    """Ligne commune à l'historique et au direct. t1 = 0 : pas encore posé, instants relatifs à `base`."""
    base = base or t1
    return [round(t1), cs, typ or "", dep or "", rwy or "", int(sure), round((base - t0) / 60) if t0 else 0, tma or 0,
            [hold_row(h, base) for h in holds], [[round(g["t"] - base), g["agl"], g["rwy"]] for g in ga],
            encode(simplify(path), base)]


def flight_row(f, pts, ap, since=0, radius=RADIUS):
    holds = [h for h in f["holds"] if h["nm"] < 150 and h["end"] > since]
    path = arrival_path(pts, ap, holds and holds[0]["start"], f["t1"] + 40, max(since, f["t0"]), radius)
    return row(f["cs"], f["type"], f["dep"], f["rwy"], f["q"] == "sure", f["t0"], f["t1"], f.get("tma"),
               holds, f["ga"], path)


def departure_path(pts, ap, start, radius=RADIUS):
    """Points [t, x, y, ft] depuis `start` jusqu'à la sortie du rayon."""
    k, out = cos(radians(ap.lat)) * 60, []
    for p in pts:
        if p[0] < start or height(p) is None:
            continue
        if dist(p[1], p[2], ap.lat, ap.lon) > radius * NM or p[0] > start + 6 * 3600:
            break
        if not out or p[0] - out[-1][0] >= 6 or not ground(p) and not out[-1][3]:
            out.append((p[0], angle(p[2], ap.lon) * k, (p[1] - ap.lat) * 60,
                        0 if ground(p) else max(50, height(p) - ap.elev)))
    n = sum(not h for *_, h in out)  # tracé plus fin au sol, pour suivre les voies de circulation
    return simplify(out[:n], 0.04) + simplify(out[n:])


def departure_row(f, pts, ap, radius=RADIUS):
    """[envol, indicatif, type, destination, piste, sûre, durée du vol, roulage (min), arrêts [[début, durée]],
    1 décollage interrompu + 2 retour au terrain, trajectoire], instants relatifs à l'envol."""
    t, x = f["t0"], f["out"]
    taxi = x["taxi"]
    # Retour au terrain : avion de ligne revenu en moins de 2 h sans s'éloigner de plus de 100 NM. Au-delà,
    # c'est plutôt une escale que les récepteurs n'ont pas vue.
    back = f["arr"] == ap.icao and 360 < f["t1"] - t < 7200 and not LIGHT.match(f["type"] or "C172") and all(
        dist(p[1], p[2], ap.lat, ap.lon) < 100 * NM for p in pts if t <= p[0] <= f["t1"])
    return [t, f["cs"], f["type"] or "", f["arr"] or "", x["rwy"] or "", int(x["sure"]),
            round((f["t1"] - t) / 60) if f["arr"] else 0, round((t - taxi["off"]) / 60, 1) if taxi else 0,
            [[a - t, b - a] for a, b in taxi["stops"]] if taxi else [], (taxi["rto"] if taxi else 0) + 2 * back,
            encode(departure_path(pts, ap, taxi["off"] if taxi else t - 90, radius), t)]


class Extractor:
    """Tire d'une trace quotidienne les arrivées et départs des terrains suivis."""

    def __init__(self, idx, wanted):
        self.idx, self.wanted = idx, wanted
        self.cells = set()
        for i in wanted:
            a = idx.by_icao[i]
            for y in range(int((a.lat - 0.2) * 5) - 1, int((a.lat + 0.2) * 5) + 2):
                for x in range(int((a.lon - 0.3) * 5) - 1, int((a.lon + 0.3) * 5) + 2):
                    self.cells.add((y, x))

    def useful(self, doc):
        return any((p[3] == "ground" or (p[3] or 99999) < 12000) and (int(p[1] * 5), int(p[2] * 5)) in self.cells
                   for p in doc["trace"] if p[1] is not None)

    def analyze(self, docs, since=0):
        doc = {**docs[-1], "trace": sorted((p for d in docs for p in d["trace"] if p[1] is not None), key=lambda p: p[0])}
        return doc, analyze_docs([doc], self.idx, AIRLINE, self.wanted, since)

    def flights(self, docs, done=None):
        doc, flights = done or self.analyze(docs)
        out = []
        for f in flights:
            if f["arr"] in self.wanted and not f.get("inferred") and f.get("ga") is not None:
                out.append((f["arr"], f["t1"], flight_row(f, doc["trace"], self.idx.by_icao[f["arr"]])))
        return out

    def departures(self, done):
        doc, flights = done
        return [(f["dep"], f["t0"], departure_row(f, doc["trace"], self.idx.by_icao[f["dep"]])) for f in flights if f.get("out")]

    def journey(self, doc, f):
        """[indicatif, départ, arrivée, t0, t1, détour] ; détour = trajectoire et attentes d'un vol
        nettement plus long que la route directe (candidat au déroutement), sinon None."""
        a, b, detour = self.idx.by_icao.get(f["dep"]), self.idx.by_icao.get(f["arr"]), None
        if a and b:
            pts = [p for p in doc["trace"] if f["t0"] <= p[0] <= f["t1"] and height(p) is not None]
            step = pts[::max(1, len(pts) // 150)] + pts[-1:]
            flown = sum(dist(p[1], p[2], q[1], q[2]) for p, q in zip(step, step[1:])) / NM
            if flown > 1.25 * dist(a.lat, a.lon, b.lat, b.lon) / NM + 60:
                last = [p for p in pts if p[0] > f["t1"] - 10800]
                k = cos(radians(b.lat)) * 60
                flat = [(p[0], angle(p[2], b.lon) * k, (p[1] - b.lat) * 60, 0 if ground(p) else height(p)) for p in last]
                holds = f["holds"] if f["arr"] in self.wanted else find_holds(last, 0, len(last) - 1, b)
                detour = [[[round(t - f["t1"]), round(b.lat + y / 60, 3), round(b.lon + x / k, 3), round(h, -1)]
                           for t, x, y, h in simplify(flat, 0.4, 500)], [hold_row(h, f["t1"]) for h in holds]]
        return [f["cs"], f["dep"], f["arr"], f["t0"], f["t1"], detour]

    def day(self, doc, start):
        """(arrivées, tête, queue, tous les vols, départs). La tête et la queue servent à recoller un vol coupé par minuit :
        queue = origine et dernière heure du vol en cours à la fin du jour ; tête = heure du premier
        atterrissage d'un avion déjà en vol à minuit, avec sa trajectoire s'il est arrivé avant 1 h 30."""
        pts, head, tail = [p for p in doc["trace"] if height(p) is not None], None, None
        if not pts:
            return [], None, None, [], []
        done, useful = self.analyze([doc], start), self.useful(doc)
        got, gone = (self.flights(None, done), self.departures(done)) if useful else ([], [])
        if got and pts[0][3] != "ground" and height(pts[0]) > 1500 and pts[0][0] < start + 7200:
            t1 = min(t for _, t, _ in got)
            head = [t1, [p for p in pts if p[0] <= t1 + 60] if t1 < start + 5400 else None]
        if pts[-1][3] != "ground" and pts[-1][0] > start + 86400 - 7200:
            i = split_legs(pts)[-1][0]
            dep = find_end(pts, i, len(pts) - 1, self.idx, False)[0]
            tail = [dep and dep.icao, round(pts[i][0]), doc["type"],
                    thin([p for p in pts[i:] if p[0] > start + 86400 - 3600])]
        return got, head, tail, [self.journey(done[0], f) for f in done[1] if f["arr"] and not f.get("inferred")], gone


def thin(pts):
    """Allège sans perdre les virages."""
    out = []
    for p in pts:
        if not out or p is pts[-1] or p[0] - out[-1][0] >= 60 or p[7] and not any(q[7] for q in out) \
                or p[5] is None or out[-1][5] is None or abs(angle(p[5], out[-1][5])) > 5:
            out.append(p)
    return out


def stitch(extractor, hexa, tail, head):
    """Refait l'analyse d'une arrivée survenue peu après minuit : [(terrain, t1, ligne)]."""
    docs = [{"icao": hexa, "type": tail[2], "trace": t} for t in (tail[3], head[1])]
    return [x for x in extractor.flights(docs) if abs(x[1] - head[0]) < 10]
