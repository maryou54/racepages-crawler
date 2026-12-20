"""Offline tests for robots.txt handling (RFC 9309 2.3.1), TLS retry and deferred tasks.

Run from the repository root:  python3 -m unittest discover -s crawler/_shared/tests -v
No network access and no platform API calls.
"""
import ssl
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import event_worker_common as common  # noqa: E402
from event_worker_common import PlatformClient, RobotsUnreachable, Settings, robots_allows, run_worker  # noqa: E402

BASE = "https://example.test"
TARGET = BASE + "/events/"
REQUEST = "event_worker_common.HttpClient.request"


def settings() -> Settings:
    return Settings("test", "Test", "TEST", retry_limit=0)


def cert_error(text="certificate has expired"):
    return urllib.error.URLError(ssl.SSLCertVerificationError(1, f"[SSL: CERTIFICATE_VERIFY_FAILED] {text}"))


class RobotsStatusMatrixTests(unittest.TestCase):
    def check(self, status, body=""):
        s = settings()
        with patch(REQUEST, return_value=(status, body, {})):
            allowed, delay, reason = robots_allows(s, BASE, TARGET)
        return allowed, s.robots_unreachable, reason

    def test_unavailable_robots_allows_crawling(self):
        # 2.3.1.3: the site publishes no rules. Includes 401/403 on robots.txt itself.
        for status in (400, 401, 403, 404, 410, 429, 451):
            allowed, unreachable, reason = self.check(status)
            self.assertTrue(allowed, status)
            self.assertFalse(unreachable, status)
            self.assertIn(f"HTTP {status}", reason)

    def test_unreachable_statuses_block_and_flag(self):
        # 2.3.1.4: rules unknown, so nothing may be fetched.
        for status in (500, 502, 503, 504, 301, 304):
            allowed, unreachable, reason = self.check(status)
            self.assertFalse(allowed, status)
            self.assertTrue(unreachable, status)
            self.assertTrue(reason.startswith("robots unavailable"), status)

    def test_explicit_disallow_is_honoured_and_not_flagged(self):
        allowed, unreachable, _ = self.check(200, "User-agent: *\nDisallow: /events/\n")
        self.assertFalse(allowed)
        self.assertFalse(unreachable)

    def test_allow_and_crawl_delay(self):
        s = settings()
        with patch(REQUEST, return_value=(200, "User-agent: *\nCrawl-delay: 4\nAllow: /\n", {})):
            allowed, delay, reason = robots_allows(s, BASE, TARGET)
        self.assertTrue(allowed)
        self.assertEqual(delay, 4.0)
        self.assertEqual(reason, "robots checked")

    def test_empty_file_allows(self):
        allowed, unreachable, _ = self.check(200, "")
        self.assertTrue(allowed)
        self.assertFalse(unreachable)

    def test_timeout_blocks_and_flags(self):
        s = settings()
        with patch(REQUEST, side_effect=RuntimeError("HTTP request failed: timed out")):
            allowed, _, reason = robots_allows(s, BASE, TARGET)
        self.assertFalse(allowed)
        self.assertTrue(s.robots_unreachable)
        self.assertTrue(reason.startswith("robots unavailable"))

    def test_flag_resets_on_next_check(self):
        s = settings()
        with patch(REQUEST, return_value=(503, "", {})):
            robots_allows(s, BASE, TARGET)
        self.assertTrue(s.robots_unreachable)
        with patch(REQUEST, return_value=(404, "", {})):
            robots_allows(s, BASE, TARGET)
        self.assertFalse(s.robots_unreachable)

    def test_tls_failure_blocks_and_flags_with_verification_on(self):
        s = settings()
        with patch("urllib.request.urlopen", side_effect=cert_error()) as urlopen, patch("time.sleep"):
            allowed, _, reason = robots_allows(s, BASE, TARGET)
        self.assertFalse(allowed)
        self.assertTrue(s.robots_unreachable)
        self.assertIn("certificate has expired", reason)
        for call in urlopen.call_args_list:
            ctx = call.kwargs.get("context")
            if ctx is not None:
                self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(ctx.check_hostname)

    def test_no_verification_bypass_in_source(self):
        source = Path(common.__file__).read_text(encoding="utf-8")
        for needle in ("_create_unverified_context", "CERT_NONE", "check_hostname = False", "verify=False"):
            self.assertNotIn(needle, source)


