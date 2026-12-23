"""Trajectoires synthétiques : python -m unittest discover tests"""
import math
import tempfile
import unittest
from pathlib import Path

from prepavol.airports import Airport, Runway
from prepavol.analyze import NM, climbing_out, find_go_arounds, find_holds, match_runway, split_legs
from prepavol.basemap import _clip_ring, _shifts
from prepavol.live import current_holds, on_final, replay_path
from prepavol.weather import Weather


def airport():
    a = Airport({"icao_code": "TEST", "gps_code": "", "ident": "TEST", "iata_code": "TST", "name": "Test",
                 "municipality": "", "latitude_deg": "0", "longitude_deg": "0", "elevation_ft": "0"})
    # Deux pistes parallèles face à l'est, espacées de 380 m.
    a.runways = [Runway("09L", 0.00342, 0, 90, 3000), Runway("09R", 0, 0, 90, 3000)]
    return a


def fly(legs, lat=0.0, lon=-1.0, alt=8000, t=0, trk=90.0):
    """legs : (durée s, virage °/s, vario ft/s) à 200 kt."""
    pts, v = [], 200 * NM / 3600
    for dur, turn, vs in legs:
        for _ in range(int(dur / 5)):
            t += 5
            trk = (trk + turn * 5) % 360
            alt += vs * 5
            lat += v * 5 * math.cos(math.radians(trk)) / 111195
            lon += v * 5 * math.sin(math.radians(trk)) / 111195
            pts.append([t, lat, lon, alt, 200, trk, 0, "AFR1", alt])
    return pts


LAP = [(60, 3, 0), (60, 0, 0), (60, 3, 0), (60, 0, 0)]


class Holds(unittest.TestCase):
    def test_hippodrome(self):
        pts = fly([(120, 0, 0)] + LAP * 3 + [(120, 0, 0)])
        h, = find_holds(pts, 0, len(pts) - 1, airport())
        self.assertEqual((h["turns"], h["dir"]), (3, "droite"))
        self.assertAlmostEqual(h["min"], 11, delta=1.5)

    def test_pas_de_faux_positif(self):
        for legs in ([(600, 0, 0)],                                    # ligne droite
                     [(60, 3, 0), (120, 0, 0), (60, -3, 0), (120, 0, 0)] * 2,  # S de régulation
                     [(60, 3, 0), (300, 0, 0), (60, 3, 0)]):           # vent arrière et base
            pts = fly(legs)
            self.assertEqual(find_holds(pts, 0, len(pts) - 1, airport()), [])

    def test_gps_brouille(self):
        pts = fly([(60, 0, 0), (60, 24, 0), (60, 0, 0)])
        self.assertEqual(find_holds(pts, 0, len(pts) - 1, airport()), [])


class Arrivals(unittest.TestCase):
    def finale(self, lat):
        return [[i, lat, -0.1 + i * 0.002, 2000 - 36 * i, 140, 90, 0, None, 2000 - 36 * i] for i in range(50)]

    def test_pistes_paralleles(self):
        self.assertEqual(match_runway(self.finale(0.0001), [(0, airport())])[1].ident, "09R")
        self.assertEqual(match_runway(self.finale(0.0034), [(0, airport())])[1].ident, "09L")

    def test_remise_de_gaz(self):
        t0 = [[-2000, 0, -2, 9000, 300, 90, 0, None, 9000]]
        up = [[50 + i, 0.0001, i * 0.002, 236 + 60 * i, 160, 90, 0, None, 236 + 60 * i] for i in range(50)]
        pts = t0 + self.finale(0.0001) + up + [[900, 0, 0.3, 3000, 160, 90, 0, None, 3000]]
        self.assertEqual([g["rwy"] for g in find_go_arounds(pts, 0, len(pts) - 1, airport())], ["09R"])
        pts = t0 + self.finale(0.0001)
        self.assertEqual(find_go_arounds(pts, 0, len(pts) - 1, airport()), [])

    def test_depart_n_est_pas_une_arrivee(self):
        up = [[i, 0.0001, i * 0.002, 60 * i, 160, 90, 0, None, 60 * i] for i in range(50)]
        self.assertTrue(climbing_out(up, 0, 49))
        self.assertFalse(climbing_out(self.finale(0.0001), 0, 49))

    def test_decoupage(self):
        a = fly([(300, 0, -20)])
        sol = [[a[-1][0] + 60 * i, a[-1][1], a[-1][2], "ground", 5, 90, 0, "AFR1", None] for i in range(1, 30)]
        b = fly([(300, 0, 20)], alt=500, t=sol[-1][0] + 60)
        self.assertEqual(len(split_legs(a + sol + b)), 2)
        # Trou de couverture en croisière : un seul vol.
        c = fly([(300, 0, 0)], alt=35000)
        d = fly([(300, 0, 0)], alt=35000, t=c[-1][0] + 9000, lon=20)
        self.assertEqual(len(split_legs(c + d)), 1)


