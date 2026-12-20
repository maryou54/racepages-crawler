"""Race pages: a race that lists its distances has the type the team's rule gives (Dec 4, 2026).

The rule, the same as MarathonMitra's and India Running's: triathlon or cycling by name; longest distance over 42.5 km
or "ultra" in the name: ultra; "trail" in the name: trail; 42.0-42.5 km: marathon; 21.0-21.2 km: half marathon;
shorter: other. Races without distances are typed by hand and not checked here.
"""
import json
import re
import unittest
from pathlib import Path

LIST = Path(__file__).resolve().parents[1] / "races.json"
MULTISPORT = re.compile(r"\b(?:tri|du|aqua)athlon\b|\bironman\b", re.I)
CYCLING = re.compile(r"\b(?:bi)?cycl(?:e|es|ing|ist|ists|othon|athon)\b|\bbike\b|\bbrevet\b|\bgran ?fondo\b|"
                     r"\bvelo(?:thon)?\b", re.I)


def rule(name, distances):
    low = name.casefold()
    if MULTISPORT.search(low):
        return "triathlon"
    if CYCLING.search(low):
        return "cycling"
    longest = max((float(d.split()[0]) for d in distances), default=0.0)
    if longest > 42.5 or "ultra" in low:
        return "ultra"
    if "trail" in low:
        return "trail"
    if 42.0 <= longest <= 42.5:
        return "marathon"
    if 21.0 <= longest <= 21.2:
        return "half_marathon"
    return "other"


class RaceTypeTests(unittest.TestCase):
    def setUp(self):
        self.races = json.loads(LIST.read_text(encoding="utf-8"))["races"]

    def test_distances_are_written_the_same_way(self):
        for r in self.races:
            for d in r.get("distances", []):
                self.assertRegex(d, r"^\d+(\.\d+)? km$", r["id"])

    def test_type_follows_the_longest_distance(self):
        for r in self.races:
            if r.get("distances"):
                self.assertEqual(r["event_type"], rule(r["name"], r["distances"]), r["id"])

    def test_distances_from_is_an_address(self):
        for r in self.races:
            if "distances_from" in r:
                self.assertTrue(r.get("distances"), r["id"])
                self.assertRegex(r["distances_from"], r"^https://", r["id"])

    def test_examples(self):
        self.assertEqual(rule("Auroville Marathon 2027", ["10 km", "21.0975 km", "42.195 km"]), "marathon")
        self.assertEqual(rule("GTECH Marathon 2027", ["5 km", "10 km", "21.0975 km"]), "half_marathon")
        self.assertEqual(rule("Pinkathon Mumbai 2026", ["3 km", "5 km", "10 km", "50 km", "75 km", "100 km"]), "ultra")
        self.assertEqual(rule("Powai Run 2027", ["4 km", "10 km"]), "other")


if __name__ == "__main__":
    unittest.main()
