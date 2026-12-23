"""Shared HTTP plumbing: one async client, retries with backoff, an on-disk cache,
and detection of bot walls (so tools can hand off to a human instead of failing
silently)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import ssl
import threading
import time
import zlib
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import httpx
import truststore
from fastmcp.exceptions import ToolError

from dracones_mcp.config import get_settings

USER_AGENT = "dracones-mcp/0.1 (research assistant for AI-safety communications)"
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
RETRY_STATUS = {429, 500, 502, 503, 504}

# Markers of interstitial bot checks. When we see one we stop: we never try to
# evade it. The tool reports it so the agent can ask a human or use the browser.
_BOT_WALL_MARKERS = (
    "Vercel Security Checkpoint",
    "<title>Just a moment...",
    "Please verify you are a human",
)
# These scripts also load on ordinary pages of sites behind Cloudflare / DataDome, so they
# only mean a wall when the site also answered with an error status.
_BOT_WALL_MARKERS_ON_ERROR = (
    "Just a moment...",
    "cf-browser-verification",
    "challenge-platform",
    "captcha-delivery",
    "Attention Required! | Cloudflare",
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


# What to do when a site won't serve scripts. Shared by the bot-wall and 403 messages.
WAYS_AROUND = (
    "Don't try to bypass it. Options: (1) find the same content elsewhere with your own web search "
    "(the press release, a wire copy, the PDF, the author's site) or your client's own page reader; "
    "(2) for a paper, paper(<doi>) gives an open-access copy when one exists; (3) if it matters, "
    "request_human, or the browser toolset (DRACONES_PROXIES=playwright) with a human logged in."
)


class BlockedError(ToolError):
    """The site served a bot wall / login wall. Needs a human or the browser toolset."""

    def __init__(self, url: str, detail: str = ""):
        super().__init__(f"Blocked by an anti-bot or login wall at {url}. {detail} {WAYS_AROUND}")


class UpstreamError(ToolError):
    """`status` is the HTTP status when the service answered with an error."""

    def __init__(self, message: str = "", status: int | None = None):
        self.status = status
        super().__init__(message)


class RefusedError(UpstreamError):
    """A website answered 401/403 to a script, with no API key involved."""


class UnreachableError(UpstreamError):
    """The service is down or overloaded (no connection, or 429/5xx after all retries),
    as opposed to rejecting the request. Callers with a mirror can fall back on this."""


class BusyError(UnreachableError):
    """Our own queue for a one-at-a-time service is too long to wait in."""


class RateLimitedError(UnreachableError):
    """The service answered 429, or is in a cooldown some process on this machine
    recorded after a 429. `retry_in` is the seconds left (0 if unknown)."""

    def __init__(self, service: str, retry_in: float = 0.0, detail: str = ""):
        self.service = service
        self.retry_in = max(0.0, retry_in)
        when = f"in about {int(self.retry_in) + 1} s" if self.retry_in else "later"
        msg = f"{service} is rate-limiting this IP (HTTP 429); retry {when}."
        super().__init__(f"{msg} {detail}".strip(), 429)


def looks_like_bot_wall(text: str, status: int = 200) -> bool:
    head = text[:6000]
    markers = _BOT_WALL_MARKERS + (_BOT_WALL_MARKERS_ON_ERROR if status >= 400 else ())
    return any(m in head for m in markers)


def challenged(resp: httpx.Response) -> bool:
    """AWS WAF answers scripts with an empty 202 (or 405) and this header: a wall that looks like success."""
    return resp.headers.get("x-amzn-waf-action", "").lower() in ("challenge", "captcha")


def _error_summary(text: str, limit: int = 300) -> str:
    """The useful part of an error body: an HTML page's title, or the start of the text."""
    head = text[:4000].lstrip("\ufeff \r\n\t")
    if re.search(r"<(!doctype|html|head|title|body|\?xml)\b", head, re.IGNORECASE):
        m = re.search(r"<title[^>]*>([^<]*)", text[:20_000], re.IGNORECASE)
        title = " ".join(m.group(1).split()) if m else ""
        return f"Page title: {title[:120]!r}." if title else ""
    return head[:limit]


