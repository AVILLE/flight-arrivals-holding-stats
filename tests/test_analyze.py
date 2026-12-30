"""Trajectoires synthétiques : python -m unittest discover tests"""
import calendar
import math
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from prepavol import ingest, lightning, live, rain
from prepavol.airports import Airport, Runway
from prepavol.analyze import NM, climbing_out, find_departure, find_go_arounds, find_holds, match_runway, split_legs
from prepavol.basemap import _clip_ring, _shifts
from prepavol.build import thin_days
from prepavol.diversions import find
from prepavol.live import current_holds, on_final
from prepavol.tracks import arrival_path, departure_row, encode, references, simplify, thin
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

    def test_changement_de_sens(self):
        left = [(d, -r, v) for d, r, v in LAP]
        pts = fly([(120, 0, 0)] + LAP + left + [(120, 0, 0)])
        h, = find_holds(pts, 0, len(pts) - 1, airport())
        self.assertEqual(h["turns"], 2)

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


def ground_run(steps, x=-3000.0, y=-600.0, t=0):
    """Roulage : steps = (durée s, vitesse est m/s, vitesse nord m/s), puis décollage en 09R."""
    pts, k = [], 1 / 111195
    for dur, vx, vy in steps:
        for _ in range(int(dur / 10)):
            t, x, y = t + 10, x + vx * 10, y + vy * 10
            pts.append([t, y * k, x * k, "ground", math.hypot(vx, vy) * 1.944, 90.0, 0, "AFR1", None])
    n = len(pts)
    for i in range(1, 40):
        pts.append([t + 5 * i, y * k, (x + 75 * 5 * i) * k, 100 * i, 150, 90.0, 0, "AFR1", 100 * i])
    return pts, n


class Departs(unittest.TestCase):
    # Au poste 10 min, repoussage et mise en route 3 min, roulage, 8 min d'arrêt en file, alignement, décollage.
    STEPS = [(600, 0, 0), (60, 0, -1), (120, 0, 0), (200, 8, 0), (480, 0, 0), (100, 10, 0), (110, 0, 6), (40, 50, 0)]

    def test_roulage(self):
        pts, i0 = ground_run(self.STEPS)
        d = find_departure(pts, i0, len(pts) - 1, airport(), since=-9999)
        self.assertEqual(d["rwy"], "09R")
        self.assertAlmostEqual((pts[i0][0] - d["taxi"]["off"]) / 60, 18.5, delta=1)  # du poste à l'envol
        self.assertEqual(len(d["taxi"]["stops"]), 1)  # la mise en route n'est pas une attente
        a, b = d["taxi"]["stops"][0]
        self.assertAlmostEqual(b - a, 480, delta=20)
        self.assertEqual(d["taxi"]["rto"], 0)
        f = {"cs": "AFR1", "type": "A320", "arr": None, "t0": pts[i0][0], "t1": pts[-1][0], "out": d}
        self.assertAlmostEqual(departure_row(f, pts, airport())[7], 18.5, delta=1)

    def test_decollage_interrompu(self):
        steps = self.STEPS[:4] + [(30, 50, 0), (60, 5, 0), (300, 0, 0)] + self.STEPS[5:]
        pts, i0 = ground_run(steps, x=-6000)
        self.assertEqual(find_departure(pts, i0, len(pts) - 1, airport(), since=-9999)["taxi"]["rto"], 1)

    def test_roulage_non_vu(self):
        for steps in (self.STEPS[3:], self.STEPS[5:], [(300, 0, 0)] + self.STEPS[-1:]):
            pts, i0 = ground_run(steps, y=-100 if len(steps) == 2 else -660)
            self.assertIsNone(find_departure(pts, i0, len(pts) - 1, airport(), since=-9999)["taxi"])

    def test_coupure_de_minuit(self):
        pts, i0 = ground_run([(120, 0, 0)] + self.STEPS[3:])  # à l'arrêt en file quand la journée commence
        self.assertIsNone(find_departure(pts, i0, len(pts) - 1, airport(), since=0)["taxi"])

    def test_descente(self):
        pts = fly([(200, 0, -20)])
        self.assertIsNone(find_departure(pts, 0, len(pts) - 1, airport()))

    def test_references(self):
        path = encode([(0, 0, 50, 9000), (300, 0, 30, 6000), (1200, 0, 0, 0)], 1200)  # par le nord
        rows = [[1200, "AFR1", "", "", "09R", 1, 0, 10 + i, [], [], path] for i in range(25)]
        rows[0][8] = [[-300, 120, 1, 1, 9000, 8000, 0, 0]]  # 2 min d'attente déduites
        out = [[0, "AFR1", "", "", "09R", 1, 0, 12 + i, [], 0, ""] for i in range(25)] + [[0, "AFR2", "", "", "27L", 1, 0, 9, [], 0, ""]]
        self.assertEqual(references(rows, out), {"a": {"09R": [15, 0, 0, 0, 0, 0, 0, 0]}, "d": {"09R": 17}})