class Direct(unittest.TestCase):
    def ac(self, **k):
        return {"lat": 0.0001, "lon": -0.1, "alt_baro": 2000, "track": 90, "rate": -700, **k}

    def test_finale(self):
        self.assertEqual(on_final(self.ac(), airport()), ("09R", 6.0))
        self.assertEqual(on_final(self.ac(lat=0.0034), airport())[0], "09L")
        for k in ({"rate": 1500}, {"track": 270}, {"alt_baro": 9000}, {"lat": 0.05}, {"alt_baro": "ground"}):
            self.assertIsNone(on_final(self.ac(**k), airport()), k)

    def test_attente_en_cours(self):
        pts = fly([(120, 0, 0)] + LAP * 2)
        self.assertIsNotNone(current_holds({"trace": pts}, airport(), pts[-1][0] + 20))
        self.assertIsNone(current_holds({"trace": pts}, airport(), pts[-1][0] + 1200))


class Carte(unittest.TestCase):
    def test_decoupe(self):
        grand = [(-9, -9), (9, -9), (9, 9), (-9, 9)]
        self.assertEqual({(abs(x), abs(y)) for x, y in _clip_ring(grand, (-1, -1, 1, 1))}, {(1, 1)})
        self.assertEqual(_clip_ring([(5, 5), (6, 5), (6, 6)], (-1, -1, 1, 1)), [])
        self.assertEqual(_shifts([(-179, 0), (-178, 1)], (178, -2, 183, 2)), [360])

    def test_trajectoire_rejouee(self):
        pts = fly([(1500, 0, 0)], lon=-1.4)
        path = replay_path({"trace": pts}, airport(), None, 1500, 0)
        self.assertLess(path[0][2], -0.9)   # commence à l'entrée dans les 60 NM
        self.assertGreater(path[0][2], -1.05)
        self.assertEqual(path[-1][0], 1500)
        # Une attente plus lointaine que 60 NM reste visible.
        self.assertLess(replay_path({"trace": pts}, airport(), 150, 1500, 0)[0][2], -1.3)


class Meteo(unittest.TestCase):
    def test_choix(self):
        with tempfile.TemporaryDirectory() as d:
            w = Weather(Path(d))
            w.metars = {"TEST": [(1000, "A"), (2800, "B")]}
            self.assertEqual([w.metar("TEST", t) for t in (999, 2799, 2800, 99999)], [None, "A", "B", None])
            # Un TAF émis après l'instant demandé ne doit jamais être présenté comme disponible.
            w._get = lambda *a, **k: [{"issueTime": "1970-01-01T00:10:00.000Z", "rawTAF": "TAF 1"},
                                      {"issueTime": "1970-01-01T01:00:00.000Z", "rawTAF": "TAF 2"}]
            w.prepare_tafs([("TEST", 1800), ("TEST", 60)])
            self.assertEqual(w.taf("TEST", 1800)["raw"], "TAF 1")
            self.assertIsNone(w.taf("TEST", 60))


if __name__ == "__main__":
    unittest.main()
