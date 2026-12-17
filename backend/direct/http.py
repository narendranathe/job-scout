"""Polite HTTP client: the only way direct-sourcing code touches the network.

Policy implemented here (see CONTRACT.md, rules R2/R3):

* honest generic User-Agent; no Cookie / Authorization / User-Agent overrides
* robots.txt fetched once per host per 24h (through this same client) and
  honored; disallowed => ``HttpResult.robots_disallowed`` and NO data request
* <= 1 request/second/host by default (per-host overrides, robots Crawl-delay)
* max 3 attempts with exponential backoff; ``Retry-After`` honored
* 401/403/challenge pages => ``blocked``; 429 => ``rate_limited``; neither is
  ever worked around.  After repeated blocks / a final 429 the host is left alone
* on-disk response cache keyed by sha256(method + url + body), conditional
  requests via ETag / If-Modified-Since
* request counters and a hard budget guard (``max_requests``)

Failures are returned as typed :class:`HttpResult` values, never raised, except
:class:`BudgetExceeded`, which must propagate.
"""

from __future__ import annotations

import hashlib
import json as _json
import logging
import os
import re
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol
from urllib.parse import urlencode, urljoin, urlsplit

log = logging.getLogger(__name__)

USER_AGENT = "JobScoutDirect/1.0 (personal job-search tool)"
ROBOTS_AGENT = "JobScoutDirect"
DEFAULT_TIMEOUT = 20.0
CACHE_ENV_VAR = "DIRECT_CACHE_DIR"
DEFAULT_CACHE_DIR = Path(__file__).resolve().parent / ".cache"

_FORBIDDEN_HEADERS = {"user-agent", "cookie", "authorization", "proxy-authorization"}
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_REDIRECT_STATUS = {301, 302, 303, 307, 308}

# Markers of bot-wall interstitials.  Only applied to non-JSON bodies.
_CHALLENGE_MARKERS = (
    "just a moment...",
    "cf-browser-verification",
    "cf_chl_opt",
    "/cdn-cgi/challenge-platform",
    "attention required! | cloudflare",
    "px-captcha",
    "captcha-delivery.com",
    "_incapsula_resource",
    "request unsuccessful. incapsula",
    "pardon our interruption",
)


class BudgetExceeded(RuntimeError):
    """Raised when ``client.max_requests`` would be exceeded.  Never swallow it."""


class TransportError(Exception):
    """Connection-level failure (DNS, reset, TLS ...)."""


class TransportTimeout(TransportError):
    """Request timed out."""


# --------------------------------------------------------------------------- #
# Transport / clock plumbing
# --------------------------------------------------------------------------- #


@dataclass
class TransportResponse:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    url: str = ""


class Transport(Protocol):
    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: Optional[bytes], timeout: float
    ) -> TransportResponse: ...