class Direct(unittest.TestCase):
    def ac(self, **k):
        return {"lat": 0.0001, "lon": -0.1, "alt_baro": 2000, "track": 90, "rate": -700, **k}

    def test_finale(self):
        self.assertEqual(on_final(self.ac(), airport()), ("09R", 6.0))
        self.assertEqual(on_final(self.ac(lat=0.0034), airport())[0], "09L")
        for k in ({"rate": 1500}, {"track": 270}, {"alt_baro": 9000}, {"lat": 0.05}, {"alt_baro": "ground"}):
            self.assertIsNone(on_final(self.ac(**k), airport()), k)

    def test_debit(self):
        live.quota.clear()
        live.sent.clear()
        try:
            clock = 0.0
            for _ in range(280):  # horloge simulée : aucune fenêtre ne doit dépasser la limite de l'API
                clock += live.delay(clock) + 0.01
                live.sent.append(clock)
            for span, most in ((30, 20), (60, 120), (3600, 300)):
                times = list(live.sent)
                self.assertLess(max(sum(t <= u < t + span for u in times) for t in times), most)
            with self.assertRaises(live.Quota):  # limite horaire : on s'arrête sans interroger l'API
                live.delay(clock)
            # Un premier refus fait attendre, le second arrête le relevé.
            self.assertAlmostEqual(live.pause({"Retry-After": "12"}), 12.5, delta=0.6)
            self.assertIsNone(live.pause({"Retry-After": "12"}))
            with self.assertRaises(live.Quota):
                live.book()
        finally:
            live.quota.clear()
            live.sent.clear()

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
        path = arrival_path(pts, airport(), None, 1500, 0, 60)
        self.assertTrue(-60 < path[0][1] < -55)   # commence à l'entrée dans les 60 NM
        self.assertEqual(path[-1][0], 1500)
        # Une attente plus lointaine que 60 NM reste visible.
        self.assertLess(arrival_path(pts, airport(), 150, 1500, 0, 60)[0][1], -78)

    def test_compression(self):
        pts = fly([(120, 0, 0)] + LAP * 2 + [(300, 0, -10)])
        path = arrival_path(pts, airport(), None, pts[-1][0], 0, 80)
        short = simplify(path)
        self.assertLess(len(short), len(path) / 2)
        for t, x, y, h in path:  # position rejouée au même instant
            i = max(k for k, p in enumerate(short) if p[0] <= t)
            a, b = short[i], short[min(i + 1, len(short) - 1)]
            k = (t - a[0]) / (b[0] - a[0]) if b[0] > a[0] else 0
            self.assertLess(abs(a[1] + k * (b[1] - a[1]) - x) + abs(a[2] + k * (b[2] - a[2]) - y), 0.13)
        self.assertEqual(decode(encode(short, 5000), 5000),
                         [(round((p[0] - 5000) / 2) * 2 + 5000, round(p[1] * 50), round(p[2] * 50), round(p[3] / 50))
                          for p in short])

    def test_allegement_garde_l_attente(self):
        pts = fly([(300, 0, 0)] + LAP * 3 + [(300, 0, 0)])
        light = thin(pts)
        self.assertLess(len(light), len(pts) * 0.7)
        full, = find_holds(pts, 0, len(pts) - 1, airport())
        h, = find_holds(light, 0, len(light) - 1, airport())
        self.assertAlmostEqual(h["min"], full["min"], delta=1)


