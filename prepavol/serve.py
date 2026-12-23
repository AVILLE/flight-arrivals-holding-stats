"""Petit serveur : la page, plus l'actualisation du direct depuis la page.

python -m prepavol.serve                 # http://localhost:8000
python -m prepavol.serve --hote 0.0.0.0  # joignable depuis le téléphone, sur le même réseau

Toute personne qui atteint le serveur peut consommer votre quota adsb.lol : un
même terrain n'est relevé qu'une fois toutes les 2 minutes, un seul à la fois.
"""
import argparse
import json
import os
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import airports, live
from .airports import AirportIndex

FRESH = 120


class Handler(SimpleHTTPRequestHandler):
    lock, cache = threading.Lock(), {}

    def __init__(self, *a, data, limit, **k):
        self.data, self.limit = data, limit
        super().__init__(*a, **k)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path != "/api/direct":
            return super().do_GET()
        q = parse_qs(url.query)
        try:
            hours = min(12, max(1, int(q.get("h", ["3"])[0])))
        except ValueError:
            hours = 3
        code = q.get("ap", [""])[0].upper()[:4]
        try:
            with self.lock:
                hit = self.cache.get((code, hours))
                if not hit or time.time() - hit["t1"] > FRESH:
                    hit, _ = live.run(code, hours, self.limit, self.data, Path(self.directory), self.idx)
                    self.cache[code, hours] = hit
                    live.refresh_list(Path(self.directory), hit["ap"])
            status, body = 200, hit
        except live.Unknown:
            status, body = 404, {"error": f"Terrain inconnu : {code}"}
        except live.BadKey:
            status, body = 502, {"error": "Clé adsb.lol refusée."}
        except live.Quota:
            status, body = 429, {"error": "Quota gratuit adsb.lol atteint. Réessayez plus tard."}
        except OSError:
            status, body = 502, {"error": "adsb.lol ne répond pas. Réessayez dans une minute."}
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, *a):
        pass


def main():
    p = argparse.ArgumentParser(prog="prepavol.serve")
    p.add_argument("--hote", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    p.add_argument("--max", type=int, default=50, help="avions vérifiés par relevé, une requête chacun")
    p.add_argument("--data", type=Path, default=Path("data"))
    p.add_argument("--site", type=Path, default=Path("site"))
    a = p.parse_args()
    airports.fetch(a.data / "ref")
    Handler.idx = AirportIndex(a.data / "ref")
    a.site.mkdir(parents=True, exist_ok=True)
    (a.site / "index.html").write_text((Path(__file__).parent / "page.html").read_text())
    print(f"http://{'localhost' if a.hote == '127.0.0.1' else a.hote}:{a.port}", flush=True)
    ThreadingHTTPServer((a.hote, a.port), partial(Handler, data=a.data, limit=a.max, directory=str(a.site))).serve_forever()


if __name__ == "__main__":
    main()