class CertifiFallbackTests(unittest.TestCase):
    def ok(self, body=b"User-agent: *\nAllow: /\n"):
        resp = MagicMock()
        resp.__enter__.return_value = resp
        resp.status = 200
        resp.read.return_value = body
        resp.headers.items.return_value = []
        return resp

    def test_certifi_bundle_rescues_stale_system_store(self):
        fake = MagicMock(where=lambda: "/fake/cacert.pem")
        ctx = ssl.create_default_context()
        with patch.dict(sys.modules, {"certifi": fake}), patch.dict("os.environ", {}, clear=True), \
                patch("ssl.create_default_context", return_value=ctx) as make, \
                patch("urllib.request.urlopen", side_effect=[cert_error(), self.ok()]) as urlopen:
            s = settings()
            allowed, _, reason = robots_allows(s, BASE, TARGET)
        self.assertTrue(allowed)
        self.assertEqual(reason, "robots checked")
        self.assertFalse(s.robots_unreachable)
        make.assert_called_once_with(cafile="/fake/cacert.pem")
        self.assertIs(urlopen.call_args_list[1].kwargs["context"], ctx)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_certifi_also_rejects_so_robots_unreachable(self):
        fake = MagicMock(where=lambda: "/fake/cacert.pem")
        with patch.dict(sys.modules, {"certifi": fake}), patch.dict("os.environ", {}, clear=True), \
                patch("ssl.create_default_context", return_value=ssl.create_default_context()), \
                patch("urllib.request.urlopen", side_effect=cert_error()) as urlopen, patch("time.sleep"):
            s = settings()
            allowed, _, _ = robots_allows(s, BASE, TARGET)
        self.assertFalse(allowed)
        self.assertTrue(s.robots_unreachable)
        self.assertEqual(urlopen.call_count, 2)

    def test_operator_ca_settings_are_respected(self):
        with patch.dict("os.environ", {"SSL_CERT_FILE": "/corp/ca.pem"}), \
                patch("urllib.request.urlopen", side_effect=cert_error()) as urlopen:
            s = settings()
            allowed, _, _ = robots_allows(s, BASE, TARGET)
        self.assertFalse(allowed)
        self.assertEqual(urlopen.call_count, 1)

    def test_no_certifi_installed_behaves_as_before(self):
        with patch.dict(sys.modules, {"certifi": None}), patch.dict("os.environ", {}, clear=True), \
                patch("urllib.request.urlopen", side_effect=cert_error()) as urlopen:
            s = settings()
            allowed, _, _ = robots_allows(s, BASE, TARGET)
        self.assertFalse(allowed)
        self.assertEqual(urlopen.call_count, 1)

    def test_non_certificate_errors_do_not_trigger_fallback(self):
        err = urllib.error.URLError(ConnectionRefusedError("refused"))
        with patch("urllib.request.urlopen", side_effect=err) as urlopen:
            allowed, _, _ = robots_allows(settings(), BASE, TARGET)
        self.assertFalse(allowed)
        self.assertEqual(urlopen.call_count, 1)

    def test_posts_never_use_fallback(self):
        with patch("urllib.request.urlopen", side_effect=cert_error()) as urlopen:
            with self.assertRaises(RuntimeError):
                common.HttpClient(settings()).request(BASE + "/api", method="POST", data=b"{}")
        self.assertEqual(urlopen.call_count, 1)


class TaskStatusTests(unittest.TestCase):
    def run_with(self, crawl_func):
        calls = []

        def post(path, payload):
            calls.append((path, payload))
            if path.endswith("/claim"):
                return {"data": {"task": {"id": 1}}}
            if path.endswith("/push"):
                return {"data": {"created_count": 1}}
            return {}

        with patch.object(PlatformClient, "post", side_effect=post):
            code = run_worker(settings(), crawl_func)
        finish = [p for path, p in calls if path.endswith("/finish")][-1]
        return code, finish

    def test_robots_unreachable_is_skipped_not_failed(self):
        def crawl(s, log):
            raise RobotsUnreachable("SOURCE_ROBOTS_UNREACHABLE: robots unavailable: HTTP 503")

        code, finish = self.run_with(crawl)
        self.assertEqual(code, 0)
        self.assertEqual(finish["status"], "skipped")
        self.assertFalse(finish["success"])
        self.assertTrue(finish["message"].startswith("DEFERRED_ROBOTS_UNREACHABLE"))
        self.assertEqual(finish["failed_count"], 0)

    def test_robots_unreachable_is_still_a_runtime_error(self):
        # Existing dry-run handlers catch RuntimeError; they must keep catching this.
        self.assertTrue(issubclass(RobotsUnreachable, RuntimeError))

    def test_explicit_disallow_still_fails(self):
        def crawl(s, log):
            raise RuntimeError("SOURCE_ROBOTS_UNVERIFIED_OR_DISALLOWED: robots checked")

        code, finish = self.run_with(crawl)
        self.assertEqual(code, 1)
        self.assertNotIn("status", finish)
        self.assertTrue(finish["message"].startswith("FAILED_UNEXPECTED"))

    def test_plain_runtime_error_mentioning_robots_is_not_deferred(self):
        # Crawlers that have not opted in keep their old behaviour (a failed task).
        def crawl(s, log):
            s.robots_unreachable = True
            raise RuntimeError("BLOCKED_ROBOTS: robots.txt disallows or could not confirm")

        code, finish = self.run_with(crawl)
        self.assertEqual(code, 1)
        self.assertTrue(finish["message"].startswith("FAILED_UNEXPECTED"))

    def test_access_denied_on_pages_fails(self):
        def crawl(s, log):
            raise RuntimeError("SOURCE_ACCESS_DENIED_OR_UNAVAILABLE: HTTP 403")

        code, finish = self.run_with(crawl)
        self.assertEqual(code, 1)
        self.assertTrue(finish["message"].startswith("FAILED_UNEXPECTED"))

    def test_successful_run_unchanged(self):
        code, finish = self.run_with(lambda *_: [{"source_id": "test"}])
        self.assertEqual(code, 0)
        self.assertTrue(finish["success"])
        self.assertTrue(finish["message"].startswith("SUCCESS"))