def decode(s, base):
    out, p, i = [], [0, 0, 0, 0], 0
    while i < len(s):
        for k in range(4):
            r = b = 0
            while True:
                c = (92 if s[i] == " " else ord(s[i])) - 63
                i += 1
                r |= (c & 31) << b
                b += 5
                if c < 32:
                    break
            p[k] += ~(r >> 1) if r & 1 else r >> 1
        out.append((base + p[0] * 2, *p[1:]))
    return out


class Deroutements(unittest.TestCase):
    POS = {"DEP": (0, 0), "BUT": (0, 10), "ALT": (0, 10.8), "VILLE": (0, 15), "LOIN": (0, 60)}

    def vols(self, *extra):
        usual = [["a%d" % d, "AFR1", "DEP", "BUT", d * 86400, d * 86400 + 5000, None] for d in range(4)]
        return usual + list(extra)

    def test_deroutement(self):
        v = ["x", "AFR1", "DEP", "ALT", 5 * 86400, 5 * 86400 + 5000, None]
        hop = ["x", "AFR1", "ALT", "BUT", 5 * 86400 + 9000, 5 * 86400 + 12000, None]
        # Terrain tout proche et avion plus revu : trace peut-être perdue en approche, rien n'est affirmé.
        self.assertEqual(dict(find(self.vols(v), self.POS, {"BUT"})), {})
        back = ["x", "AFR1", "DEP", "DEP", 5 * 86400, 5 * 86400 + 5000, None]
        self.assertEqual([(f[3], f[7]) for f in find(self.vols(back), self.POS, {"BUT"})["BUT"]], [("DEP", False)])
        self.assertEqual([(f[3], f[7]) for f in find(self.vols(v, hop), self.POS, {"BUT"})["BUT"]], [("ALT", True)])

    def test_prudence(self):
        far = ["x", "AFR1", "DEP", "LOIN", 5 * 86400, 5 * 86400 + 5000, None]     # indicatif réutilisé
        leg = ["x", "AFR1", "AUTRE", "ALT", 5 * 86400, 5 * 86400 + 5000, None]    # autre étape
        self.assertEqual(dict(find(self.vols(far, leg), self.POS, {"BUT"})), {})
        other = ["x", "AFR1", "DEP", "VILLE", 5 * 86400 + 4000, 5 * 86400 + 9000, None]  # autre ville, sans détour
        cut = ["x", "AFR1", "DEP", "ALT", 5 * 86400 + 80000, 6 * 86400 - 5, None]    # fichier coupé à minuit
        self.assertEqual(dict(find(self.vols(other, cut), self.POS, {"BUT"})), {})
        # Nouveau programme : le même vol se pose deux jours de suite sur l'autre aéroport de la ville.
        twice = [["y%d" % d, "AFR1", "DEP", "ALT", d * 86400 + 4000, d * 86400 + 9000, None] for d in (6, 7)]
        after = [["y%d" % d, "AFR9", "ALT", "DEP", d * 86400 + 14000, d * 86400 + 19000, None] for d in (6, 7)]
        self.assertEqual(dict(find(self.vols(*self.vols(), *twice, *after), self.POS, {"BUT"})), {})
        two = [["a", "BAW2", "DEP", x, d * 86400, d * 86400 + 5, None] for d, x in enumerate(("BUT", "BUT", "ALT"))]
        self.assertEqual(dict(find(two, self.POS, {"BUT"})), {})                  # trop peu de recul


