"""Plans d'aéroport d'OpenStreetMap (ODbL) : voies de circulation, tarmacs, terminaux, postes de stationnement.

python -m prepavol.plans KJFK EGLL --sortie plans   # écrit plans/plan-<OACI>.json

{"date", "t": [[lettre, points]], "a": [tarmacs], "b": [[nom, contour]], "p": [[numéro, ligne d'accès du poste, ou un seul point]], "g": [[porte, lat, lon]],
 "h": [[repère, lat, lon]]} ; un point est [lat, lon].
"""
import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from math import cos, radians
from pathlib import Path

from . import airports
from .airports import AirportIndex

API = "https://overpass-api.de/api/interpreter"
KINDS = "taxiway|taxilane|apron|terminal|gate|parking_position|holding_position"
MARGIN = 1500  # mètres autour des pistes


def box(ap):
    """(sud, ouest, nord, est) des pistes, avec une marge."""
    k = cos(radians(ap.lat))
    lats, lons = [r.lat for r in ap.runways] or [ap.lat], [r.lon for r in ap.runways] or [ap.lon]
    m = MARGIN / 111195
    return min(lats) - m, min(lons) - m / k, max(lats) + m, max(lons) + m / k


def fetch(ap, tries=4):
    b = "({:.5f},{:.5f},{:.5f},{:.5f})".format(*box(ap))
    query = f'[out:json][timeout:90];(nwr["aeroway"~"^({KINDS})$"]{b};nwr["building"="terminal"]{b};);out tags geom;'
    for n in range(tries):
        try:
            req = urllib.request.Request(API, urllib.parse.urlencode({"data": query}).encode(), {"User-Agent": "prepa-vol/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.load(r)
            if d.get("remark"):  # délai ou mémoire dépassés : réponse incomplète
                raise OSError(d["remark"])
            return d
        except (OSError, ValueError) as e:
            err = e
            time.sleep(20 * (n + 1))  # serveur partagé : on lui laisse le temps
    raise err


def points(geometry):
    return [[round(p["lat"], 5), round(p["lon"], 5)] for p in geometry or [] if p]


def rings(e):
    """Contours d'un élément : une ligne, ou les bords extérieurs d'une relation, mis bout à bout."""
    if e["type"] != "relation":
        return [points(e.get("geometry"))]
    parts, out = [points(m.get("geometry")) for m in e.get("members", []) if m.get("role") != "inner"], []
    parts = [p for p in parts if len(p) > 1]
    while parts:
        ring = parts.pop(0)
        while ring[0] != ring[-1]:
            nxt = next((p for p in parts if ring[-1] in (p[0], p[-1])), None)
            if not nxt:
                break
            parts.remove(nxt)
            ring += (nxt if nxt[0] == ring[-1] else nxt[::-1])[1:]
        out.append(ring)
    return out


def center(e):
    if e["type"] == "node":
        return [round(e["lat"], 5), round(e["lon"], 5)]
    ring = max(rings(e), key=len, default=[])
    if not ring:
        return None
    return [round(sum(p[i] for p in ring) / len(ring), 5) for i in (0, 1)]


def plan(d):
    out = {"date": d.get("osm3s", {}).get("timestamp_osm_base", "")[:10], **{k: [] for k in "tabpgh"}}
    for e in d["elements"]:
        tags = e.get("tags", {})
        kind, ref = tags.get("aeroway", "terminal"), tags.get("ref") or ""
        if kind in ("taxiway", "taxilane"):
            out["t"] += [[ref, r] for r in rings(e) if len(r) > 1]
        elif kind == "apron":
            out["a"] += [r for r in rings(e) if len(r) > 3]
        elif kind == "parking_position":
            line = [] if e["type"] == "node" else max(rings(e), key=len, default=[])
            if len(line) > 1 and line[0] != line[-1]:
                out["p"].append([ref, line])
            elif c := center(e):  # point, ou contour du poste
                out["p"].append([ref, [c]])
        elif kind in ("gate", "holding_position"):
            if c := center(e):
                out["g" if kind == "gate" else "h"].append([ref, *c])
        elif e["type"] != "node":
            out["b"] += [[tags.get("name") or ref, r] for r in rings(e) if len(r) > 3]
    return out


def main():
    p = argparse.ArgumentParser(prog="prepavol.plans")
    p.add_argument("terrains", nargs="+")
    p.add_argument("--data", type=Path, default=Path("data"))
    p.add_argument("--sortie", type=Path, default=Path("plans"))
    a = p.parse_args()
    airports.fetch(a.data / "ref")
    idx = AirportIndex(a.data / "ref")
    a.sortie.mkdir(parents=True, exist_ok=True)
    for i in a.terrains:
        x = plan(fetch(idx.by_icao[i]))
        f = a.sortie / f"plan-{i}.json"
        f.write_text(json.dumps(x, ensure_ascii=False, separators=(",", ":")))
        print(i, f.stat().st_size // 1000, "Ko,", ", ".join(
            f"{n} {len(x[k])} dont {sum(bool(y[0]) for y in x[k])} nommés" for k, n in
            (("t", "taxiways"), ("p", "postes"), ("g", "portes"), ("h", "points d'attente"), ("b", "terminaux"))),
            f", tarmacs {len(x['a'])}", flush=True)
        time.sleep(5)


if __name__ == "__main__":
    main()
