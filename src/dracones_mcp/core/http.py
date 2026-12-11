"""Shared HTTP plumbing: one async client, retries with backoff, an on-disk cache,
and detection of bot walls (so tools can hand off to a human instead of failing
silently)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing
from typing import Any

import httpx
from fastmcp.exceptions import ToolError

from dracones_mcp.config import get_settings

USER_AGENT = "dracones-mcp/0.1 (research assistant for AI-safety communications)"
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
RETRY_STATUS = {429, 500, 502, 503, 504}

# Markers of interstitial bot checks. When we see one we stop: we never try to
# evade it. The tool reports it so the agent can ask a human or use the browser.
_BOT_WALL_MARKERS = (
    "Vercel Security Checkpoint",
    "cf-browser-verification",
    "Just a moment...",
    "challenge-platform",
    "captcha-delivery",
    "Please verify you are a human",
)


class MissingKeyError(ToolError):
    def __init__(self, env_var: str, service: str, how: str = ""):
        msg = (
            f"{service} is not configured. Set {env_var} in .env "
            f"(repo root or ~/.dracones-mcp/.env) and restart the server."
        )
        if how:
            msg += f" {how}"
        super().__init__(msg)


class BlockedError(ToolError):
    """The site served a bot wall / login wall. Needs a human or the browser toolset."""

    def __init__(self, url: str, detail: str = ""):
        super().__init__(
            f"Blocked by an anti-bot or login wall at {url}. {detail} "
            "Don't try to bypass it. Options: call `request_human` to ask the user "
            "to open the page and paste the content, or use the browser toolset "
            "(DRACONES_PROXIES=playwright) with a human logged in."
        )


class UpstreamError(ToolError):
    pass


class UnreachableError(UpstreamError):
    """The service is down or overloaded (no connection, or 429/5xx after all retries),
    as opposed to rejecting the request. Callers with a mirror can fall back on this."""


class RateLimitedError(UnreachableError):
    """The service answered 429, or is in a cooldown some process on this machine
    recorded after a 429. `retry_in` is the seconds left (0 if unknown)."""

    def __init__(self, service: str, retry_in: float = 0.0, detail: str = ""):
        self.service = service
        self.retry_in = max(0.0, retry_in)
        when = f"in about {int(self.retry_in) + 1} s" if self.retry_in else "later"
        msg = f"{service} is rate-limiting this IP (HTTP 429); retry {when}."
        super().__init__(f"{msg} {detail}".strip())


def looks_like_bot_wall(text: str) -> bool:
    head = text[:5000]
    return any(m in head for m in _BOT_WALL_MARKERS)


# ---------------------------------------------------------------------------
# Cache (sqlite, thread-safe enough for a single local server process)
# ---------------------------------------------------------------------------
class _Cache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            path = get_settings().cache_path
            path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(path), check_same_thread=False)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, v TEXT, exp REAL)"
            )
        return self._conn

    def get(self, key: str) -> Any | None:
        with self._lock:
            row = self._db().execute("SELECT v, exp FROM cache WHERE k=?", (key,)).fetchone()
        if not row:
            return None
        v, exp = row
        if exp and exp < time.time():
            return None
        return json.loads(v)

    def set(self, key: str, value: Any, ttl: float) -> None:
        with self._lock:
            self._db().execute(
                "INSERT OR REPLACE INTO cache (k, v, exp) VALUES (?, ?, ?)",
                (key, json.dumps(value), time.time() + ttl),
            )
            self._db().commit()

    def reset(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
            self._conn = None


cache = _Cache()


def _cache_key(method: str, url: str, params: Any, body: Any, headers_sig: str) -> str:
    raw = json.dumps([method, url, params, body, headers_sig], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------
_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def client() -> httpx.AsyncClient:
    """One AsyncClient per event loop (tests create several loops)."""
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client_loop is not loop or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=DEFAULT_TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
        _client_loop = loop
    return _client


async def request(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    headers: dict[str, str] | None = None,
    retries: int = 3,
    cache_ttl: float = 0,
    expect: str = "json",  # "json" | "text"
    service: str = "upstream",
    timeout: float | None = None,
    min_interval: float = 0.0,
    retry_wait: float = 0.0,
    cooldown: float = 0.0,
    limited_marker: str = "",
) -> Any:
    """HTTP request with retries/backoff, optional caching, bot-wall detection.

    Returns parsed JSON (expect="json") or text (expect="text").
    `min_interval` spaces out requests to the same service (e.g. GDELT allows one
    every 5s), across every server process on this machine, since they share the IP.
    `retry_wait` is a minimum backoff between retries.
    `cooldown`: on a 429, don't retry. Record a cooldown of this many seconds that
    all processes respect, and raise RateLimitedError (also during the cooldown,
    without calling the service). For APIs that penalize retries while limited.
    `limited_marker`: a body prefix that means "rate-limited" even with HTTP 200
    (treated like a 429, and never cached).
    """
    params = {k: v for k, v in (params or {}).items() if v is not None}
    headers_sig = ",".join(sorted((headers or {}).keys()))  # never cache secrets themselves
    key = _cache_key(method, url, params, json_body, headers_sig) if cache_ttl else None
    if key:
        hit = cache.get(key)
        if hit is not None:
            return hit

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        if min_interval or cooldown:
            await _wait_turn(service, min_interval)
        try:
            resp = await client().request(
                method,
                url,
                params=params or None,  # empty dict would wipe the URL's own query string
                json=json_body,
                headers=headers,
                timeout=timeout or DEFAULT_TIMEOUT,
            )
        except httpx.HTTPError as e:  # network-level
            last_exc = e
            await asyncio.sleep(max(retry_wait, min(2**attempt, 8)))
            continue

        limited = resp.status_code == 429 or bool(
            limited_marker and resp.text.lstrip().startswith(limited_marker))
        if limited and cooldown:
            wait = max(cooldown, _retry_after(resp) or 0)
            start_cooldown(service, wait)
            raise RateLimitedError(service, wait, resp.text[:200])
        if (limited or resp.status_code in RETRY_STATUS) and attempt < retries:
            wait = max(retry_wait, _retry_after(resp) or min(2**attempt, 8))
            await asyncio.sleep(wait)
            continue

        text = resp.text
        if looks_like_bot_wall(text):
            raise BlockedError(str(resp.url))
        if resp.status_code == 401 or resp.status_code == 403:
            raise UpstreamError(
                f"{service} refused the request ({resp.status_code}). Check the API key/plan. "
                f"Response: {text[:300]}"
            )
        if limited:
            raise RateLimitedError(service, _retry_after(resp) or 0, text[:300])
        if resp.status_code in RETRY_STATUS:
            raise UnreachableError(f"{service} returned HTTP {resp.status_code}: {text[:500]}")
        if resp.status_code >= 400:
            raise UpstreamError(f"{service} returned HTTP {resp.status_code}: {text[:500]}")

        if expect == "json":
            try:
                data = resp.json()
            except ValueError as e:
                raise UpstreamError(f"{service} returned non-JSON: {text[:300]}") from e
        else:
            data = text
        if key:
            cache.set(key, data, cache_ttl)
        return data

    raise UnreachableError(
        f"{service} unreachable after {retries + 1} attempts: {type(last_exc).__name__}: {last_exc}"
    )


# ---------------------------------------------------------------------------
# Throttle + cooldown, shared by all server processes through the cache file.
# Several servers run at once (one per Claude/Codex session, A/B arms), and a
# rate limit like GDELT's is per IP, so in-memory spacing isn't enough.
# ---------------------------------------------------------------------------
def _throttle_db() -> sqlite3.Connection:
    path = get_settings().cache_path
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS throttle "
               "(service TEXT PRIMARY KEY, next_slot REAL, cool_until REAL)")
    return db


def _reserve_slot(service: str, min_interval: float) -> float:
    """Atomically book the next free request slot. Returns seconds to wait for it.
    Raises RateLimitedError during a cooldown."""
    with closing(_throttle_db()) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT next_slot, cool_until FROM throttle WHERE service=?",
                             (service,)).fetchone()
            now = time.time()
            next_slot, cool_until = row or (0.0, 0.0)
            if cool_until > now:
                raise RateLimitedError(service, cool_until - now)
            slot = max(now, next_slot)
            db.execute("INSERT INTO throttle (service, next_slot, cool_until) VALUES (?, ?, 0) "
                       "ON CONFLICT(service) DO UPDATE SET next_slot=excluded.next_slot",
                       (service, slot + min_interval))
        finally:
            db.execute("COMMIT")
    return slot - now


def cooldown_left(service: str) -> float:
    with closing(_throttle_db()) as db:
        row = db.execute("SELECT cool_until FROM throttle WHERE service=?", (service,)).fetchone()
    return max(0.0, (row[0] if row else 0.0) - time.time())


def start_cooldown(service: str, seconds: float) -> None:
    """Make every process fail fast on `service` for `seconds`."""
    with closing(_throttle_db()) as db:
        db.execute("INSERT INTO throttle (service, next_slot, cool_until) VALUES (?, 0, ?) "
                   "ON CONFLICT(service) DO UPDATE SET cool_until=excluded.cool_until",
                   (service, time.time() + seconds))


async def _wait_turn(service: str, min_interval: float) -> None:
    wait = await asyncio.to_thread(_reserve_slot, service, min_interval)
    if wait > 0:
        await asyncio.sleep(wait)
        left = await asyncio.to_thread(cooldown_left, service)  # a 429 may have arrived meanwhile
        if left:
            raise RateLimitedError(service, left)


def _retry_after(resp: httpx.Response) -> float | None:
    ra = resp.headers.get("retry-after")
    if not ra:
        return None
    try:
        return min(float(ra), 20.0)
    except ValueError:
        return None


async def get_json(url: str, **kw: Any) -> Any:
    return await request("GET", url, expect="json", **kw)


async def get_text(url: str, **kw: Any) -> str:
    return await request("GET", url, expect="text", **kw)
