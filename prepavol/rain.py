"""Calque de pluie : IMERG (NASA, satellite) pour l'historique, RainViewer (radars au sol) pour le direct.

Facultatif : sans numpy ni Pillow, la page fonctionne sans ce calque.
Niveaux 1 à 6 : au moins 0,5 / 2 / 5 / 10 / 20 / 40 mm/h.
"""
import io
import json
import math
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

try:
    import numpy as np
    from PIL import Image
except ImportError:
    np = None

STEPS = (0.5, 2, 5, 10, 20, 40)
WMS = ("https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi?SERVICE=WMS&REQUEST=GetMap&VERSION=1.1.1"
       "&SRS=EPSG:4326&FORMAT=image/png&TRANSPARENT=true&LAYERS=IMERG_Precipitation_Rate_30min"
       "&BBOX=-180,-90,180,90&WIDTH=3600&HEIGHT=1800&TIME={:%Y-%m-%dT%H:%M:00Z}")
COLORS = "https://gibs.earthdata.nasa.gov/colormaps/v1.3/GPM_Precipitation_Rate.xml"
RADAR = "https://api.rainviewer.com/public/weather-maps.json"
SPAN = 2.5  # degrés de latitude de part et d'autre du terrain


def fetch(url, tries=3):
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "prepa-vol/1.0"}), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
        except OSError:
            pass
        time.sleep(1 + 2 * n)
    return None


def rle(levels):
    """Suites de même niveau : chiffre du niveau, puis longueur (1 à 40) en un caractère."""
    out, flat = [], levels.ravel().tolist()
    i = 0
    while i < len(flat):
        j = i
        while j < len(flat) and flat[j] == flat[i] and j - i < 40:
            j += 1
        out.append(f"{flat[i]}{chr(48 + j - i)}")
        i = j
    return "".join(out)


def box(ap):
    dx = SPAN / max(0.2, math.cos(math.radians(ap.lat)))
    return ap.lon - dx, ap.lat + SPAN, ap.lon + dx, ap.lat - SPAN


class History:
    """Une journée = 48 images mondiales, réduites aux terrains suivis et mises en cache."""

    def __init__(self, cache: Path, offline=False):
        self.cache, self.offline = cache, offline
        self.table = None

    def _palette(self):
        if self.table is None:
            xml = fetch(COLORS)
            if not xml:
                return None
            table = {}
            for rgb, low in re.findall(r'rgb="([\d,]+)" transparent="false" sourceValue="\[([\d.]+)', xml.decode()):
                r, g, b = map(int, rgb.split(","))
                table[r << 16 | g << 8 | b] = sum(float(low) >= s for s in STEPS)
            self.keys = np.array(sorted(table))
            self.table = np.array([table[k] for k in self.keys], dtype=np.uint8)
        return self.table

    def day(self, d, airports):
        """{OACI: {"g": grille, "f": [[t, image]], "ko": [t manquants]}}"""
        f = self.cache / f"{d}.json"
        old = json.loads(f.read_text()) if f.exists() else {}
        todo = [a for a in airports if a.icao not in old]
        if not todo or np is None or self.offline or self._palette() is None:
            return old
        start = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
        crops = {}
        for a in todo:
            x0, y0, x1, y1 = box(a)
            i0, i1 = math.floor((x0 + 180) * 10), math.ceil((x1 + 180) * 10)
            j0, j1 = max(0, math.floor((90 - y0) * 10)), min(1800, math.ceil((90 - y1) * 10))
            crops[a.icao] = (np.arange(i0, i1) % 3600, slice(j0, j1))
            old[a.icao] = {"g": [i1 - i0, j1 - j0, round(i0 / 10 - 180, 1), round(90 - j0 / 10, 1), 0.1, 0.1], "f": [], "ko": []}

        def one(t):
            raw = fetch(WMS.format(datetime.fromtimestamp(t, timezone.utc)))
            if not raw:
                return t, None
            px = np.asarray(Image.open(io.BytesIO(raw)).convert("RGBA")).astype(np.int32)
            code = px[..., 0] << 16 | px[..., 1] << 8 | px[..., 2]
            at = np.clip(np.searchsorted(self.keys, code), 0, len(self.keys) - 1)
            level = np.where((self.keys[at] == code) & (px[..., 3] > 0), self.table[at], 0)
            return t, {i: level[rows][:, cols] for i, (cols, rows) in crops.items()}

        with ThreadPoolExecutor(4) as ex:
            for t, got in ex.map(one, range(start, start + 86400, 1800)):
                for i in crops:
                    if got is None:
                        old[i]["ko"].append(t)
                    elif got[i].any():
                        old[i]["f"].append([t, rle(got[i])])
        if all(len(old[i]["ko"]) < 6 for i in crops):  # journée presque complète : on fige
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(old, separators=(",", ":")))
        return old


