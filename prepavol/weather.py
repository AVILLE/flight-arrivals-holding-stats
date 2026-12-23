"""METAR et TAF passés : aviationweather.gov (NOAA), mondial, gratuit, sans clé.

L'API garde environ un mois. Tout est mis en cache : un METAR ou un TAF émis ne
change plus. L'archive de l'Iowa State University n'a pas de TAF hors États-Unis.
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

API = "https://aviationweather.gov/api/data/"
MAX_ROWS = 400  # plafond de l'API par réponse
BATCH = 7       # terrains par requête : 7 x 48 METAR semi-horaires < 400


class Unavailable(Exception):
    pass


def issued(taf):
    return int(datetime.fromisoformat(taf["issueTime"].replace("Z", "+00:00")).timestamp())


class Weather:
    def __init__(self, cache: Path, offline=False):
        self.cache, self.offline = cache, offline
        self.metars, self.series, self.errors = {}, {}, 0
        self.lock, self.next = threading.Lock(), 0.0
        cache.mkdir(parents=True, exist_ok=True)

    def _get(self, kind, **params):
        if self.offline or self.errors > 5:  # service en panne : inutile d'insister
            raise Unavailable
        url = API + kind + "?" + urllib.parse.urlencode({**params, "format": "json"}, safe=",")
        for n in range(3):
            with self.lock:  # limite de l'API : 100 requêtes par minute
                wait = self.next - time.monotonic()
                self.next = max(time.monotonic(), self.next) + 0.65
            time.sleep(max(0, wait))
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "prepa-vol/1.0"})
                with urllib.request.urlopen(req, timeout=40) as r:
                    body = r.read()
                    self.errors = 0
                    return json.loads(body) if body.strip() else []
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return []
                err = e
                if e.code < 500 and e.code != 429:
                    break
            except (OSError, ValueError) as e:
                err = e
            time.sleep(2 ** (n + 1))
        self.errors += 1
        print(f"  météo indisponible ({kind} {params.get('ids')}) : {err}", flush=True)
        raise Unavailable

    # --- METAR : par jour, tous terrains ---
    def prepare(self, icaos, days):
        jobs, stores = [], {}
        for d in days:
            f = self.cache / f"metar-{d}.json"
            stores[d] = json.loads(f.read_text()) if f.exists() else {}
            todo = sorted(set(icaos) - stores[d].keys())
            jobs += [(d, todo[i:i + BATCH]) for i in range(0, len(todo), BATCH)]

        def one(job):
            d, ids = job
            try:
                rows = self._get("metar", ids=",".join(ids), date=f"{d:%Y%m%d}2359", hours=26)
            except Unavailable:
                return
            if len(rows) >= MAX_ROWS and len(ids) > 1:  # réponse tronquée
                for i in ids:
                    one((d, [i]))
                return
            got = {i: {} for i in ids}
            for r in rows:
                if r["icaoId"] in got:
                    got[r["icaoId"]][r["obsTime"]] = r["rawOb"]
            stores[d].update({i: sorted(v.items()) for i, v in got.items()})

        with ThreadPoolExecutor(6) as ex:
            list(ex.map(one, jobs))
        merged = {}
        for d, s in stores.items():
            (self.cache / f"metar-{d}.json").write_text(json.dumps(s))
            for i, rows in s.items():
                merged.setdefault(i, {}).update(rows)
        self.metars = {i: sorted(v.items()) for i, v in merged.items()}

    # --- TAF : relevé toutes les 2 h, tous terrains. Un amendement remplacé entre deux relevés échappe.
    def prepare_series(self, icaos, days):
        jobs, stores, ids = [], {}, sorted(icaos)
        for d in days:
            f = self.cache / f"taf-{d}.json"
            old = json.loads(f.read_text()) if f.exists() else {"ids": [], "taf": {}}
            stores[d] = old
            todo = [i for i in ids if i not in old["ids"]]
            jobs += [(d, h, todo[k:k + 40]) for h in range(0, 24, 2) for k in range(0, len(todo), 40)]
        failed = set()

        def one(job):
            d, h, batch = job
            try:
                rows = self._get("taf", ids=",".join(batch), date=f"{d:%Y%m%d}{h:02d}30")
            except Unavailable:
                failed.update((d, i) for i in batch)
                return
            for r in rows:
                stores[d]["taf"].setdefault(r["icaoId"], {})[str(issued(r))] = r["rawTAF"]

        with ThreadPoolExecutor(6) as ex:
            list(ex.map(one, jobs))
        merged = {}
        for d, s in stores.items():
            s["ids"] = sorted({*s["ids"], *(i for i in ids if (d, i) not in failed)})
            (self.cache / f"taf-{d}.json").write_text(json.dumps(s))
            for i, t in s["taf"].items():
                merged.setdefault(i, {}).update({int(k): v for k, v in t.items()})
        self.series = {i: sorted(v.items()) for i, v in merged.items()}