def _status_error(service: str, status: int, text: str, url: str, keyed: bool) -> ToolError:
    """The exception for an HTTP error answer. `keyed`: we sent an API key."""
    if looks_like_bot_wall(text, status):
        return BlockedError(url)
    detail = _error_summary(text)
    if status in (401, 403):
        if keyed:
            return UpstreamError(f"{service} refused the request ({status}). Check the API key/plan. "
                                 f"Response: {detail}", status)
        why = "asks for a login" if status == 401 else "refuses automated requests, or the page isn't public"
        return RefusedError(f"{service} returned HTTP {status}: it {why}. This is the site's choice, not an "
                            f"API-key or server problem, and retrying won't help. {WAYS_AROUND}", status)
    if status == 429:
        return RateLimitedError(service, 0, detail)
    if status in RETRY_STATUS:
        return UnreachableError(f"{service} returned HTTP {status}: {detail}", status)
    return UpstreamError(f"{service} returned HTTP {status}: {detail}", status)


# ---------------------------------------------------------------------------
# Cache (sqlite, thread-safe enough for a single local server process). Text and JSON
# only: PDFs and other binaries are files (core/pdf.py).
# ---------------------------------------------------------------------------
_ROW_FORMAT = "z1:"  # key prefix: older code sharing the file can't read compressed rows, so it must miss them
_COMPRESS_OVER = 2_000
_MAX_VALUE = 20_000_000  # characters; anything bigger isn't worth keeping
_PURGE_EVERY = 200  # writes
_VACUUM_OVER = 50_000_000  # bytes of free pages before the file is worth shrinking


