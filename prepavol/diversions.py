"""Déroutements probables. L'ADS-B ne transmet pas le plan de vol : la destination prévue est
déduite des autres jours, puis confirmée si l'avion rejoint ensuite ce terrain."""
from collections import Counter, defaultdict
from math import cos, radians

from .airports import angle, dist
from .analyze import NM
from .tracks import encode

DAY = 86400


def find(flights, positions, tracked, after=0):
    """flights : [hex, indicatif, départ, arrivée, t0, t1, détour]. positions : {OACI: (lat, lon)}.

    Renvoie {terrain prévu: [vol, …]} pour les vols posés après `after`, chaque vol étant complété
    par True si l'avion a ensuite rejoint le terrain prévu."""
    seen, by_hex = defaultdict(Counter), defaultdict(list)
    # À minuit UTC les fichiers sont coupés : une fin de trace n'y est pas forcément un atterrissage.
    flights = [f for f in flights if 600 < f[5] % DAY < DAY - 600]
    for f in flights:
        seen[f[1], f[2]][f[3]] += 1
        by_hex[f[0]].append(f)
    for v in by_hex.values():
        v.sort(key=lambda f: f[5])
    out = defaultdict(list)
    for f in flights:
        if f[5] < after or not f[2]:
            continue
        others = seen[f[1], f[2]].copy()
        others[f[3]] -= 1
        (goal, n), total = others.most_common(1)[0], sum(others.values())
        # Même indicatif, même départ, au moins 3 autres jours, presque toujours la même arrivée.
        # Déjà posé là un autre jour : changement de programme plutôt que déroutement.
        if goal == f[3] or others[f[3]] > 0 or n < 3 or n < 0.75 * total or goal not in tracked or goal == f[2]:
            continue
        a, b = positions.get(f[3]), positions.get(goal)
        if not a or not b or (f[3] != f[2] and dist(*a, *b) > 1_500_000):
            continue
        later = next((g for g in by_hex[f[0]] if g[5] > f[5]), None)
        # L'atterrissage doit être réel : 15 min de vol au moins, et l'avion repart bien de là, 40 min plus tard ou plus.
        if f[5] - f[4] < 900 or later and (later[2] != f[3] or later[4] - f[5] < 2400):
            continue
        close = dist(*a, *b) < 60 * NM and f[3] != f[2]
        sure = bool(later and later[2] == f[3] and later[3] == goal and later[4] - f[5] < DAY / 2)
        # Sans confirmation, un numéro peut simplement desservir une autre ville ce jour-là : on exige
        # un retour au départ ou un détour passé à moins de 150 NM du but.
        near = f[6] and any(dist(lat, lon, *b) < 150 * NM for _, lat, lon, _ in f[6][0])
        # Terrain à moins de 60 NM du but : souvent une approche perdue de vue, il faut la confirmation.
        if sure or not close and (near or f[3] == f[2]):
            out[goal].append([*f, sure])
    return out


def row(f, ap):
    """[t1, indicatif, départ, posé à, confirmé, attentes, trajectoire autour du terrain prévu]"""
    k, (points, holds) = cos(radians(ap.lat)) * 60, f[6] or ([], [])
    path = [(f[5] + t, angle(lon, ap.lon) * k, (lat - ap.lat) * 60, h) for t, lat, lon, h in points]
    return [f[5], f[1], f[2], f[3], int(f[7]), holds, encode(path, f[5])]