class Clock(Protocol):
    def time(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def time(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class RequestsTransport:
    """Real transport.  ``requests`` is imported lazily.

    Redirects are NOT followed here (the client follows them hop by hop so each
    hop passes robots/rate limiting).  Cookies are never stored and netrc
    credentials are never applied.
    """

    def __init__(self) -> None:
        self._session = None
        self._lock = threading.Lock()

    def _get_session(self):
        with self._lock:
            if self._session is None:
                import requests
                from requests.cookies import RequestsCookieJar

                class _NullJar(RequestsCookieJar):
                    def set_cookie(self, cookie, *args, **kwargs):  # noqa: D401
                        return None

                session = requests.Session()
                session.cookies = _NullJar()
                self._session = session
        return self._session

    def request(self, method, url, headers, body, timeout):
        import requests

        session = self._get_session()
        try:
            resp = session.request(
                method,
                url,
                headers=dict(headers),
                data=body,
                timeout=timeout,
                allow_redirects=False,
                auth=lambda r: r,  # disables netrc lookup
            )
        except requests.exceptions.Timeout as exc:
            raise TransportTimeout(str(exc)) from exc
        except requests.exceptions.RequestException as exc:
            raise TransportError(f"{type(exc).__name__}: {exc}") from exc
        return TransportResponse(
            status=resp.status_code,
            headers={k: v for k, v in resp.headers.items()},
            body=resp.content,
            url=resp.url,
        )


# --------------------------------------------------------------------------- #
# Result type
# --------------------------------------------------------------------------- #


@dataclass
class HttpResult:
    url: str
    method: str = "GET"
    status: int = 0  # 0 => no HTTP response (robots / cooldown / network error)
    ok: bool = False
    blocked: bool = False
    rate_limited: bool = False
    robots_disallowed: bool = False
    from_cache: bool = False
    timed_out: bool = False
    content: bytes = b""
    headers: dict = field(default_factory=dict)
    error: Optional[str] = None
    attempts: int = 0
    retry_after: Optional[float] = None
    challenge: bool = False

    @property
    def text(self) -> str:
        ctype = self.headers.get("content-type", "") or ""
        m = re.search(r"charset=([\w-]+)", ctype, re.I)
        enc = m.group(1) if m else "utf-8"
        try:
            return self.content.decode(enc, errors="replace")
        except LookupError:
            return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return _json.loads(self.text)

    @property
    def suggested_status(self) -> str:
        """Best-guess coverage status for this result (collectors may refine)."""
        if self.robots_disallowed:
            return "robots_disallowed"
        if self.rate_limited:
            return "rate_limited"
        if self.blocked:
            return "blocked"
        if self.ok:
            return "ok"
        if self.status in (404, 410):
            return "not_found"
        if self.timed_out:
            return "timeout"
        return "error"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def parse_retry_after(value: Optional[str], now: float) -> Optional[float]:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP date)."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, when.timestamp() - now)


def _lower_headers(headers: Mapping[str, str]) -> dict:
    return {str(k).lower(): str(v) for k, v in (headers or {}).items()}


def _looks_like_challenge(status: int, headers: dict, body: bytes) -> bool:
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    ctype = headers.get("content-type", "").lower()
    if "json" in ctype:
        return False
    if status not in (200, 202, 401, 403, 429, 503):
        return False
    if status in (200, 202) and len(body) > 60000:
        return False  # real pages are big; interstitials are small
    head = body[:30000].decode("utf-8", errors="ignore").lower()
    return any(marker in head for marker in _CHALLENGE_MARKERS)


@dataclass
class _CacheEntry:
    url: str
    status: int
    headers: dict
    etag: Optional[str]
    last_modified: Optional[str]
    fetched_at: float
    body: bytes


@dataclass
class _Robots:
    parser: Optional["RobotsRules"]
    crawl_delay: Optional[float]
    fetched_at: float
    unreachable: bool = False
    detail: str = ""


class PoliteClient:
    """See module docstring.  Thread-safe for concurrent ``request`` calls."""

    def __init__(
        self,
        transport: Optional[Transport] = None,
        clock: Optional[Clock] = None,
        *,
        cache_dir: Optional[os.PathLike] = None,
        cache: bool = True,
        min_interval: float = 1.0,
        host_intervals: Optional[Mapping[str, float]] = None,
        respect_robots: bool = True,
        max_attempts: int = 3,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        max_retry_after: float = 60.0,
        max_crawl_delay: float = 30.0,
        max_requests: Optional[int] = None,
        timeout: float = DEFAULT_TIMEOUT,
        robots_ttl: float = 86400.0,
        cache_ttl: float = 0.0,
        max_redirects: int = 5,
        block_threshold: int = 3,
    ) -> None:
        self.transport = transport if transport is not None else RequestsTransport()
        self.clock = clock if clock is not None else SystemClock()
        self.cache_enabled = cache
        self.cache_dir = Path(cache_dir) if cache_dir else Path(os.environ.get(CACHE_ENV_VAR) or DEFAULT_CACHE_DIR)
        self.min_interval = float(min_interval)
        self.host_intervals = {k.lower(): float(v) for k, v in (host_intervals or {}).items()}
        self.respect_robots = respect_robots
        self.max_attempts = max(1, int(max_attempts))
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.max_retry_after = max_retry_after
        self.max_crawl_delay = max_crawl_delay
        self.max_requests = max_requests
        self.timeout = timeout
        self.robots_ttl = robots_ttl
        self.cache_ttl = cache_ttl
        self.max_redirects = max_redirects
        self.block_threshold = block_threshold

        self.request_counts: Counter = Counter()  # host -> transport calls (incl. robots, retries)
        self._lock = threading.Lock()
        self._next_slot: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}
        self._blocked_streak: Counter = Counter()
        self._robots: dict[str, _Robots] = {}
        self._crawl_delay: dict[str, float] = {}

    # ------------------------------------------------------------------ API --

    @property
    def total_requests(self) -> int:
        return sum(self.request_counts.values())

    def get(self, url: str, **kw: Any) -> HttpResult:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw: Any) -> HttpResult:
        return self.request("POST", url, **kw)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        json: Any = None,
        data: Optional[bytes] = None,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
        cache_ttl: Optional[float] = None,
        use_cache: bool = True,
        max_attempts: Optional[int] = None,
    ) -> HttpResult:
        """Make one polite request.  Never raises except :class:`BudgetExceeded`.

        ``max_attempts`` limits the attempts for this call only (at least 1).  It
        can lower the client's policy but never raise it above ``self.max_attempts``
        (R3: at most 3 attempts by default).  ``None`` means the client's policy.
        """
        method = method.upper()
        hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.8, */*;q=0.5"}
        for k, v in (headers or {}).items():
            if k.lower() in _FORBIDDEN_HEADERS:
                raise ValueError(f"header {k!r} is not allowed (honest generic identity only)")
            hdrs[k] = v
        if params:
            url = url + ("&" if "?" in url else "?") + urlencode(params, doseq=True)
        body: Optional[bytes] = None
        if json is not None:
            body = _json.dumps(json, sort_keys=True, separators=(",", ":")).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif data is not None:
            body = data if isinstance(data, bytes) else str(data).encode("utf-8")
        scheme = urlsplit(url).scheme
        if scheme not in ("http", "https"):
            return HttpResult(url=url, method=method, error=f"unsupported URL scheme {scheme!r}")

        ckey = hashlib.sha256(method.encode() + b"\n" + url.encode() + b"\n" + (body or b"")).hexdigest()
        entry = self._cache_load(ckey) if (self.cache_enabled and use_cache) else None
        ttl = self.cache_ttl if cache_ttl is None else cache_ttl
        if entry is not None and ttl > 0 and self.clock.time() - entry.fetched_at < ttl:
            return self._from_entry(url, method, entry, attempts=0)
        if entry is not None:
            if entry.etag:
                hdrs["If-None-Match"] = entry.etag
            if entry.last_modified:
                hdrs["If-Modified-Since"] = entry.last_modified

        attempts = self.max_attempts if max_attempts is None else max(1, min(int(max_attempts), self.max_attempts))
        result = self._execute(method, url, hdrs, body, timeout or self.timeout, entry, attempts)
        if result.ok and not result.from_cache and result.status != 304 and self.cache_enabled and use_cache:
            self._cache_store(ckey, url, result)
        return result

    # ---------------------------------------------------------- execution ---

    def _execute(
        self, method, url, hdrs, body, timeout, entry: Optional[_CacheEntry], attempts: Optional[int] = None
    ) -> HttpResult:
        cur_url, cur_method, cur_body = url, method, body
        for hop in range(self.max_redirects + 1):
            gate = self._gate(cur_url, cur_method)
            if gate is not None:
                return gate
            result, raw = self._send(cur_method, cur_url, hdrs, cur_body, timeout, attempts)
            if raw is not None and raw.status in _REDIRECT_STATUS:
                location = _lower_headers(raw.headers).get("location")
                if location:
                    cur_url = urljoin(cur_url, location)
                    if urlsplit(cur_url).scheme not in ("http", "https"):
                        result.error = f"redirect to unsupported scheme: {cur_url}"
                        return result
                    if raw.status in (301, 302, 303):
                        cur_method, cur_body = "GET", None
                        hdrs = {k: v for k, v in hdrs.items() if k.lower() != "content-type"}
                    # conditional headers belong to the original URL only
                    hdrs = {k: v for k, v in hdrs.items() if k not in ("If-None-Match", "If-Modified-Since")}
                    entry = None
                    continue
            if result.status == 304 and entry is not None:
                out = self._from_entry(url, method, entry, attempts=result.attempts)
                return out
            return result
        return HttpResult(url=cur_url, method=method, error="too many redirects")

    def _send(
        self, method, url, hdrs, body, timeout, max_attempts: Optional[int] = None
    ) -> tuple[HttpResult, Optional[TransportResponse]]:
        """Attempt loop (retries/backoff) for a single URL; classifies the outcome."""
        limit = self.max_attempts if max_attempts is None else max_attempts
        host = urlsplit(url).netloc.lower()
        result = HttpResult(url=url, method=method)
        raw: Optional[TransportResponse] = None
        for attempt in range(1, limit + 1):
            self._throttle(host)
            self._count(host)
            result.attempts = attempt
            try:
                raw = self.transport.request(method, url, hdrs, body, timeout)
            except TransportTimeout as exc:
                raw = None
                result.timed_out, result.error = True, f"timeout: {exc}"
                self._backoff(attempt, None, limit)
                continue
            except TransportError as exc:
                raw = None
                result.timed_out, result.error = False, f"transport error: {exc}"
                self._backoff(attempt, None, limit)
                continue
            result.timed_out, result.error = False, None
            headers = _lower_headers(raw.headers)
            status = raw.status
            result.status, result.headers, result.content = status, headers, raw.body
            retry_after = parse_retry_after(headers.get("retry-after"), self.clock.time())
            if _looks_like_challenge(status, headers, raw.body):
                result.challenge = result.blocked = True
                result.ok = False
                result.error = "challenge page / bot wall detected"
                break
            if status in (401, 403):
                result.blocked = True
                result.error = f"HTTP {status}"
                break
            if status == 429:
                result.retry_after = retry_after
                result.error = "HTTP 429"
                if attempt < limit:
                    if retry_after is not None and retry_after > self.max_retry_after:
                        pass  # too long to wait inside a sweep: give up now
                    else:
                        self._backoff(attempt, retry_after, limit)
                        continue
                result.rate_limited = True
                wait = retry_after if retry_after is not None else 60.0
                with self._lock:
                    self._cooldown_until[host] = self.clock.time() + wait
                break
            if status in _RETRYABLE_STATUS:
                result.error = f"HTTP {status}"
                if attempt < limit:
                    self._backoff(attempt, retry_after, limit)
                    continue
                break
            result.ok = 200 <= status < 300 or status == 304
            if not result.ok and status not in _REDIRECT_STATUS:
                result.error = f"HTTP {status}"
            break
        else:
            # every attempt ended in a transport failure
            result.status = 0
        with self._lock:
            if result.blocked:
                self._blocked_streak[host] += 1
            elif result.ok:
                self._blocked_streak[host] = 0
        return result, raw

    def _backoff(self, attempt: int, retry_after: Optional[float], limit: Optional[int] = None) -> None:
        if attempt >= (self.max_attempts if limit is None else limit):
            return
        delay = min(self.backoff_base * (2 ** (attempt - 1)), self.backoff_max)
        if retry_after is not None:
            delay = max(delay, min(retry_after, self.max_retry_after))
        self.clock.sleep(delay)

    def _count(self, host: str) -> None:
        with self._lock:
            if self.max_requests is not None and self.total_requests >= self.max_requests:
                raise BudgetExceeded(
                    f"request budget of {self.max_requests} exhausted ({dict(self.request_counts)})"
                )
            self.request_counts[host] += 1

    def _interval(self, host: str) -> float:
        return max(self.host_intervals.get(host, self.min_interval), self._crawl_delay.get(host, 0.0))

    def _throttle(self, host: str) -> None:
        with self._lock:
            now = self.clock.time()
            slot = max(now, self._next_slot.get(host, 0.0))
            self._next_slot[host] = slot + self._interval(host)
        if slot > now:
            self.clock.sleep(slot - now)

    def robots_allows(self, url: str) -> bool:
        """Whether ``robots.txt`` lets our agent fetch ``url`` (no request to ``url`` itself).

        Uses the same cached, rate-limited robots fetch as :meth:`request`, so the
        answer always matches what a real request would do.  Conservative: False
        for a non-http(s) URL, for rules that disallow the path, and whenever the
        robots file cannot be had (unreachable, rate limited, challenge page).
        True without any request when ``respect_robots`` is off.
        """
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return False
        if not self.respect_robots or parts.path == "/robots.txt":
            return True
        host = parts.netloc.lower()
        robots = self._robots_for(f"{parts.scheme}://{host}", host)
        if isinstance(robots, HttpResult) or robots.unreachable:
            return False
        return robots.parser is None or robots.parser.allows(_robots_target(parts))

    # --------------------------------------------------------------- gates --

    def _gate(self, url: str, method: str) -> Optional[HttpResult]:
        parts = urlsplit(url)
        host = parts.netloc.lower()
        now = self.clock.time()
        with self._lock:
            until = self._cooldown_until.get(host, 0.0)
            streak = self._blocked_streak[host]
        if until > now:
            return HttpResult(
                url=url, method=method, rate_limited=True, retry_after=until - now,
                error=f"host {host} is cooling down after HTTP 429",
            )
        if streak >= self.block_threshold:
            return HttpResult(
                url=url, method=method, blocked=True,
                error=f"host {host} blocked {streak} consecutive requests; not retrying",
            )
        if not self.respect_robots or parts.path == "/robots.txt":
            return None
        origin = f"{parts.scheme}://{host}"
        robots = self._robots_for(origin, host)
        if isinstance(robots, HttpResult):
            robots.url, robots.method = url, method
            return robots
        if robots.unreachable:
            return HttpResult(
                url=url, method=method, robots_disallowed=True,
                error=f"robots.txt unreachable ({robots.detail}); assuming disallow",
            )
        if robots.parser is not None:
            if not robots.parser.allows(_robots_target(parts)):
                return HttpResult(
                    url=url, method=method, robots_disallowed=True,
                    error=f"robots.txt on {host} disallows {parts.path or '/'}",
                )
        if robots.crawl_delay:
            if robots.crawl_delay > self.max_crawl_delay:
                return HttpResult(
                    url=url, method=method, rate_limited=True,
                    error=f"robots.txt Crawl-delay {robots.crawl_delay:g}s exceeds budget",
                )
            with self._lock:
                self._crawl_delay[host] = robots.crawl_delay
        return None

    def _robots_for(self, origin: str, host: str):
        """Return a _Robots, or an HttpResult that must be returned instead."""
        now = self.clock.time()
        with self._lock:
            cached = self._robots.get(origin)
        if cached is None:
            cached = self._robots_disk_load(origin)
        if cached is not None:
            ttl = 300.0 if cached.unreachable else self.robots_ttl
            if now - cached.fetched_at < ttl:
                with self._lock:
                    self._robots[origin] = cached
                return cached
        res = self._fetch_raw_robots(origin, host)
        if res.rate_limited or res.challenge:
            return res  # propagate; never cached
        if res.ok:
            parser = RobotsRules.parse(res.text)
            entry = _Robots(parser=parser, crawl_delay=parser.crawl_delay, fetched_at=now)
            self._robots_disk_store(origin, res.text, now)
        elif res.status in (401, 403) or (400 <= res.status < 500 and res.status != 429):
            entry = _Robots(parser=None, crawl_delay=None, fetched_at=now)  # "unavailable": allow
            self._robots_disk_store(origin, "", now)
        else:
            entry = _Robots(
                parser=None, crawl_delay=None, fetched_at=now, unreachable=True,
                detail=res.error or f"HTTP {res.status}",
            )
        with self._lock:
            self._robots[origin] = entry
        return entry

    def _fetch_raw_robots(self, origin: str, host: str) -> HttpResult:
        url = origin + "/robots.txt"
        gate = self._gate(url, "GET")
        if gate is not None:
            return gate
        hdrs = {"User-Agent": USER_AGENT, "Accept": "text/plain, */*;q=0.5"}
        result, raw = self._send("GET", url, hdrs, None, self.timeout)
        if raw is not None and raw.status in _REDIRECT_STATUS:
            location = _lower_headers(raw.headers).get("location")
            if location and urlsplit(urljoin(url, location)).netloc.lower() == host:
                result, _ = self._send("GET", urljoin(url, location), hdrs, None, self.timeout)
        return result

    # ---------------------------------------------------------------- cache --

    def _cache_paths(self, key: str) -> tuple[Path, Path]:
        base = self.cache_dir / "http" / key[:2]
        return base / f"{key}.json", base / f"{key}.body"

    def _cache_load(self, key: str) -> Optional[_CacheEntry]:
        meta_path, body_path = self._cache_paths(key)
        try:
            meta = _json.loads(meta_path.read_text("utf-8"))
            body = body_path.read_bytes()
        except (OSError, ValueError):
            return None
        return _CacheEntry(
            url=meta.get("url", ""),
            status=int(meta.get("status", 200)),
            headers=meta.get("headers", {}),
            etag=meta.get("etag"),
            last_modified=meta.get("last_modified"),
            fetched_at=float(meta.get("fetched_at", 0.0)),
            body=body,
        )

    def _cache_store(self, key: str, url: str, result: HttpResult) -> None:
        meta_path, body_path = self._cache_paths(key)
        meta = {
            "url": url,
            "status": result.status,
            "headers": {k: v for k, v in result.headers.items() if k in ("content-type", "etag", "last-modified")},
            "etag": result.headers.get("etag"),
            "last_modified": result.headers.get("last-modified"),
            "fetched_at": self.clock.time(),
            "body_sha256": hashlib.sha256(result.content).hexdigest(),
        }
        try:
            body_path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(body_path, result.content)
            _atomic_write(meta_path, _json.dumps(meta).encode("utf-8"))
        except OSError as exc:  # cache is best effort
            log.warning("direct cache write failed: %s", exc)

    def _from_entry(self, url: str, method: str, entry: _CacheEntry, attempts: int) -> HttpResult:
        return HttpResult(
            url=url, method=method, status=entry.status or 200, ok=True, from_cache=True,
            content=entry.body, headers=dict(entry.headers), attempts=attempts,
        )

    def _robots_path(self, origin: str) -> Path:
        return self.cache_dir / "robots" / (hashlib.sha256(origin.encode()).hexdigest() + ".json")

    def _robots_disk_load(self, origin: str) -> Optional[_Robots]:
        if not self.cache_enabled:
            return None
        try:
            meta = _json.loads(self._robots_path(origin).read_text("utf-8"))
        except (OSError, ValueError):
            return None
        parser = None
        delay = None
        if meta.get("text"):
            parser = RobotsRules.parse(str(meta["text"]))
            delay = parser.crawl_delay
        return _Robots(parser=parser, crawl_delay=delay, fetched_at=float(meta.get("fetched_at", 0.0)))

    def _robots_disk_store(self, origin: str, text: str, now: float) -> None:
        if not self.cache_enabled:
            return
        path = self._robots_path(origin)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, _json.dumps({"origin": origin, "fetched_at": now, "text": text}).encode("utf-8"))
        except OSError as exc:
            log.warning("direct robots cache write failed: %s", exc)


