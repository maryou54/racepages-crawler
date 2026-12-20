#!/usr/bin/env python3
"""Shared helpers for the race crawlers.

The helpers intentionally use Python stdlib only so dry-runs work before a
per-crawler virtualenv is created. Individual crawlers may still declare extra
requirements, but the platform/task/push path stays lightweight.
"""
from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import hashlib
import html
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib import robotparser

EVENT_TYPES = {"marathon", "half_marathon", "trail", "ultra", "triathlon", "cycling", "other"}
IMAGE_MIME_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
COUNTRY_ALIASES = {
    "USA": "US", "UNITED STATES": "US", "UNITED STATES OF AMERICA": "US", "UK": "GB", "UNITED KINGDOM": "GB",
    "AUS": "AU", "AUSTRALIA": "AU", "NZL": "NZ", "NEW ZEALAND": "NZ", "JPN": "JP", "JAPAN": "JP",
    "CHN": "CN", "CHINA": "CN", "HKG": "HK", "HONG KONG": "HK", "TPE": "TW", "TAIWAN": "TW",
    "KOR": "KR", "KOREA": "KR", "SOUTH KOREA": "KR", "GBR": "GB", "CAN": "CA", "CANADA": "CA",
    "FRA": "FR", "FRANCE": "FR", "GER": "DE", "DEU": "DE", "GERMANY": "DE", "ITA": "IT", "ITALY": "IT",
    "ESP": "ES", "SPAIN": "ES", "POR": "PT", "PORTUGAL": "PT", "NED": "NL", "NETHERLANDS": "NL",
    "BEL": "BE", "SUI": "CH", "SWITZERLAND": "CH", "AUT": "AT", "AUSTRIA": "AT", "SWE": "SE", "SWEDEN": "SE",
    "NOR": "NO", "NORWAY": "NO", "DEN": "DK", "DNK": "DK", "DENMARK": "DK", "FIN": "FI", "FINLAND": "FI",
    "POL": "PL", "POLAND": "PL", "CZE": "CZ", "CZECHIA": "CZ", "CZECH REPUBLIC": "CZ", "BRA": "BR", "BRAZIL": "BR",
    "ARG": "AR", "ARGENTINA": "AR", "MEX": "MX", "MEXICO": "MX", "RSA": "ZA", "SOUTH AFRICA": "ZA",
    "IND": "IN", "INDIA": "IN", "THA": "TH", "THAILAND": "TH", "SGP": "SG", "SINGAPORE": "SG",
    "MAS": "MY", "MYS": "MY", "MALAYSIA": "MY", "INA": "ID", "IDN": "ID", "INDONESIA": "ID",
    "PHI": "PH", "PHL": "PH", "PHILIPPINES": "PH", "UAE": "AE", "ARE": "AE", "UAE": "AE",
}


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def env_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def load_dotenv(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def merged_env(worker_file: str) -> dict[str, str]:
    worker_path = Path(worker_file)
    values = load_dotenv(worker_path.with_name(".env.preset"))
    values.update(load_dotenv(worker_path.with_name(".env")))
    for key, value in values.items():
        os.environ.setdefault(key, value)
    return {**values, **os.environ}


def country_code(value: Any) -> str:
    text = clean_text(value).strip()
    if not text:
        return ""
    if re.fullmatch(r"[A-Za-z]{2}", text):
        return text.upper()
    key = re.sub(r"\s+", " ", text.upper())
    if key in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[key]
    try:
        import pycountry  # type: ignore
        return pycountry.countries.lookup(text).alpha_2
    except Exception:
        return ""


def parse_date(value: Any) -> str:
    text = clean_text(value)
    if not text:
        return ""
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        return "-".join(match.groups())
    text = re.sub(r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun),?\s+", "", text, flags=re.I)
    text = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", text, flags=re.I)
    for pattern in ["%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"]:
        try:
            return dt.datetime.strptime(text[:40], pattern).date().isoformat()
        except ValueError:
            pass
    return ""


def date_in_range(value: str, date_from: str = "", date_to: str = "") -> bool:
    if not value:
        return False
    if date_from and value < date_from:
        return False
    if date_to and value > date_to:
        return False
    return True


def today() -> str:
    return dt.date.today().isoformat()


def date_shift(days: int) -> str:
    return (dt.date.today() + dt.timedelta(days=days)).isoformat()


def stable_id(source_key: str, *parts: Any) -> str:
    raw = "|".join(clean_text(part) for part in parts if clean_text(part))
    if not raw:
        raw = hashlib.sha1(str(parts).encode("utf-8")).hexdigest()[:16]
    token = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw).strip("-").lower()
    if len(token) > 80:
        token = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:22]
    return f"{source_key}-{token}"[:100]