@unittest.skipIf(rain.np is None, "numpy et Pillow absents")
class Pluie(unittest.TestCase):
    def test_images(self):
        a = rain.np.array([[0] * 50, [3] * 49 + [1]], dtype=rain.np.uint8)
        txt = rain.rle(a)
        flat = [int(txt[i]) for i in range(0, len(txt), 2) for _ in range(ord(txt[i + 1]) - 48)]
        self.assertEqual(flat, a.ravel().tolist())

    def test_projection_opera(self):
        # Coins donnés dans les fichiers du composite européen.
        for lat, lon, x, y in ((31.7462153182675, -10.4345768386404, 0, -4400000),
                               (67.6210371071631, 57.8119647501499, 3800000, 0)):
            got = rain.laea(rain.np.float64(lat), rain.np.float64(lon))
            self.assertAlmostEqual(got[0], x, delta=5)
            self.assertAlmostEqual(got[1], y, delta=5)

    def test_palette_radar(self):
        # Du plus faible au plus fort : beige, bleu clair, bleu nuit, jaune, orange, rouge, blanc.
        colors = [(142, 133, 111, 94), (136, 221, 238, 255), (0, 163, 224, 255), (0, 85, 136, 255), (0, 71, 104, 255),
                  (255, 210, 0, 255), (255, 170, 0, 255), (255, 68, 0, 255), (193, 0, 0, 255), (255, 255, 255, 255)]
        got = rain.blue_levels(rain.np.array([colors], dtype=rain.np.int32))[0].tolist()
        self.assertEqual(got, [0, 0, 1, 2, 3, 3, 4, 5, 6, 6])


@unittest.skipIf(lightning.np is None, "numpy ou h5py absents")
class Eclairs(unittest.TestCase):
    def test_codage(self):
        # Deux éclairs de la même case et du même pas n'en font qu'un ; un éclair lointain est écarté.
        a = lightning.np.array([[1000, 0.1, 0.1], [1005, 0.1, 0.1], [1300, -0.5, 1.0], [1300, 9, 9]])
        s, p, out, i = lightning.encode(a, airport(), 1000), [0, 0, 0], [], 0
        while i < len(s):
            for k in range(3):
                r = b = 0
                while True:
                    c = (92 if s[i] == " " else ord(s[i])) - 63
                    i += 1
                    r |= (c & 31) << b
                    b += 5
                    if c < 32:
                        break
                p[k] += ~(r >> 1) if r & 1 else r >> 1
            out.append(tuple(p))
        self.assertEqual(out, [(0, 3, 3), (2, 30, -15)])


class Secours(unittest.TestCase):
    def parts(self, sizes):
        class R:
            def __init__(self, n): self.headers = {"Content-Length": n}
            def close(self): pass

        def fake(url):
            pod = "prod" if "prod-0" in url else "staging"
            if url.endswith(".aa"):
                return sizes.get(pod) and R(sizes[pod])
        with mock.patch.object(ingest, "_open", fake):
            got = ingest.find_parts(date(2026, 12, 18))
        return got and ("prod" if "prod-0" in got[0] else "staging")

    def test_choix_de_l_archive(self):
        self.assertEqual(self.parts({"prod": 350, "staging": 360}), "prod")
        self.assertEqual(self.parts({"prod": 200, "staging": 360}), "staging")
        self.assertEqual(self.parts({"staging": 360}), "staging")
        self.assertIsNone(self.parts({}))

    def test_journee_maigre(self):
        days = [date(2026, 12, d) for d in range(1, 6)]
        t0 = calendar.timegm(days[0].timetuple())
        rows = [[t0 + k * 86400 + i * 60] for k, n in enumerate((100, 98, 40, 102, 100)) for i in range(n)]
        self.assertEqual(thin_days(rows, days), [[t0 + 2 * 86400, 40, 100]])


class Archive(unittest.TestCase):
    def test_avion_illisible(self):
        with mock.patch.object(ingest, "_ex", mock.Mock(day=lambda doc, start: ([], None, None, [1], []))):
            good = b'{"icao":"abc123","timestamp":0,"trace":[[1,2,3,4,5,6,0,0,{"flight":"AFR1"}]]}'
            rows, broken = ingest._work([("a", b"\x1f\x8b" + b"x" * 40), ("b", good[:-3]), ("c", good)], {"XXX"}, 0)
        self.assertEqual(([r[0] for r in rows], broken), (["c"], 2))


class Meteo(unittest.TestCase):
    def test_serie_taf(self):
        with tempfile.TemporaryDirectory() as d:
            w = Weather(Path(d))
            w._get = lambda *a, **k: [{"icaoId": "TEST", "issueTime": "1970-01-01T00:10:00.000Z", "rawTAF": "TAF 1"}]
            w.prepare_series(["TEST"], [date(1970, 1, 1)])
            self.assertEqual(w.series["TEST"], [(600, "TAF 1")])


if __name__ == "__main__":
    unittest.main()
