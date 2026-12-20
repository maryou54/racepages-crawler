"""Race pages never uses a site that refused us or whose terms ban crawling (Dec 5, 2026)."""
import json
import unittest
from pathlib import Path
from urllib.parse import urlparse

LIST = Path(__file__).resolve().parents[1] / "races.json"
BLOCKED = {'devilscircuit.com': 'Devils Circuit (Spectacom): terms ban crawling', 'theyoddharace.com': 'The Yoddha Race (Spectacom): terms ban crawling without written consent', 'zenmountain.in': 'Zen Mountain: terms forbid using site content', 'fatmarathoner.com': 'FatMarathoner: not for commercial use', 'strive-endurance.com': 'Strive: terms ban automated tools'}


def host(url):
    h = urlparse(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


class BlockedSitesTests(unittest.TestCase):
    def test_no_race_uses_a_blocked_site(self):
        for r in json.loads(LIST.read_text(encoding="utf-8"))["races"]:
            for key in ("url", "official_url", "distances_from"):
                if r.get(key):
                    h = host(r[key])
                    self.assertFalse(any(h == b or h.endswith("." + b) for b in BLOCKED),
                                     f"{r['id']}: {r[key]} ({BLOCKED.get(h, 'blocked')})")

    def test_no_spectacom_race(self):
        for r in json.loads(LIST.read_text(encoding="utf-8"))["races"]:
            self.assertNotIn("spectacom", json.dumps(r).lower(), r["id"])


if __name__ == "__main__":
    unittest.main()
