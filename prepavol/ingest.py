"""Ingestion des archives quotidiennes adsb.lol (GitHub Releases, licence ODbL).

L'archive d'un jour (~3,5 Go) est lue en flux, sans jamais être écrite sur
disque. On conserve les traces compactes de la compagnie (data/raw) et, pour
toutes les compagnies, les arrivées et départs des terrains suivis (data/jours).
"""
import calendar
import gzip
import io
import json
import os
import re
import shutil
import tarfile
import time
import urllib.error
import urllib.request
import zlib
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

from .airports import AirportIndex
from .tracks import Extractor

BASE = "https://github.com/adsblol/globe_history_{y}/releases/download/{tag}/{tag}.tar{ext}"
UA = {"User-Agent": "prepa-vol/1.0"}
ANY_AIRLINE = re.compile(rb'"flight":\s*"[A-Z]{3}[0-9]')
TRANSIENT = (OSError, urllib.error.URLError)


def _open(url, start=0, tries=6):
    """Ouvre une URL (à partir d'un octet donné). None si elle n'existe pas."""
    for n in range(tries):
        req = urllib.request.Request(url, headers=dict(UA))
        if start:
            req.add_header("Range", f"bytes={start}-")
        try:
            r = urllib.request.urlopen(req, timeout=60)
            if start and r.status != 206:
                raise OSError("reprise de téléchargement refusée par le serveur")
            return r
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except TRANSIENT as e:
            err = e
        time.sleep(2 ** n)
    raise err


class PartStream(io.RawIOBase):
    """Concatène les morceaux .tar.aa, .tar.ab… avec reprise sur coupure."""

    def __init__(self, urls):
        self.urls, self.i, self.pos, self.r = urls, 0, 0, None

    def readable(self):
        return True

    def readinto(self, b):
        fails = 0
        while self.i < len(self.urls):
            try:
                if self.r is None:
                    self.r = _open(self.urls[self.i], self.pos)
                    if self.r is None:
                        raise RuntimeError(f"morceau disparu : {self.urls[self.i]}")
                    if self.pos == 0:
                        self.size = int(self.r.headers["Content-Length"])
                data = self.r.read(len(b))
                if not data and self.pos < self.size:
                    raise OSError("flux interrompu")
            except TRANSIENT:
                fails += 1
                if fails > 8:
                    raise
                self.r = None
                time.sleep(fails)
                continue
            if data:
                self.pos += len(data)
                b[: len(data)] = data
                return len(data)
            self.i, self.pos, self.r = self.i + 1, 0, None
        return 0


def find_parts(day: date):
    """URLs de l'archive du jour. La copie de production, sauf si elle manque ou si l'autre pèse au
    moins 10 % de plus : l'exploitant conseille d'ignorer une copie nettement plus petite."""
    found = []
    for pod in ("prod-0", "staging-0"):
        tag = f"v{day:%Y.%m.%d}-planes-readsb-{pod}"
        # Autour du 1er janvier, un jour peut être rangé dans le dépôt voisin.
        for y in (day.year, day.year + 1):
            urls, size = [], 0
            for ext in [""] + [".a" + c for c in "abcdefgh"]:
                url = BASE.format(y=y, tag=tag, ext=ext)
                r = _open(url)
                if r:
                    size += int(r.headers["Content-Length"])
                    r.close()
                    urls.append(url)
                    if not ext:
                        break
                elif ext:
                    break
            if urls:
                found.append((size, urls))
                break
    if not found:
        return None
    best = max(found, key=lambda x: x[0])
    return best[1] if best[0] > 1.1 * found[0][0] else found[0][1]


def compact(raw: bytes, pattern: re.Pattern):
    """Trace readsb -> format compact, ou None si l'avion n'est pas concerné."""
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    if not pattern.search(raw):
        return None
    d = json.loads(raw)
    t0 = d["timestamp"]
    pts = []
    for p in d.get("trace", []):
        extra = p[8] or {}
        pts.append([
            round(t0 + p[0], 1), round(p[1], 5), round(p[2], 5), p[3], p[4], p[5], p[6],
            (extra.get("flight") or "").strip() or None,
            p[10] if len(p) > 10 else None,
        ])
    return json.dumps({"icao": d["icao"], "reg": d.get("r"), "type": d.get("t"), "trace": pts},
                      separators=(",", ":")).encode()


