"""Éclairs du satellite GOES-19 (détecteur GLM, NOAA, domaine public) : Amériques, un fichier toutes les 20 s.

Facultatif, comme le radar : demande numpy et h5py. Rien de libre et d'équivalent sans compte ailleurs.
"""
import io
import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import h5py
    import numpy as np
except ImportError:
    np = None

BUCKET = "https://noaa-goes19.s3.amazonaws.com/"
RANGE = 150  # NM autour du terrain
STEP = 120   # s ; un seul éclair gardé par case de 2 NM et par pas, pour rester léger


def covered(ap):
    """Champ utile du détecteur, limité à 52 degrés de latitude."""
    return np is not None and -130 < ap.lon < -20 and abs(ap.lat) < 52


def _get(url):
    for n in range(4):
        try:
            with urllib.request.urlopen(url, timeout=40) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
        except OSError:
            pass
        time.sleep(1 + n)
    return None


def _files(hour):
    body = _get(f"{BUCKET}?list-type=2&prefix=GLM-L2-LCFA/{hour:%Y/%j/%H}/")
    return re.findall(r"<Key>([^<]+)</Key>", body.decode()) if body else []


def _flashes(key):
    body = _get(BUCKET + key)
    if not body:
        return None
    t = datetime.strptime(re.search(r"_s(\d{13})", key)[1], "%Y%j%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    try:
        with h5py.File(io.BytesIO(body)) as f:
            good = f["flash_quality_flag"][()] == 0
            lat, lon = f["flash_lat"][()][good], f["flash_lon"][()][good]
    except (OSError, KeyError):
        return None
    return np.column_stack([np.full(len(lat), t), lat, lon])


def collect(start, end):
    """Tous les éclairs entre deux instants : tableau [t, lat, lon], et part des fichiers lus."""
    t0 = datetime.fromtimestamp(start, timezone.utc).replace(minute=0, second=0, microsecond=0)
    hours = [t0 + timedelta(hours=i) for i in range(int((end - t0.timestamp()) // 3600) + 1)]
    with ThreadPoolExecutor(24) as ex:
        keys = [k for ks in ex.map(_files, hours) for k in ks]
        got = list(ex.map(_flashes, keys))
    ok = [g for g in got if g is not None]
    if not ok:
        return np.zeros((0, 3)), 0
    a = np.concatenate(ok)
    return a[(a[:, 0] >= start) & (a[:, 0] < end)], len(ok) / max(1, (end - start) / 20)


def encode(a, ap, start):
    """Suite de différences [pas de temps, x, y], x et y en cases de 2 NM, codée comme les trajectoires."""
    x = (a[:, 2] - ap.lon) * 60 * np.cos(np.radians(ap.lat))
    y = (a[:, 1] - ap.lat) * 60
    near = np.hypot(x, y) < RANGE
    cells = np.column_stack([(a[near, 0] - start) // STEP, np.round(x[near] / 2), np.round(y[near] / 2)]).astype(int)
    cells = np.unique(cells, axis=0) if len(cells) else cells
    out, prev = [], (0, 0, 0)
    for row in cells.tolist():
        for v, w in zip(row, prev):
            n = (v - w) << 1
            n = ~n if n < 0 else n
            while n >= 32:
                out.append(chr((32 | n & 31) + 63))
                n >>= 5
            out.append(chr(n + 63))
        prev = row
    return "".join(out).replace("\\", " ")


def day(cache: Path, d, airports, offline=False):
    """{OACI: suite codée} pour une journée, mise en cache."""
    f = cache / f"{d}.json"
    old = json.loads(f.read_text()) if f.exists() else {}
    todo = [a for a in airports if a.icao not in old and covered(a)]
    if not todo or offline:
        return old
    start = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
    a, share = collect(start, start + 86400)
    if share < 0.5:  # journée trop trouée : rien plutôt qu'un calme trompeur, nouvel essai plus tard
        return old
    old.update({ap.icao: encode(a, ap, start) for ap in todo})
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(old))
    return old


def live(ap, start, end):
    if not covered(ap):
        return None
    a, share = collect(start, end)
    return [[round(start), encode(a, ap, start)]] if share > 0.5 else None