class Rfc9309MatchingTests(unittest.TestCase):
    """Same answers on every Python version (urllib.robotparser before 3.13 gets these wrong)."""
    UA = "RaceCrawler/1.0 (+contact@example.com)"

    def allowed(self, text, path):
        return common.robots_rules_allow(text, self.UA, BASE + path)

    def test_longest_match_wins(self):
        self.assertFalse(self.allowed("User-agent: *\nAllow: /\nDisallow: /api/\n", "/api/x"))
        self.assertTrue(self.allowed("User-agent: *\nAllow: /\nDisallow: /api/\n", "/races/a"))
        self.assertTrue(self.allowed("User-agent: *\nDisallow: /\nAllow: /events\n", "/events/a"))
        self.assertFalse(self.allowed("User-agent: *\nDisallow: /\nAllow: /events\n", "/about"))

    def test_equal_length_allow_wins(self):
        self.assertTrue(self.allowed("User-agent: *\nDisallow: /events\nAllow: /events\n", "/events"))

    def test_wildcards(self):
        rules = "User-agent: *\nDisallow: /*.pdf$\nDisallow: /private*/x\n"
        self.assertFalse(self.allowed(rules, "/a/b.pdf"))
        self.assertTrue(self.allowed(rules, "/a/b.pdf?x=1"))
        self.assertFalse(self.allowed(rules, "/private-area/x"))

    def test_user_agent_groups(self):
        rules = "User-agent: RACECRAWLER\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
        self.assertFalse(self.allowed(rules, "/a"))  # case-insensitive, own group beats *
        merged = "User-agent: *\nDisallow: /a\n\nUser-agent: *\nDisallow: /b\n"
        self.assertFalse(self.allowed(merged, "/b"))
        other = "User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
        self.assertTrue(self.allowed(other, "/a"))  # another bot's block does not apply to us

    def test_shared_group_lines_and_comments(self):
        rules = "User-agent: GPTBot\nUser-agent: *  # everyone\nDisallow: /x\nSitemap: https://e.test/s.xml\n"
        self.assertFalse(self.allowed(rules, "/x/1"))
        self.assertTrue(self.allowed(rules, "/y"))

    def test_empty_disallow_and_empty_file(self):
        self.assertTrue(self.allowed("User-agent: *\nDisallow:\n", "/anything"))
        self.assertTrue(self.allowed("", "/anything"))
        self.assertTrue(self.allowed("User-agent: *\nDisallow: /\n", "/robots.txt"))

    def test_query_and_percent_encoding(self):
        rules = "User-agent: *\nDisallow: /search?q=\nDisallow: /caf%C3%A9\n"
        self.assertFalse(self.allowed(rules, "/search?q=run"))
        self.assertTrue(self.allowed(rules, "/search"))
        self.assertFalse(self.allowed(rules, "/caf%C3%A9/menu"))

    def test_robots_allows_uses_rfc_matching(self):
        s = settings()
        with patch(REQUEST, return_value=(200, "User-agent: *\nAllow: /\nDisallow: /events/\n", {})):
            self.assertFalse(robots_allows(s, BASE, TARGET)[0])


if __name__ == "__main__":
    unittest.main()
