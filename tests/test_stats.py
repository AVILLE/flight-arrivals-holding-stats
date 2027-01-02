import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from prepavol.stats import condense, month, publish
from prepavol.tracks import encode

T = 1767312000  # 02/01/2026 00:00 UTC
NORTH = encode([(T - 1200, 0, 50, 9000), (T - 900, 0, 30, 6000), (T, 0, 0, 0)], T)


def arrival(k, tma, hold=0):
    holds = [[-900, hold, 1, 1, 9000, 8000, 0, 0]] if hold else []
    return ["abc", "KJFK", T + k, [T + k, "AFR1", "", "", "04R", 1, 0, tma, holds, [], NORTH]]


class Statistiques(unittest.TestCase):
    def setUp(self):
        self.day = {"arrivals": [arrival(i, 15) for i in range(30)] + [arrival(3600, 25), arrival(3601, 25, 600)],
                    "departures": [["abc", "KJFK", T, [T, "DAL1", "", "", "31L", 1, 0, 20 + i % 2, [[-300, 120]], 0, ""]]
                                   for i in range(30)] + [["abc", "KJFK", T, [T, "DAL2", "", "", "31L", 1, 0, 40, [[-900, 600]], 0, ""]]]}

    def test_bilan(self):
        s = condense(self.day)
        self.assertEqual(s["KJFK"]["a"][-1][3:6], [15, 0, 10])  # 25 min dont 10 en attente, arrivée du nord
        v = month({date(2026, 1, 2): s}, {"KJFK": "America/New_York"})["airports"]["KJFK"]
        a, d = v["a"], v["d"]
        # Minuit UTC = 19 h la veille à New York.
        self.assertEqual((a["n"][19], a["n"][20], a["n"][24]), (30, 2, 32))
        self.assertEqual((a["h"][20], a["hm"][20], a["e5"][20], a["e5"][19]), (1, 10, 1, 0))
        self.assertEqual((d["t"][19], d["w"][19], d["e5"][19], d["r"]["31L"][24]), (31, 1, 1, 31))

    def test_coupure_de_minuit(self):
        late = arrival(86399, 15)
        self.assertEqual(len(condense({"arrivals": [late], "departures": [], "tails": {"abc": []}}).get("KJFK", {}).get("a", [])), 0)
        self.assertEqual(len(condense({"arrivals": [late], "departures": [], "tails": {}})["KJFK"]["a"]), 1)

    def test_site(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "liste.json").write_text("{}")
            for m in range(1, 13):
                (t / f"mois-2026-{m:02d}.json").write_text(json.dumps(month({date(2026, m, 2): condense(self.day)}, {})))
            (t / "mois-2025-12.json").write_text((t / "mois-2026-01.json").read_text())
            publish(t, t, {})
            self.assertEqual(json.loads((t / "liste.json").read_text())["stats"][0], "2026-01")  # 12 derniers mois
            self.assertEqual(len(json.loads((t / "st" / "KJFK.json").read_text())["m"]), 12)


if __name__ == "__main__":
    unittest.main()
