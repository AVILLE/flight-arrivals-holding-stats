import unittest

from prepavol.plans import plan


def way(tags, pts):
    return {"type": "way", "tags": tags, "geometry": [{"lat": a, "lon": o} for a, o in pts]}


class Plans(unittest.TestCase):
    def test_plan(self):
        half = [{"role": "outer", "geometry": [{"lat": a, "lon": o} for a, o in p]} for p in (((0, 0), (0, 1), (1, 1)), ((0, 0), (1, 0), (1, 1)))]
        x = plan({"elements": [
            way({"aeroway": "taxiway", "ref": "A"}, [(0, 0), (0, 1)]),
            way({"aeroway": "parking_position", "ref": "12"}, [(0, 0), (0, 1), (0, 2)]),
            {"type": "node", "tags": {"aeroway": "gate", "ref": "B4"}, "lat": 1, "lon": 2},
            {"type": "relation", "tags": {"aeroway": "apron"}, "members": half}]})
        self.assertEqual(x["t"], [["A", [[0, 0], [0, 1]]]])
        self.assertEqual((x["p"], x["g"]), ([["12", [[0, 0], [0, 1], [0, 2]]]], [["B4", 1, 2]]))
        self.assertEqual(x["a"], [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]])
