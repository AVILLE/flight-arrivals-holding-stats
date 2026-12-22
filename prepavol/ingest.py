"""Ingestion des archives quotidiennes adsb.lol (GitHub Releases, licence ODbL).

L'archive d'un jour (~3,5 Go) est lue en flux, sans jamais être écrite sur
disque : on ne conserve que les avions ayant utilisé un indicatif de la
compagnie, dans un format compact (data/raw/AAAA-MM-JJ/<hex>.json.gz).
"""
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
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

BASE = "https://github.com/adsblol/globe_history_{y}/releases/download/{tag}/{tag}.tar{ext}"
UA = {"User-Agent": "prepa-vol/1.0"}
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
    """URLs de l'archive du jour : production d'abord, puis préproduction."""
    for pod in ("prod-0", "staging-0"):
        tag = f"v{day:%Y.%m.%d}-planes-readsb-{pod}"
        # Autour du 1er janvier, un jour peut être rangé dans le dépôt voisin.
        for y in (day.year, day.year + 1):
            def exists(ext):
                r = _open(BASE.format(y=y, tag=tag, ext=ext))
                if r:
                    r.close()
                return bool(r)

            if exists(".aa"):
                exts = [".aa"]
                while exists(nxt := ".a" + chr(ord(exts[-1][-1]) + 1)):
                    exts.append(nxt)
            elif exists(""):
                exts = [""]
            else:
                continue
            return [BASE.format(y=y, tag=tag, ext=e) for e in exts]
    return None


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


def _work(batch, pat):
    rx = re.compile(pat)
    return [(n, c) for n, raw in batch if (c := compact(raw, rx))]


def ingest_day(day: date, prefixes, raw_dir: Path, workers=4) -> str:
    """Renvoie 'cache', 'absent' (archive non publiée) ou un résumé."""
    out = raw_dir / day.isoformat()
    if out.is_dir():
        return "cache"
    parts = find_parts(day)
    if not parts:
        return "absent"
    tmp = raw_dir / f"{day}.{os.getpid()}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    pat = rb'"flight":\s*"(?:' + "|".join(prefixes).encode() + rb")[0-9]"
    seen = kept = 0
    pending = deque()

    def drain(limit):
        nonlocal kept
        while len(pending) > limit:
            for name, c in pending.popleft().result():
                (tmp / f"{name}.json.gz").write_bytes(gzip.compress(c, 6))
                kept += 1

    stream = io.BufferedReader(PartStream(parts), 1 << 20)
    with ProcessPoolExecutor(workers) as ex, tarfile.open(fileobj=stream, mode="r|") as tar:
        batch, size = [], 0
        for m in tar:
            hit = re.search(r"trace_full_(~?[0-9a-f]{6})\.json", m.name)
            if not hit or not m.isfile():
                continue
            raw = tar.extractfile(m).read()
            seen += 1
            batch.append((hit[1], raw))
            size += len(raw)
            if size > 4_000_000:
                pending.append(ex.submit(_work, batch, pat))
                batch, size = [], 0
                drain(workers * 3)
        pending.append(ex.submit(_work, batch, pat))
        drain(0)
    if seen < 1000:
        raise RuntimeError(f"archive {day} anormalement petite ({seen} avions)")
    if out.is_dir():  # un autre processus a terminé avant nous
        shutil.rmtree(tmp)
    else:
        tmp.rename(out)
    return f"{kept} avions retenus sur {seen}"