class _Cache:
    """Values are JSON, zlib-compressed when long. Expired rows are deleted when the cache
    is opened and every few hundred writes, and the file is shrunk if that frees a lot.

    It's only a cache: when the file is locked (another process purging it) reads miss and
    writes are skipped, and the tool call goes on."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._writes = 0

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            path = get_settings().cache_path
            path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(path), check_same_thread=False)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, v TEXT, exp REAL)"
            )
            self._schedule_purge(path)
        return self._conn

    @staticmethod
    def _schedule_purge(path: Any) -> None:
        """Small files are purged right here; a big one in the background, so the first
        tool call doesn't wait for it."""
        try:
            small = path.stat().st_size < 5_000_000
        except OSError:
            return
        if small:
            purge_expired(str(path))
        else:
            threading.Thread(target=purge_expired, args=(str(path),), daemon=True).start()

    def get(self, key: str) -> Any | None:
        try:
            with self._lock:
                row = self._db().execute("SELECT v, exp FROM cache WHERE k=?", (_ROW_FORMAT + key,)).fetchone()
        except sqlite3.OperationalError:
            return None
        if not row:
            return None
        v, exp = row
        if exp and exp < time.time():
            return None
        try:
            return json.loads(zlib.decompress(v) if isinstance(v, bytes) else v)
        except (ValueError, zlib.error):
            return None

    def set(self, key: str, value: Any, ttl: float) -> None:
        raw: str | bytes = json.dumps(value)
        if len(raw) > _MAX_VALUE:
            return
        if len(raw) > _COMPRESS_OVER:
            raw = zlib.compress(raw.encode(), 6)
        with self._lock:
            try:
                self._db().execute(
                    "INSERT OR REPLACE INTO cache (k, v, exp) VALUES (?, ?, ?)",
                    (_ROW_FORMAT + key, raw, time.time() + ttl),
                )
                self._db().commit()
            except sqlite3.OperationalError:
                return
            self._writes += 1
            if self._writes % _PURGE_EVERY == 0:
                self._schedule_purge(get_settings().cache_path)

    def reset(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
            self._conn = None


cache = _Cache()


def purge_expired(path: str) -> None:
    """Delete expired rows (nothing can read them any more) and shrink the file if that
    leaves a lot of empty space. Other server processes may hold the file: then skip."""
    try:
        with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as db:
            db.execute("DELETE FROM cache WHERE exp < ?", (time.time(),))
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            if free * db.execute("PRAGMA page_size").fetchone()[0] > _VACUUM_OVER:
                db.execute("VACUUM")
    except sqlite3.Error:
        pass  # busy, or the table isn't there yet: the next purge gets it


_inflight: dict[tuple[int, str], asyncio.Future[Any]] = {}


async def single_flight(key: str, make: Callable[[], Awaitable[Any]]) -> Any:
    """Run make() once for all concurrent callers with the same key: three parallel reads
    of one PDF must not download it three times."""
    k = (id(asyncio.get_running_loop()), key)
    fut = _inflight.get(k)
    if fut is None:
        fut = asyncio.ensure_future(make())
        _inflight[k] = fut

        def done(f: asyncio.Future[Any]) -> None:
            _inflight.pop(k, None)
            if not f.cancelled():
                f.exception()  # mark as seen, in case every caller has gone

        fut.add_done_callback(done)
    return await asyncio.shield(fut)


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
            # The system trust store also finds intermediate certificates that sites forget
            # to send (common on .edu/.gov). Certificates are still verified.
            verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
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
    retry_timeouts: bool = True,
    max_wait: float | None = None,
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
    `retry_timeouts=False`: a timeout is final. For slow paid calls, where a retry doubles
    both the wait and the bill.
    `max_wait`: one request at a time for this service, with `min_interval` counted from the end
    of the previous one, and at most this many seconds in the queue (then BusyError). For GDELT,
    which can take 20 s to answer and counts its interval from there.
    """
    params = {k: v for k, v in (params or {}).items() if v is not None}
    headers_sig = ",".join(sorted((headers or {}).keys()))  # never cache secrets themselves
    keyed = "api_key" in params or any(h.lower() in ("authorization", "x-api-key") for h in headers or {})
    key = _cache_key(method, url, params, json_body, headers_sig) if cache_ttl else None
    if key:
        hit = cache.get(key)
        if hit is not None:
            return hit

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        serial = max_wait is not None
        if min_interval or cooldown:
            lease = (timeout or 60.0) + min_interval if serial else min_interval
            await _wait_turn(service, lease, max_wait)
        try:
            try:
                resp = await client().request(
                    method,
                    url,
                    params=params or None,  # empty dict would wipe the URL's own query string
                    json=json_body,
                    headers=headers,
                    timeout=timeout or DEFAULT_TIMEOUT,
                )
            finally:
                if serial:  # also when it failed or the caller gave up
                    _free_slot(service, min_interval)
        except httpx.HTTPError as e:  # network-level
            last_exc = e
            if attempt >= retries or (isinstance(e, httpx.TimeoutException) and not retry_timeouts):
                break
            await asyncio.sleep(max(retry_wait, min(2**attempt, 8)))
            continue

        limited = resp.status_code == 429 or bool(
            limited_marker and resp.text.lstrip().startswith(limited_marker))
        if limited and cooldown:
            wait = max(cooldown, _retry_after(resp) or 0)
            start_cooldown(service, wait)
            raise RateLimitedError(service, wait, resp.text[:200])
        walled = looks_like_bot_wall(resp.text, resp.status_code)  # a wall won't fall on retry
        if (limited or resp.status_code in RETRY_STATUS) and attempt < retries and not walled:
            wait = max(retry_wait, _retry_after(resp) or min(2**attempt, 8))
            await asyncio.sleep(wait)
            continue

        text = resp.text
        if limited and not looks_like_bot_wall(text, resp.status_code):
            raise RateLimitedError(service, _retry_after(resp) or 0, _error_summary(text))
        if challenged(resp):
            raise BlockedError(str(resp.url))
        if resp.status_code >= 400 or looks_like_bot_wall(text, resp.status_code):
            raise _status_error(service, resp.status_code, text, str(resp.url), keyed)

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
        f"{service} unreachable after {attempt + 1} attempt{'s' if attempt else ''}: "
        f"{type(last_exc).__name__}: {last_exc}"
    )


# ---------------------------------------------------------------------------
# Web pages and files (fetch_page). APIs go through request().
# ---------------------------------------------------------------------------
PAGE_DEADLINE_S = 35.0
FILE_DEADLINE_S = 150.0  # PDFs and other files, once they start arriving
MAX_DOWNLOAD = 150_000_000


@dataclass
class Raw:
    url: str  # after redirects
    content_type: str
    content: bytes
    charset: str | None = None  # from the Content-Type header

    @property
    def text(self) -> str:
        enc = self.charset
        if not enc and (m := re.search(rb"<meta[^>]{0,80}charset=[\"']?([\w-]+)", self.content[:3000], re.IGNORECASE)):
            enc = m.group(1).decode()
        try:
            return self.content.decode(enc or "utf-8", errors="replace")
        except LookupError:  # a charset name nobody knows
            return self.content.decode("utf-8", errors="replace")


async def fetch_raw(url: str) -> Raw:
    """Download a page or file. One retry on connection trouble, and a total time limit, so
    a dead site costs seconds and not a minute. Never cached here."""
    if not re.match(r"https?://[^/\s]+", url, re.IGNORECASE):
        raise UpstreamError(f"Not a web address: {url[:200]!r}. fetch_page needs a full http(s):// URL "
                            "(it can't read local files).")
    host = httpx.URL(url).host
    timeout = httpx.Timeout(20.0, connect=8.0)
    loop = asyncio.get_running_loop()
    last = ""
    for attempt in range(2):
        try:
            async with asyncio.timeout(PAGE_DEADLINE_S) as limit:
                async with client().stream("GET", url, timeout=timeout) as resp:
                    ctype = resp.headers.get("content-type", "").lower()
                    if resp.status_code < 400 and "html" not in ctype and "text/" not in ctype:
                        limit.reschedule(loop.time() + FILE_DEADLINE_S)
                    chunks, size = [], 0
                    async for chunk in resp.aiter_bytes():
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise UpstreamError(f"{host}: the file is over {MAX_DOWNLOAD // 1_000_000} MB; not read.")
                    raw = Raw(str(resp.url), ctype, b"".join(chunks), resp.charset_encoding)
                    status, retry_after = resp.status_code, _retry_after(resp)
                    wall = challenged(resp)
        except TimeoutError:
            last = f"no complete answer within {PAGE_DEADLINE_S:.0f} s"
            break
        except httpx.HTTPError as e:
            last = f"{type(e).__name__}: {e}".rstrip(": ")
            if isinstance(e, httpx.ReadTimeout):
                break
            await asyncio.sleep(1)
            continue
        if wall:
            raise BlockedError(raw.url)
        if status in RETRY_STATUS and attempt == 0 and not looks_like_bot_wall(raw.text, status):
            await asyncio.sleep(min(retry_after or 1.5, 8))
            continue
        if status in (404, 410):
            raise UpstreamError(
                f"{host} returned HTTP {status}: there's no page at this address. {_error_summary(raw.text)} "
                "If the URL was a guess, search for the page instead (web search, or org_search for known orgs). "
                f"If it used to exist, try fetch_page('https://web.archive.org/web/{url}').", status)
        if status >= 400 or (not raw.content.startswith(b"%PDF") and looks_like_bot_wall(raw.text, status)):
            raise _status_error(host, status, raw.text, raw.url, keyed=False)
        if not raw.content.strip():
            raise UpstreamError(f"{host} answered HTTP {status} with an empty page: nothing was read. Sites do this to "
                                "scripts, and for pages that need a browser. Look for another copy with your own web "
                                "search, or open it in a browser.", status)
        return raw
    raise UnreachableError(f"{host} is unreachable ({last}). The site may be down or the address wrong. "
                           "Don't keep retrying: look for another copy with your own web search.")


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


def _take_slot(service: str, lease: float) -> float:
    """For one-at-a-time services: take the slot if it's free (0), else the seconds until it is.
    The lease ends by itself, so a process that dies doesn't block the others."""
    with closing(_throttle_db()) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            next_slot, cool_until = db.execute("SELECT next_slot, cool_until FROM throttle WHERE service=?",
                                               (service,)).fetchone() or (0.0, 0.0)
            now = time.time()
            if cool_until > now:
                raise RateLimitedError(service, cool_until - now)
            if next_slot > now:
                return next_slot - now
            db.execute("INSERT INTO throttle (service, next_slot, cool_until) VALUES (?, ?, 0) "
                       "ON CONFLICT(service) DO UPDATE SET next_slot=excluded.next_slot", (service, now + lease))
            return 0.0
        finally:
            db.execute("COMMIT")


def _free_slot(service: str, min_interval: float) -> None:
    with closing(_throttle_db()) as db:
        db.execute("UPDATE throttle SET next_slot=? WHERE service=?", (time.time() + min_interval, service))


async def _wait_turn(service: str, min_interval: float, max_wait: float | None = None) -> None:
    if max_wait is not None:
        give_up = time.monotonic() + max_wait
        while (wait := await asyncio.to_thread(_take_slot, service, min_interval)) > 0:
            if time.monotonic() >= give_up:
                raise BusyError(f"{service} takes one request at a time and others are queued")
            await asyncio.sleep(min(wait, 1.0))
        return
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
