"""Calque météo. Historique : radar OPERA (Europe) ou NEXRAD (États-Unis), sinon pluie estimée par
satellite (IMERG, NASA). Direct : radar RainViewer.

Facultatif : sans numpy ni Pillow, la page fonctionne sans ce calque ; sans h5py, l'Europe passe au satellite.
Niveaux 1 à 6 : au moins 0,5 / 2 / 5 / 10 / 20 / 40 mm/h pour le satellite, 18 / 28 / 34 / 39 / 44 / 49 dBZ
pour les radars, équivalents selon Marshall-Palmer.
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
try:
    import h5py
except ImportError:
    h5py = None

STEPS = (0.5, 2, 5, 10, 20, 40)
DBZ = (18, 28, 34, 39, 44, 49)
WMS = ("https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi?SERVICE=WMS&REQUEST=GetMap&VERSION=1.1.1"
       "&SRS=EPSG:4326&FORMAT=image/png&TRANSPARENT=true&LAYERS=IMERG_Precipitation_Rate_30min"
       "&BBOX=-180,-90,180,90&WIDTH=3600&HEIGHT=1800&TIME={:%Y-%m-%dT%H:%M:00Z}")
COLORS = "https://gibs.earthdata.nasa.gov/colormaps/v1.3/GPM_Precipitation_Rate.xml"
OPERA = "https://s3.r1.cloud.eumetsat.int/openradar-archive-{0:%Y%m}/{0:%Y/%m/%d}/OPERA/COMP/OPERA@{0:%Y%m%dT%H%M}@0@DBZH.h5"
NEXRAD = "https://iem.weather.im/archive/data/{0:%Y/%m/%d}/GIS/uscomp/n0q_{0:%Y%m%d%H%M}.png"
RADAR = "https://api.rainviewer.com/public/weather-maps.json"
SPAN = 3.0  # degrés de latitude de part et d'autre du terrain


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


def laea(lat, lon):
    """Projection du composite OPERA (azimutale équivalente, WGS84), en mètres. Snyder, 1987, p. 187."""
    a, f = 6378137.0, 1 / 298.257223563
    e2 = f * (2 - f)
    e = math.sqrt(e2)

    def q(phi):
        s = np.sin(phi)
        return (1 - e2) * (s / (1 - e2 * s * s) - np.log((1 - e * s) / (1 + e * s)) / (2 * e))

    phi, lam, phi0 = np.radians(lat), np.radians(np.asarray(lon) - 10.0), math.radians(55.0)
    qp, rq = q(math.pi / 2), a * math.sqrt(q(math.pi / 2) / 2)
    beta, beta0 = np.arcsin(np.clip(q(phi) / qp, -1, 1)), math.asin(q(phi0) / qp)
    d = a * math.cos(phi0) / math.sqrt(1 - e2 * math.sin(phi0) ** 2) / (rq * math.cos(beta0))
    b = rq * np.sqrt(2 / (1 + math.sin(beta0) * np.sin(beta) + math.cos(beta0) * np.cos(beta) * np.cos(lam)))
    return (b * d * np.cos(beta) * np.sin(lam) + 1950000.0,
            b / d * (math.cos(beta0) * np.sin(beta) - math.sin(beta0) * np.cos(beta) * np.cos(lam)) - 2100000.0)


class Imerg:
    src, dt = "imerg", 1800

    def __init__(self):
        xml = fetch(COLORS)
        if not xml:
            raise OSError("palette IMERG indisponible")
        table = {}
        for rgb, low in re.findall(r'rgb="([\d,]+)" transparent="false" sourceValue="\[([\d.]+)', xml.decode()):
            r, g, b = map(int, rgb.split(","))
            table[r << 16 | g << 8 | b] = sum(float(low) >= s for s in STEPS)
        self.keys = np.array(sorted(table))
        self.table = np.array([table[k] for k in self.keys], dtype=np.uint8)

    def grid(self, ap):
        x0, y0, x1, y1 = box(ap)
        i0, i1 = math.floor((x0 + 180) * 10), math.ceil((x1 + 180) * 10)
        j0, j1 = max(0, math.floor((90 - y0) * 10)), min(1800, math.ceil((90 - y1) * 10))
        return ([i1 - i0, j1 - j0, round(i0 / 10 - 180, 1), round(90 - j0 / 10, 1), 0.1, 0.1],
                (np.arange(i0, i1) % 3600, slice(j0, j1)))

    def image(self, when):
        raw = fetch(WMS.format(when))
        if not raw:
            return None
        px = np.asarray(Image.open(io.BytesIO(raw)).convert("RGBA")).astype(np.int32)
        code = px[..., 0] << 16 | px[..., 1] << 8 | px[..., 2]
        at = np.clip(np.searchsorted(self.keys, code), 0, len(self.keys) - 1)
        return np.where((self.keys[at] == code) & (px[..., 3] > 0), self.table[at], 0)

    def crop(self, img, where):
        return img[where[1]][:, where[0]]


class Radar:
    """Grille de 3,6 NM ; chaque case garde le 2e plus fort de 16 points, pour ne pas perdre un noyau orageux."""
    dt, step, sub = 1200, 0.06, 4

    def grid(self, ap):
        x0, y0, x1, y1 = box(ap)
        dy, dx = self.step, round(self.step / max(0.2, math.cos(math.radians(ap.lat))), 3)
        w, h = int((x1 - x0) / dx), int((y0 - y1) / dy)
        lon = x0 + (np.arange(w * self.sub) + 0.5) * dx / self.sub
        lat = y0 - (np.arange(h * self.sub) + 0.5) * dy / self.sub
        return [w, h, round(x0, 3), round(y0, 3), dx, dy], (*self.pixels(*np.meshgrid(lat, lon, indexing="ij")), w, h)

    def crop(self, img, where):
        rows, cols, w, h = where
        inside = (rows >= 0) & (rows < img.shape[0]) & (cols >= 0) & (cols < img.shape[1])
        v = np.where(inside, img[np.clip(rows, 0, img.shape[0] - 1), np.clip(cols, 0, img.shape[1] - 1)], 0)
        n = self.sub
        v = v.reshape(h, n, w, n).swapaxes(1, 2).reshape(h, w, n * n)
        return np.partition(v, -2, axis=-1)[..., -2]


class Opera(Radar):
    src = "opera"

    def pixels(self, lat, lon):
        x, y = laea(lat, lon)
        return np.floor(-y / 1000).astype(int), np.floor(x / 1000).astype(int)

    def raw(self, when):
        body = fetch(OPERA.format(when))
        if not body:
            return None
        with h5py.File(io.BytesIO(body)) as f:
            return f["dataset1/data1/data"][()]

    def image(self, when):
        v = self.raw(when)
        return None if v is None else np.digitize(v, DBZ).astype(np.uint8)

    def covers(self, ap, sample):
        r, c = (int(x) for x in self.pixels(np.float64(ap.lat), np.float64(ap.lon)))
        return 0 <= r < sample.shape[0] and 0 <= c < sample.shape[1] and sample[r, c] > -9e6


class Nexrad(Radar):
    src = "nexrad"

    def pixels(self, lat, lon):
        return np.floor((50 - lat) / 0.005).astype(int), np.floor((lon + 126) / 0.005).astype(int)

    def image(self, when):
        body = fetch(NEXRAD.format(when))
        if not body:
            return None
        Image.MAX_IMAGE_PIXELS = None
        levels = np.digitize(np.arange(256) * 0.5 - 32.5, DBZ).astype(np.uint8)
        return levels[np.asarray(Image.open(io.BytesIO(body)))]


class History:
    """Une journée d'images par source, réduites aux terrains suivis et mises en cache."""

    def __init__(self, cache: Path, offline=False):
        self.cache, self.offline = cache, offline
        self.made = {}

    def _source(self, name):
        if name not in self.made:
            self.made[name] = {"imerg": Imerg, "opera": Opera, "nexrad": Nexrad}[name]()
        return self.made[name]

    def _choose(self, airports, d):
        """Source par terrain, choisie une fois pour toutes."""
        f = self.cache / "sources.json"
        known = json.loads(f.read_text()) if f.exists() else {}
        new = [a for a in airports if a.icao not in known]
        if new:
            sample = self._source("opera").raw(datetime(d.year, d.month, d.day, 12)) if h5py else None
            for a in new:
                if a.icao[0] == "K" and len(a.icao) == 4 and 24 < a.lat < 50:
                    known[a.icao] = "nexrad"
                else:
                    known[a.icao] = "opera" if sample is not None and self._source("opera").covers(a, sample) else "imerg"
            if sample is not None or not h5py:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(known))
        return known

    def day(self, d, airports):
        """{OACI: {"src", "dt", "g": grille, "f": [[t, image]], "ko": [t manquants]}}"""
        f = self.cache / f"{d}.json"
        old = json.loads(f.read_text()) if f.exists() else {}
        if np is None or self.offline:
            return old
        start = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
        # Journée trouée à la source : nouvel essai toutes les 12 h, pendant 5 jours.
        if old and any(x["ko"] for x in old.values()) and time.time() - start < 5 * 86400 \
                and time.time() - f.stat().st_mtime > 43200:
            old = {i: x for i, x in old.items() if not x["ko"]}  # seulement les sources trouées
        todo = [a for a in airports if a.icao not in old]
        if not todo:
            return old
        choice = self._choose(todo, d)
        done = True
        for name in ("opera", "nexrad", "imerg"):
            group = [a for a in todo if choice[a.icao] == name]
            # Le satellite comble les trous du radar.
            holes = [a for a in todo if name == "imerg" and choice[a.icao] != name and old.get(a.icao, {}).get("ko")]
            if not group and not holes:
                continue
            try:
                source = self._source(name)
            except OSError:
                done = False
                continue
            where = {}
            into = {}
            for a in group + holes:
                g, where[a.icao] = source.grid(a)
                into[a.icao] = {"src": name, "dt": source.dt, "g": g, "f": [], "ko": []}
                if a in group:
                    old[a.icao] = into[a.icao]
                else:
                    old[a.icao]["alt"] = into[a.icao]

            def one(t):
                try:
                    img = source.image(datetime.fromtimestamp(t, timezone.utc))
                except (OSError, KeyError, ValueError):  # fichier abîmé
                    img = None
                return t, None if img is None else {i: source.crop(img, w) for i, w in where.items()}

            with ThreadPoolExecutor(4) as ex:
                for t, got in ex.map(one, range(start, start + 86400, source.dt)):
                    for i in where:
                        if got is None:
                            into[i]["ko"].append(t)
                        elif got[i].any():
                            into[i]["f"].append([t, rle(got[i])])
            for a in holes:
                gaps = old[a.icao]["ko"]
                alt = into[a.icao]
                alt["f"] = [x for x in alt["f"] if any(x[0] - 1200 < k < x[0] + 1800 for k in gaps)]
        if done:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(old, separators=(",", ":")))
        return old


def merge(parts):
    """Réunit les journées d'un terrain."""
    parts = [p for p in parts if p]
    if not parts:
        return None
    return {"src": parts[0]["src"], "dt": parts[0]["dt"], "g": parts[0]["g"], "f": [x for p in parts for x in p["f"]],
            "ko": [x for p in parts for x in p["ko"]],
            **({"alt": merge([p["alt"] for p in parts if p.get("alt")])} if any(p.get("alt") for p in parts) else {})}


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
    out["since"], out["until"] = (frames[0]["time"], frames[-1]["time"]) if frames else (0, 0)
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
