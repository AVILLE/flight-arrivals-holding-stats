"""La page analyse le direct en JavaScript : le résultat doit être celui de l'analyse Python."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from prepavol.analyze import analyze_docs
from prepavol.build import world
from prepavol.tracks import AIRLINE, departure_row
from tests.test_analyze import LAP, airport, fly


def python_rows(doc, idx):
    return [[f["cs"], f["dep"], f["arr"], f["rwy"], f["t0"], f["t1"], f.get("tma") or 0, f["q"] == "sure",
             bool(f.get("inferred")),
             [[h["start"], h["end"], h["turns"], h["dir"] == "droite", *h["alt"], h["nm"]] for h in f["holds"]],
             [[g["t"], g["agl"], g["rwy"]] for g in f.get("ga", [])],
             departure_row(f, sorted((p for p in doc["trace"] if p[1] is not None), key=lambda p: p[0]), idx.by_icao[f["dep"]])[:10]
             if f.get("out") else None] for f in analyze_docs([doc], idx, AIRLINE, set(idx.by_icao))]


def javascript_rows(docs, idx):
    run = subprocess.run(["node", str(Path(__file__).with_name("compare_direct.js"))], capture_output=True, text=True,
                         input=json.dumps({"world": world(idx, idx.by_icao), "docs": docs}), check=True)
    return json.loads(run.stdout)


def same(a, b):
    """Égalité, à une seconde ou une unité d'arrondi près."""
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(map(same, a, b))
    if isinstance(a, bool) or not isinstance(a, (int, float)):
        return a == b
    return abs(a - b) <= (1 if a > 1000 else 0.11 if a != int(a) or b != int(b) else 1)


class One:
    """Index réduit au terrain de test."""
    by_icao = {"TEST": airport()}

    def near(self, lat, lon, radius):
        from prepavol.airports import dist
        d = dist(lat, lon, 0, 0)
        return [(d, self.by_icao["TEST"])] if d <= radius else []


@unittest.skipUnless(shutil.which("node"), "Node.js absent")
class Direct(unittest.TestCase):
    def test_memes_resultats(self):
        # Croisière, attente de trois tours, puis finale en 09R jusqu'au sol.
        hold = fly([(600, 0, -5)] + LAP * 3 + [(300, 0, 0)], lon=-1.6, alt=11000, t=1000)
        t = hold[-1][0]
        final = [[t + 5 * i, 0.0001, -0.17 + i * 0.0034, 3000 - 60 * i, 140, 90, 0, None, 3000 - 60 * i] for i in range(1, 50)]
        roll = [[final[-1][0] + 3 * i, 0.0001, i * 0.001, "ground", 100 - 5 * i, 90, 0, "AFR1", None] for i in range(1, 12)]
        doc = {"icao": "abcdef", "type": "A320", "trace": hold + final + roll}
        expected, (got,) = python_rows(doc, One()), javascript_rows([doc], One())
        self.assertEqual([(f[2], f[3], len(f[9])) for f in expected], [("TEST", "09R", 1)])
        self.assertTrue(same(expected, got), (expected, got))


if __name__ == "__main__":
    unittest.main()