# --------------------------------------------------------------------------- #
# robots.txt (RFC 9309 matcher; the stdlib parser lacks wildcards on <= 3.12)
# --------------------------------------------------------------------------- #


def _robots_target(parts) -> str:
    """Path + query of a URL, the string robots rules are matched against."""
    path = parts.path or "/"
    return path + ("?" + parts.query if parts.query else "")


def _norm_robots_path(value: str) -> str:
    """Percent-decode unreserved characters only so ``%7Efoo`` == ``~foo``."""
    def repl(m):
        ch = chr(int(m.group(1), 16))
        return ch if ch.isalnum() and ch.isascii() or ch in "-._~" else m.group(0).upper()

    return re.sub(r"%([0-9A-Fa-f]{2})", repl, value)


class RobotsRules:
    """The rules that apply to :data:`ROBOTS_AGENT`, per RFC 9309.

    * the group is chosen by the longest user-agent token contained in the
      product name, else ``*``; all groups naming that token are merged
    * ``*`` matches any run of characters, a trailing ``$`` anchors the end
    * the LONGEST matching pattern wins; ``Allow`` wins a tie
    * empty ``Disallow`` (or empty ``Allow``) is no rule
    * no matching rule => allowed
    """

    def __init__(self, rules: list, crawl_delay: Optional[float] = None) -> None:
        # rules: (allow: bool, pattern: str, compiled regex)
        self._rules = rules
        self.crawl_delay = crawl_delay

    @staticmethod
    def _compile(pattern: str):
        anchored = pattern.endswith("$")
        if anchored:
            pattern = pattern[:-1]
        body = ".*".join(re.escape(part) for part in pattern.split("*"))
        return re.compile(body + ("\\Z" if anchored else ""), re.S)

    @classmethod
    def parse(cls, text: str, agent: str = ROBOTS_AGENT) -> "RobotsRules":
        product = agent.split("/")[0].lower()
        groups: list[dict] = []  # {"agents": [...], "rules": [...], "delay": float|None}
        current: Optional[dict] = None
        in_rules = False
        for raw in text.lstrip("\ufeff").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            field_name, value = line.split(":", 1)
            field_name, value = field_name.strip().lower(), value.strip()
            if field_name == "user-agent":
                if current is None or in_rules:
                    current = {"agents": [], "rules": [], "delay": None}
                    groups.append(current)
                    in_rules = False
                current["agents"].append(value.lower())
            elif field_name in ("allow", "disallow"):
                if current is None:
                    continue
                in_rules = True
                if value:
                    current["rules"].append((field_name == "allow", _norm_robots_path(value)))
            elif field_name == "crawl-delay":
                if current is None:
                    continue
                in_rules = True
                try:
                    delay = float(value)
                except ValueError:
                    continue
                if delay >= 0 and current["delay"] is None:
                    current["delay"] = delay
        best = -1
        for g in groups:
            for a in g["agents"]:
                if a != "*" and a and a in product:
                    best = max(best, len(a))
        if best >= 0:
            chosen = [g for g in groups if any(a != "*" and a and a in product and len(a) == best for a in g["agents"])]
        else:
            chosen = [g for g in groups if "*" in g["agents"]]
        rules = [(allow, pat, cls._compile(pat)) for g in chosen for allow, pat in g["rules"]]
        delays = [g["delay"] for g in chosen if g["delay"] is not None]
        return cls(rules, delays[0] if delays and delays[0] else None)

    def allows(self, path_and_query: str) -> bool:
        target = _norm_robots_path(path_and_query or "/")
        best_len, best_allow = -1, True
        for allow, pattern, rx in self._rules:
            if rx.match(target) is None:
                continue
            n = len(pattern)
            if n > best_len or (n == best_len and allow):
                best_len, best_allow = n, allow
        return best_allow


def _atomic_write(path: Path, payload: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