def event_source_name(source_key: str, default: str) -> str:
    explicit = os.environ.get("CRAWLER_EVENT_SOURCE_NAME", "").strip()
    if explicit:
        return explicit[:120]
    if os.environ.get("CRAWLER_IMPORT_ORIGIN", "").strip() == "crawler_auto":
        return f"crawler_auto:{source_key}"[:120]
    return default[:120]


def event_type_from_text(text: str) -> str:
    low = text.lower()
    if "triathlon" in low or "duathlon" in low or "aquathlon" in low:
        return "triathlon"
    if "cycling" in low or "bike" in low or "cycle" in low or "gran fondo" in low:
        return "cycling"
    if "ultra" in low or re.search(r"\b(50|100)\s*(k|km|mile|mi)\b", low):
        return "ultra"
    if "trail" in low or "mountain" in low or "fell" in low:
        return "trail"
    if "half marathon" in low or "21.1" in low or "13.1" in low:
        return "half_marathon"
    if "marathon" in low or "road running" in low or "road race" in low:
        return "marathon"
    return "other"


def course_type_from_text(text: str) -> str:
    low = text.lower()
    if "trail" in low:
        return "trail"
    if "mountain" in low:
        return "mountain"
    if "road" in low or "marathon" in low:
        return "road"
    if "triathlon" in low or "duathlon" in low:
        return "mixed"
    return "unknown"


def registration_status_from_text(text: str) -> str:
    low = text.lower()
    if re.search(r"registration (open|now open)|register now|sign up|entry open", low):
        return "open"
    if re.search(r"registration closed|sold out|entries closed|closed", low):
        return "closed"
    return "unknown"


@dataclass
class Settings:
    source_key: str
    source_name: str
    env_prefix: str
    platform_base_url: str = ""
    platform_api_token: str = ""
    timeout: int = 30
    platform_timeout: int = 120
    retry_limit: int = 2
    push_batch_size: int = 8
    include_past: bool = False
    max_events_per_run: int = 25
    require_confirmation: bool = False
    user_agent: str = "RaceCrawler/1.0 (+contact@example.com)"
    max_pages: int = 1
    start_page: int = 1
    mode: str = "latest"
    date_from: str = ""
    date_to: str = ""
    sleep_seconds: float = 2.0
    api_key: str = ""
    access_token: str = ""
    localize_images: bool = False
    image_limit_per_event: int = 3
    image_sleep_seconds: float = 1.0
    max_image_bytes: int = 8_388_608
    # Set by robots_allows() when robots.txt could not be fetched at all (RFC 9309 2.3.1.4).
    robots_unreachable: bool = False


