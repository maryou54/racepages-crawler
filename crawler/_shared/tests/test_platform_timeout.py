"""Platform calls use the platform timeout; page fetches keep the page timeout. Offline."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_worker_common import HttpClient, PlatformClient, Settings  # noqa: E402


class PlatformTimeoutTests(unittest.TestCase):
    def test_platform_calls_wait_the_platform_timeout(self):
        s = Settings("test", "Test", "TEST", timeout=30, platform_timeout=120, retry_limit=0, platform_base_url="https://platform.test")
        seen = []

        def fake_urlopen(req, timeout=None, **kwargs):
            seen.append(timeout)
            raise OSError("stop here")

        with patch("event_worker_common.urllib.request.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(Exception):
                PlatformClient(s).post("/api/x", {})
            with self.assertRaises(Exception):
                HttpClient(s).request("https://site.test/")
        self.assertEqual(seen[0], 120)
        self.assertEqual(seen[-1], 30)
        self.assertEqual(s.timeout, 30)  # the crawler's own settings are not changed

    def test_never_shorter_than_the_page_timeout(self):
        s = Settings("test", "Test", "TEST", timeout=60, platform_timeout=20)
        self.assertEqual(PlatformClient(s).http.settings.timeout, 60)


if __name__ == "__main__":
    unittest.main()