def merge(parts):
    """Réunit les journées d'un terrain."""
    parts = [p for p in parts if p]
    if not parts:
        return None
    return {"src": "imerg", "dt": 1800, "g": parts[0]["g"], "f": [x for p in parts for x in p["f"]],
            "ko": [x for p in parts for x in p["ko"]]}


def live(ap, zoom=7):
    """Images radar des 2 dernières heures, ramenées sur une grille de 0,025°."""
    if np is None:
        return None
    raw = fetch(RADAR, 2)
    if not raw:
        return None
    info = json.loads(raw)
    x0, y0, x1, y1 = box(ap)
    if abs(ap.lat) > 80:
        return None
    n, res = 2 ** zoom, 0.025
    w, h = int((x1 - x0) / res), int((y0 - y1) / res)
    lon, lat = x0 + (np.arange(w) + 0.5) * res, np.radians(y0 - (np.arange(h) + 0.5) * res)
    px = ((lon + 180) / 360 * n * 256).astype(int)
    py = ((1 - np.arcsinh(np.tan(lat)) / math.pi) / 2 * n * 256).astype(int)
    tiles = [(i, j) for i in range(px[0] // 256, px[-1] // 256 + 1) for j in range(py[0] // 256, py[-1] // 256 + 1)]

    def tile(job):
        path, (i, j) = job
        body = fetch(f"{info['host']}{path}/256/{zoom}/{i % n}/{j}/2/0_0.png", 2)
        return body and np.asarray(Image.open(io.BytesIO(body)).convert("RGBA")).astype(np.int32)

    frames = info["radar"]["past"]
    out = {"src": "rainviewer", "dt": 600, "g": [w, h, round(x0, 3), round(y0, 3), res, res], "f": [], "ko": []}
    with ThreadPoolExecutor(6) as ex:
        got = list(ex.map(tile, [(f["path"], t) for f in frames for t in tiles]))
    for k, f in enumerate(frames):
        part = got[k * len(tiles):(k + 1) * len(tiles)]
        if any(x is None for x in part):
            out["ko"].append(f["time"])
            continue
        level = np.zeros((h, w), dtype=np.uint8)
        for (i, j), img in zip(tiles, part):
            cols, rows = np.nonzero(px // 256 == i)[0], np.nonzero(py // 256 == j)[0]
            level[np.ix_(rows, cols)] = blue_levels(img[np.ix_(py[rows] % 256, px[cols] % 256)])
        if level.any():
            out["f"].append([f["time"], rle(level)])
    out["since"] = frames[0]["time"] if frames else 0
    return out


def blue_levels(px):
    """Palette « Universal Blue » de RainViewer vers nos niveaux.

    Bleu clair à bleu nuit de 15 à 34 dBZ, jaune à orange de 35 à 44, rouge de 45 à 54, puis rose et
    blanc. Équivalence pluie de Marshall-Palmer : 18, 28, 34, 39, 44 et 49 dBZ pour nos six seuils.
    """
    r, g, b, a = (px[..., i] for i in range(4))
    out = np.zeros(r.shape, dtype=np.uint8)
    blue = (a == 255) & (b > r) & (r < 150)
    for limit, level in ((186, 1), (98, 2), (71, 3)):
        out[blue & (g <= limit)] = level
    warm = (a == 255) & (b == 0) & (r > 100)
    out[warm] = 3
    for limit, level in ((183, 4), (129, 5), (13, 6)):
        out[warm & (g <= limit)] = level
    out[(a == 255) & (b > 100) & (r >= 150)] = 6
    return out