def load_settings(worker_file: str, source_key: str, source_name: str, env_prefix: str) -> Settings:
    env = merged_env(worker_file)
    mode = env.get(f"{env_prefix}_MODE", env.get("CRAWLER_MODE", "latest"))
    include_past = env_bool(env.get(f"{env_prefix}_INCLUDE_PAST", env.get("CRAWLER_INCLUDE_PAST")), mode == "backfill")
    default_from = date_shift(-365 * 5) if include_past else today()
    default_to = date_shift(-1) if include_past else date_shift(365 * 2)
    return Settings(
        source_key=source_key,
        source_name=source_name,
        env_prefix=env_prefix,
        platform_base_url=env.get("PLATFORM_BASE_URL", "").rstrip("/"),
        platform_api_token=env.get("PLATFORM_API_TOKEN", ""),
        timeout=int(env.get("CRAWLER_HTTP_TIMEOUT_SECONDS", "30")),
        platform_timeout=int(env.get("CRAWLER_PLATFORM_TIMEOUT_SECONDS", "120")),
        retry_limit=int(env.get("CRAWLER_RETRY_LIMIT", "2")),
        push_batch_size=max(1, min(30, int(env.get("CRAWLER_PUSH_BATCH_SIZE", "8")))),
        include_past=include_past,
        max_events_per_run=max(1, int(env.get(f"{env_prefix}_MAX_EVENTS_PER_RUN", env.get("CRAWLER_MAX_EVENTS_PER_RUN", "25")))),
        require_confirmation=env_bool(env.get(f"{env_prefix}_REQUIRE_CONFIRMATION"), False),
        user_agent=env.get("CRAWLER_USER_AGENT", "RaceCrawler/1.0 (+contact@example.com)"),
        max_pages=max(1, int(env.get(f"{env_prefix}_MAX_PAGES", env.get("CRAWLER_MAX_PAGES", "1")))),
        start_page=max(1, int(env.get(f"{env_prefix}_START_PAGE", env.get("CRAWLER_START_PAGE", "1")))),
        mode=mode,
        date_from=env.get(f"{env_prefix}_DATE_FROM", env.get("CRAWLER_DATE_FROM", default_from)) or default_from,
        date_to=env.get(f"{env_prefix}_DATE_TO", env.get("CRAWLER_DATE_TO", default_to)) or default_to,
        sleep_seconds=max(0.5, float(env.get(f"{env_prefix}_SLEEP_SECONDS", env.get("CRAWLER_SLEEP_SECONDS", "2.0")))),
        api_key=env.get(f"{env_prefix}_API_KEY", env.get("CRAWLER_SOURCE_API_KEY", "")),
        access_token=env.get(f"{env_prefix}_ACCESS_TOKEN", env.get("CRAWLER_SOURCE_ACCESS_TOKEN", "")),
        localize_images=env_bool(env.get(f"{env_prefix}_LOCALIZE_IMAGES", env.get("CRAWLER_LOCALIZE_IMAGES")), False),
        image_limit_per_event=max(0, min(12, int(env.get(f"{env_prefix}_IMAGE_LIMIT_PER_EVENT", env.get("CRAWLER_IMAGE_LIMIT_PER_EVENT", "3"))))),
        image_sleep_seconds=max(0.0, float(env.get(f"{env_prefix}_IMAGE_SLEEP_SECONDS", env.get("CRAWLER_IMAGE_SLEEP_SECONDS", "1.0")))),
        max_image_bytes=max(262_144, int(env.get(f"{env_prefix}_MAX_IMAGE_BYTES", env.get("CRAWLER_MAX_IMAGE_BYTES", "8388608")))),
    )


class RobotsUnreachable(RuntimeError):
    """robots.txt could not be fetched (429, 5xx, timeout, network or TLS error).

    The rules are unknown, so nothing may be crawled. A worker raises this instead of a
    plain RuntimeError so run_worker() can end the task as "skipped" and let the next
    scheduled run try again, rather than reporting a crash.
    """


def certifi_context() -> ssl.SSLContext | None:
    """A verifying SSL context built from certifi's CA bundle, or None.

    Some machines have an out-of-date system CA store, which makes valid sites fail with
    "certificate has expired". certifi ships Mozilla's current CA list. Certificate and
    hostname verification stay on. Skipped when SSL_CERT_FILE or SSL_CERT_DIR is set.
    """
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return None
    try:
        import certifi
    except ImportError:
        return None
    return ssl.create_default_context(cafile=certifi.where())


class HttpClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _urlopen(self, req: urllib.request.Request):
        try:
            return urllib.request.urlopen(req, timeout=self.settings.timeout)
        except urllib.error.URLError as exc:
            # HTTPError is a URLError too, but its reason is a string, so it is re-raised as is.
            if req.get_method() != "GET" or not isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise
            context = certifi_context()
            if context is None:
                raise
            return urllib.request.urlopen(req, timeout=self.settings.timeout, context=context)

    def request(self, url: str, method: str = "GET", data: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, str, dict[str, str]]:
        req_headers = {"User-Agent": self.settings.user_agent, "Accept": "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
        last: Exception | None = None
        for attempt in range(self.settings.retry_limit + 1):
            try:
                with self._urlopen(req) as response:
                    body = response.read().decode("utf-8", "replace")
                    return int(response.status), body, dict(response.headers.items())
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                if exc.code in {429, 500, 502, 503, 504} and attempt < self.settings.retry_limit:
                    time.sleep(min(5 * (attempt + 1), 30))
                    continue
                return int(exc.code), body, dict(exc.headers.items())
            except Exception as exc:
                last = exc
                if attempt < self.settings.retry_limit:
                    time.sleep(min(4 * (attempt + 1), 20))
                    continue
        raise RuntimeError(f"HTTP request failed for {url}: {last}")

    def request_bytes(self, url: str, headers: dict[str, str] | None = None, max_bytes: int = 8_388_608) -> tuple[int, bytes, dict[str, str]]:
        req_headers = {"User-Agent": self.settings.user_agent, "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, method="GET", headers=req_headers)
        last: Exception | None = None
        for attempt in range(self.settings.retry_limit + 1):
            try:
                with self._urlopen(req) as response:
                    chunks = bytearray()
                    while True:
                        chunk = response.read(65_536)
                        if not chunk:
                            break
                        chunks.extend(chunk)
                        if len(chunks) > max_bytes:
                            raise RuntimeError("image exceeds configured byte limit")
                    return int(response.status), bytes(chunks), dict(response.headers.items())
            except urllib.error.HTTPError as exc:
                if exc.code in {429, 500, 502, 503, 504} and attempt < self.settings.retry_limit:
                    time.sleep(min(5 * (attempt + 1), 30))
                    continue
                body = exc.read().decode("utf-8", "replace")
                raise RuntimeError(f"HTTP {exc.code}: {body[:240]}")
            except Exception as exc:
                last = exc
                if attempt < self.settings.retry_limit:
                    time.sleep(min(4 * (attempt + 1), 20))
                    continue
        raise RuntimeError(f"HTTP image request failed for {url}: {last}")

    def get_json(self, url: str, headers: dict[str, str] | None = None) -> Any:
        status, body, _ = self.request(url, headers=headers)
        if status >= 400:
            raise RuntimeError(f"HTTP {status}: {body[:240]}")
        return json.loads(body)

    def get_text(self, url: str) -> str:
        status, body, _ = self.request(url)
        if status >= 400:
            raise RuntimeError(f"HTTP {status}: {body[:240]}")
        return body


class PlatformClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        # Platform calls wait CRAWLER_PLATFORM_TIMEOUT_SECONDS (the platform sets 120); page fetches keep
        # CRAWLER_HTTP_TIMEOUT_SECONDS (30), so a slow platform no longer cuts a run short.
        self.http = HttpClient(dataclasses.replace(settings, timeout=max(settings.timeout, settings.platform_timeout)))

    def post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.settings.platform_base_url:
            raise RuntimeError("PLATFORM_BASE_URL is required")
        url = self.settings.platform_base_url + path
        headers = {"Content-Type": "application/json"}
        if self.settings.platform_api_token:
            headers["Authorization"] = f"Bearer {self.settings.platform_api_token}"
        status, body, _ = self.http.request(url, "POST", json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers)
        if status >= 400:
            raise RuntimeError(f"platform POST failed {path}: HTTP {status} {body[:300]}")
        return json.loads(body) if body.strip() else {}

    def claim(self) -> dict[str, Any] | None:
        body = self.post("/api/v1/crawler/tasks/claim", {"source": self.settings.source_key})
        for item in [body, body.get("data") if isinstance(body, dict) else None]:
            if isinstance(item, dict) and isinstance(item.get("task"), dict):
                return item["task"]
            if isinstance(item, dict) and (item.get("id") or item.get("task_id")):
                return item
        return None

    def log(self, task_id: Any, message: str) -> None:
        try:
            self.post(f"/api/v1/crawler/tasks/{task_id}/log", {"line": safe_log(message), "message": safe_log(message)})
        except Exception as exc:
            print(f"Task log failed: {exc}")

    def progress(self, task_id: Any, message: str, stats: dict[str, int], stage: str = "scraping") -> None:
        self.post(f"/api/v1/crawler/tasks/{task_id}/progress", {"message": safe_log(message), "stage": stage, **finish_stats(stats)})

    def finish(self, task_id: Any, success: bool, message: str, stats: dict[str, int], status: str = "") -> None:
        payload: dict[str, Any] = {"success": success, "message": safe_log(message), "stats": finish_stats(stats), **finish_stats(stats)}
        if status:
            payload["status"] = status
        self.post(f"/api/v1/crawler/tasks/{task_id}/finish", payload)

    def push_events(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        return self.post("/api/v1/events/push", {"events": events})

    def upload_image(self, source_id: str, image_url: str, filename_token: str | None = None) -> str | None:
        status, content, headers = self.http.request_bytes(image_url, max_bytes=self.settings.max_image_bytes)
        if status >= 400 or not content:
            return None
        lower_headers = {str(key).lower(): value for key, value in headers.items()}
        content_type = clean_text(lower_headers.get("content-type", "")).split(";", 1)[0].lower()
        if content_type not in IMAGE_MIME_TYPES:
            suffix = Path(urllib.parse.urlparse(image_url).path).suffix.lower()
            content_type = {".png": "image/png", ".webp": "image/webp"}.get(suffix, "image/jpeg")
        if content_type not in IMAGE_MIME_TYPES:
            return None
        payload = {
            "source_id": source_id,
            "filename": f"{safe_filename(filename_token or source_id)}{IMAGE_MIME_TYPES[content_type]}",
            "content_type": content_type,
            "content": base64.b64encode(content).decode("ascii"),
        }
        body = self.post("/api/v1/assets/event-image", payload)
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        return clean_text(body.get("url") or data.get("url"))


def task_id(task: dict[str, Any]) -> Any:
    return task.get("id") or task.get("task_id")


def safe_log(message: str) -> str:
    text = str(message)
    text = re.sub(r"(api_key=)[^&\s]+", r"\1[redacted]", text, flags=re.I)
    text = re.sub(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", r"\1[redacted]", text)
    return text[:2000]


def safe_filename(value: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9._-]+", "-", clean_text(value)).strip("-._")
    return (text or "image")[:100]


def finish_stats(stats: dict[str, int]) -> dict[str, int]:
    return {"found_count": int(stats.get("found_count", 0)), "imported_count": int(stats.get("imported_count", 0)), "failed_count": int(stats.get("failed_count", 0))}


def parse_push_result(body: dict[str, Any], batch_size: int) -> tuple[int, int, int, int, str]:
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    created = updated = restored = success = auto = 0
    if items:
        for item in items:
            if not isinstance(item, dict):
                continue
            op = clean_text(item.get("operation") or "updated").lower()
            if op == "created":
                created += 1
            elif op == "restored":
                restored += 1
            else:
                updated += 1
            if isinstance(item.get("auto_publish"), dict) and item["auto_publish"].get("published"):
                auto += 1
            success += 1
    else:
        created = int(data.get("imported_count") or data.get("created_count") or body.get("imported_count") or body.get("success_count") or 0)
        updated = int(data.get("updated_count") or body.get("updated_count") or 0)
        restored = int(data.get("restored_count") or body.get("restored_count") or 0)
        success = created + updated + restored
        auto = int(data.get("auto_published_count") or body.get("auto_published_count") or 0)
    failed = int(data.get("failed_count") or body.get("failed_count") or max(0, batch_size - success))
    errors = data.get("errors") or body.get("errors") or ""
    if failed and not errors:
        errors = data.get("message") or body.get("message") or ""
    if isinstance(errors, list):
        errors = "; ".join(clean_text(x) for x in errors[:5])
    return created + restored, updated, auto, failed, clean_text(errors)[:800]


def _robots_pattern(path: str) -> re.Pattern[str]:
    """RFC 9309 2.2.3: '*' matches any characters, a trailing '$' anchors the end."""
    anchored = path.endswith("$")
    body = re.escape(path[:-1] if anchored else path).replace(r"\*", ".*")
    return re.compile(body + ("$" if anchored else ""))


def robots_rules_allow(robots_text: str, user_agent: str, target_url: str) -> bool:
    """Apply robots.txt rules as RFC 9309 section 2.2 describes, on every Python version.

    urllib.robotparser before Python 3.13 uses the first matching line instead of the longest one,
    ignores '*' and '$', and does not merge groups, so it can allow a disallowed path or the reverse.
    """
    token = re.split(r"[/\s]", user_agent.strip(), maxsplit=1)[0].lower()
    groups: list[tuple[set[str], list[tuple[bool, str]]]] = []
    in_agents = False
    for raw in robots_text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not in_agents:
                groups.append((set(), []))
                in_agents = True
            groups[-1][0].add(value.lower())
        elif key in ("allow", "disallow") and groups:
            in_agents = False
            if value:  # an empty Disallow means "allow everything" and adds no rule
                groups[-1][1].append((key == "allow", value))
        else:
            pass  # Sitemap, Crawl-delay and unknown lines neither start nor end a group
    rules = [r for agents, rs in groups if token in agents for r in rs]
    if not any(token in agents for agents, _ in groups):
        rules = [r for agents, rs in groups if "*" in agents for r in rs]
    parts = urllib.parse.urlsplit(target_url)
    path = urllib.parse.unquote(parts.path or "/") + ("?" + urllib.parse.unquote(parts.query) if parts.query else "")
    if path == "/robots.txt":
        return True
    best_len, allowed = -1, True
    for allow, pattern in rules:
        if _robots_pattern(urllib.parse.unquote(pattern)).match(path):
            size = len(pattern.encode("utf-8"))
            if size > best_len or (size == best_len and allow):
                best_len, allowed = size, allow
    return allowed


def robots_allows(settings: Settings, base_url: str, target_url: str) -> tuple[bool, float, str]:
    """Return (allowed, crawl_delay, reason) following RFC 9309 section 2.3.1.

    - 2xx: parse the file and obey it. An explicit Disallow is always honoured.
    - 4xx ("unavailable", 2.3.1.3, including 429 after HttpClient's backoff retries): no rules, crawling is allowed.
      This only concerns robots.txt; a 401/403 on the pages themselves is still a denial.
    - 5xx, timeouts, network and TLS errors ("unreachable", 2.3.1.4): the rules are unknown,
      so nothing is fetched and settings.robots_unreachable is set. Reasons start with
      "robots unavailable".
    """
    settings.robots_unreachable = False
    robots_url = urllib.parse.urljoin(base_url, "/robots.txt")
    try:
        status, text, _ = HttpClient(settings).request(robots_url)
    except Exception as exc:
        settings.robots_unreachable = True
        return False, 0.0, f"robots unavailable: {exc}"
    if 400 <= status < 500:
        return True, 0.0, f"robots.txt not available: HTTP {status}"
    if not 200 <= status < 300:
        settings.robots_unreachable = True
        return False, 0.0, f"robots unavailable: HTTP {status}"
    parser = robotparser.RobotFileParser()
    parser.set_url(robots_url)
    parser.parse(text.splitlines())
    delay = parser.crawl_delay(settings.user_agent) or parser.crawl_delay("*") or 0
    return robots_rules_allow(text, settings.user_agent, target_url), float(delay or 0), "robots checked"


def validate_event(event: dict[str, Any], include_past: bool = False) -> list[str]:
    errors: list[str] = []
    for field in ["source_id", "name_en", "country_code", "city", "start_date", "event_type", "official_url"]:
        if not event.get(field):
            errors.append(f"missing {field}")
    if event.get("event_type") not in EVENT_TYPES:
        errors.append("invalid event_type")
    if event.get("country_code") and not re.fullmatch(r"[A-Z]{2}", str(event["country_code"])):
        errors.append("invalid country_code")
    if not include_past and event.get("end_date") and str(event["end_date"]) < today():
        errors.append("past event")
    return errors


def field_completeness(events: list[dict[str, Any]]) -> str:
    total = len(events)
    if total <= 0:
        return "Completeness: no validated events."
    checks = {
        "official_url": lambda e: bool(e.get("official_url")),
        "coords": lambda e: e.get("latitude") not in (None, "") and e.get("longitude") not in (None, ""),
        "desc": lambda e: bool(e.get("desc_en") or e.get("raw_detail_text")),
        "price": lambda e: e.get("price_min") not in (None, ""),
        "image": lambda e: bool(e.get("image_url")),
        "gallery": lambda e: bool(e.get("gallery_images")),
    }
    return "Completeness: " + "; ".join(f"{k}={sum(1 for e in events if fn(e))}/{total}" for k, fn in checks.items()) + "."


def localize_event_images(events: list[dict[str, Any]], platform: PlatformClient, log: Callable[[str], None]) -> None:
    if platform.settings.image_limit_per_event <= 0:
        return
    for event in events:
        source_id = safe_filename(str(event.get("source_id") or platform.settings.source_key or "event"))
        gallery = [item for item in event.get("gallery_images", []) if isinstance(item, dict)]
        if not gallery and event.get("image_url"):
            gallery = [{
                "url": str(event.get("image_url") or ""),
                "caption": str(event.get("name_en") or event.get("name_zh") or ""),
                "source": event.get("raw_detail_source") or platform.settings.source_name,
                "review_status": "approved",
            }]

        localized: list[dict[str, Any]] = []
        first_local = ""
        max_count = min(len(gallery), platform.settings.image_limit_per_event)
        for index, item in enumerate(gallery[:max_count], start=1):
            image_url = clean_text(item.get("url") or item.get("image_url") or "")
            if not image_url or image_url.startswith("/"):
                localized.append(item)
                if not first_local and image_url:
                    first_local = image_url
                continue
            try:
                log(f"Localizing image: {source_id} {index}/{max_count}")
                local_url = platform.upload_image(source_id, image_url, filename_token=f"{source_id}-{index:02d}")
                if local_url:
                    updated = dict(item)
                    updated["url"] = local_url
                    updated["original_url"] = item.get("original_url") or image_url
                    localized.append(updated)
                    if not first_local:
                        first_local = local_url
                        event["original_image_url"] = image_url
                else:
                    localized.append(item)
            except Exception as exc:
                log(f"Image localization failed {source_id} #{index}: {exc}")
                localized.append(item)
            if platform.settings.image_sleep_seconds > 0:
                time.sleep(platform.settings.image_sleep_seconds)

        if len(gallery) > max_count:
            localized.extend(gallery[max_count:])
        if localized:
            event["gallery_images"] = localized
        if first_local:
            event["image_url"] = first_local[:500]


def run_dry(settings: Settings, crawl_func: Callable[[Settings, Callable[[str], None]], list[dict[str, Any]]], limit: int = 0) -> int:
    if limit:
        settings.max_events_per_run = limit
    events = crawl_func(settings, print)
    print(f"source={settings.source_key}")
    print(f"parsed_count={len(events)}")
    print(field_completeness(events))
    print("source_id | name_en | start_date | city | country_code | event_type | registration")
    for event in events[:10]:
        print(f"{event.get('source_id')} | {event.get('name_en')} | {event.get('start_date')} | {event.get('city')} | {event.get('country_code')} | {event.get('event_type')} | {event.get('registration_status')}")
    print(json.dumps({"source": settings.source_key, "parsed_count": len(events), "events": events[:2]}, ensure_ascii=False, indent=2))
    return 0


def run_worker(settings: Settings, crawl_func: Callable[[Settings, Callable[[str], None]], list[dict[str, Any]]]) -> int:
    platform = PlatformClient(settings)
    task = platform.claim()
    if not task:
        print(f"No available task for {settings.source_key}")
        return 0
    tid = task_id(task)

    def log(message: str) -> None:
        print(safe_log(message))
        platform.log(tid, message)

    stats = {"found_count": 0, "imported_count": 0, "failed_count": 0, "updated_count": 0, "auto_published_count": 0}
    try:
        log(f"Claimed task: {tid}")
        events = crawl_func(settings, log)
        stats["found_count"] = len(events)
        log(field_completeness(events))
        platform.progress(tid, f"Validated {len(events)} events from {settings.source_name}.", stats)
        if not events:
            platform.finish(tid, False, f"NO_EVENTS_FOUND: {settings.source_name} produced no importable events.", stats)
            return 1
        if settings.require_confirmation:
            platform.finish(tid, False, f"CONFIRMATION_REQUIRED: {settings.source_name} parsed {len(events)} valid events but did not import.", stats, "skipped")
            return 0
        if settings.localize_images:
            localize_event_images(events, platform, log)
            log(field_completeness(events))
        batches = [events[i:i + settings.push_batch_size] for i in range(0, len(events), settings.push_batch_size)]
        for index, batch in enumerate(batches, start=1):
            log(f"Pushing batch {index}/{len(batches)}, {len(batch)} events")
            imported, updated, auto, failed, errors = parse_push_result(platform.push_events(batch), len(batch))
            if errors:
                log(f"Batch {index} push errors: {errors}")
            stats["imported_count"] += imported
            stats["updated_count"] += updated
            stats["auto_published_count"] += auto
            stats["failed_count"] += failed
            log(f"Batch {index}: created/restored {imported}, updated {updated}, auto-published {auto}, failed {failed}")
        if stats["imported_count"] + stats["updated_count"] <= 0:
            platform.finish(tid, False, f"FAILED_PLATFORM_API: {settings.source_name} pushed 0/{stats['found_count']} events.", stats)
            return 1
        platform.finish(tid, True, f"SUCCESS: {settings.source_name} crawler finished; created/restored {stats['imported_count']}, updated {stats['updated_count']}, auto-published {stats['auto_published_count']}.", stats)
        return 0
    except RobotsUnreachable as exc:
        try:
            platform.finish(tid, False, f"DEFERRED_ROBOTS_UNREACHABLE: {settings.source_name} could not read robots.txt, so nothing was fetched or imported. A later run can try again. {str(exc)[:300]}", stats, "skipped")
        finally:
            print(f"Worker deferred: {exc}")
        return 0
    except Exception as exc:
        stats["failed_count"] = max(stats["failed_count"], stats["found_count"])
        try:
            platform.finish(tid, False, f"FAILED_UNEXPECTED: {settings.source_name} crawler failed: {exc}", stats)
        finally:
            print(f"Worker failed: {exc}")
        return 1