_ex = None


def _init(ref_dir, wanted):
    global _ex
    _ex = Extractor(AirportIndex(Path(ref_dir)), wanted)


def _work(batch, company, start):
    """([(hex, trace compacte si compagnie suivie, arrivées, tête, queue, vols, départs)], nombre de fichiers abîmés)."""
    out, broken = [], 0
    for name, raw in batch:
        try:
            c = compact(raw, ANY_AIRLINE)
        except (zlib.error, EOFError, OSError, ValueError, KeyError):
            broken += 1  # un avion illisible ne doit pas faire perdre la journée
            continue
        if not c:
            continue
        doc = json.loads(c)
        mine = any(p[7] and p[7][:3] in company and p[7][3:4].isdigit() for p in doc["trace"])
        got, head, tail, trips, gone = _ex.day(doc, start)
        if mine or got or tail or trips or gone:
            out.append((name, gzip.compress(c, 6) if mine else None, got, head, tail, trips, gone))
    return out, broken


def ingest_day(day: date, prefixes, wanted, data: Path, workers=4) -> str:
    """Lit l'archive d'un jour. Renvoie 'cache', 'absent' (non publiée) ou un résumé.

    Écrit les traces de la compagnie (raw/) et les arrivées de toutes les
    compagnies sur les terrains suivis (jours/).
    """
    out = data / "raw" / "-".join(prefixes) / day.isoformat()
    all_out = data / "jours" / f"{day}.json.gz"
    key = "v3 " + " ".join(sorted(wanted))
    if out.is_dir() and all_out.exists() and read_day(all_out)["wanted"] == key:
        return "cache"
    parts = find_parts(day)
    if not parts:
        return "absent"
    tmp = out.with_name(f"{day}.{os.getpid()}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    all_out.parent.mkdir(parents=True, exist_ok=True)
    start = calendar.timegm(day.timetuple())
    seen = kept = broken = 0
    arrivals, departures, flights, heads, tails = [], [], [], {}, {}
    pending = deque()

    def drain(limit):
        nonlocal kept, broken
        while len(pending) > limit:
            rows, bad = pending.popleft().result()
            broken += bad
            for name, c, got, head, tail, trips, gone in rows:
                if c:
                    (tmp / f"{name}.json.gz").write_bytes(c)
                    kept += 1
                arrivals.extend([name, *g] for g in got)
                departures.extend([name, *g] for g in gone)
                flights.extend([name, *x] for x in trips)
                if head:
                    heads[name] = head
                if tail:
                    tails[name] = tail

    stream = io.BufferedReader(PartStream(parts), 1 << 20)
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(str(data / "ref"), sorted(wanted))) as ex, \
            tarfile.open(fileobj=stream, mode="r|") as tar:
        batch, size = [], 0
        for m in tar:
            hit = re.search(r"trace_full_([0-9a-f]{6})\.json", m.name)
            if not hit or not m.isfile():
                continue
            raw = tar.extractfile(m).read()
            seen += 1
            batch.append((hit[1], raw))
            size += len(raw)
            if size > 4_000_000:
                pending.append(ex.submit(_work, batch, set(prefixes), start))
                batch, size = [], 0
                drain(workers * 3)
        pending.append(ex.submit(_work, batch, set(prefixes), start))
        drain(0)
    if seen < 1000:
        raise RuntimeError(f"archive {day} anormalement petite ({seen} avions)")
    if broken > seen / 100:
        raise RuntimeError(f"archive {day} abîmée ({broken} avions illisibles sur {seen})")
    blob = json.dumps({"wanted": key, "arrivals": arrivals, "departures": departures, "flights": flights, "heads": heads, "tails": tails}, separators=(",", ":"))
    part = all_out.with_suffix(f".{os.getpid()}")
    part.write_bytes(gzip.compress(blob.encode(), 5))
    part.replace(all_out)
    if out.is_dir():  # déjà là, d'une version sans les autres compagnies ou d'un autre processus
        shutil.rmtree(tmp)
    else:
        tmp.rename(out)
    return f"{kept} avions de la compagnie, {len(arrivals)} arrivées et {len(departures)} départs toutes compagnies" + (f", {broken} avions illisibles" if broken else "")


def read_day(path: Path):
    return json.loads(gzip.decompress(path.read_bytes()))
