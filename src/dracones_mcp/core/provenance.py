"""Provenance log: every tool call (ours and proxied) is appended to a JSONL file
together with the URLs it returned.

Why: the benchmarks score "no fabricated citations / quotes". With this log a
grader (or the agent itself, via `sources_retrieved`) can check that every
source cited in an answer was actually retrieved in the session.

Two kinds of URL per call:
- `urls` (retrieved): the URLs a tool opened (URL arguments) or returned as results
  (fields whose whole value is a URL, e.g. a search hit's `url` or a paper's `oa_pdf`).
  Only these feed `sources_retrieved`.
- `linked_urls`: links that merely appear inside returned text (a fetched page's body,
  a transcript). Logged for graders, but nobody opened them, so they don't count.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

from fastmcp.server.middleware import Middleware, MiddlewareContext

from dracones_mcp.config import get_settings
from dracones_mcp.core import coverage

# Backslash is excluded so JSON escapes (a "\n" after a URL in serialized output) don't stick to it.
URL_RE = re.compile(r"https?://[^\s\"'<>)\]}\\]+")
MAX_URLS_PER_CALL = 200

# session id -> recent (tool, url) pairs, for the `sources_retrieved` tool
_session_urls: dict[str, deque[tuple[str, str]]] = defaultdict(lambda: deque(maxlen=2000))


_PROCESS_SESSION = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")


def session_key(fastmcp_context: Any = None) -> str:
    """Key for per-session state (spend, retrieved URLs).

    On the 2026-07-28 protocol, MCP is stateless and `ctx.session_id` changes on
    every request. A local stdio server is launched once per client conversation
    and app, so we scope "session" to the server process instead.
    """
    return _PROCESS_SESSION


def extract_urls(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for m in URL_RE.findall(text):
        url = m.rstrip(".,;:")
        if url not in seen:
            seen[url] = None
        if len(seen) >= MAX_URLS_PER_CALL:
            break
    return list(seen)


_WHOLE_URL_RE = re.compile(r"https?://\S+")
# Tools whose output only echoes earlier results: recording it would just churn the buffer.
_SKIP_TOOLS = {"sources_retrieved", "research_coverage"}


def _whole_url(value: Any) -> str | None:
    if isinstance(value, str):
        v = value.strip()
        if _WHOLE_URL_RE.fullmatch(v):
            return v.rstrip(".,;:")
    return None


# Links a page points to but nobody opened yet: not retrieved, so not citable.
_UNOPENED_KEYS = {"primary_documents", "unread_primary_documents", "charts_not_shown", "images_not_shown"}


def _collect_whole_urls(obj: Any, out: dict[str, None]) -> None:
    """Collect string values that are entirely a URL. URLs embedded in prose are skipped."""
    if len(out) >= MAX_URLS_PER_CALL:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _UNOPENED_KEYS:
                continue
            _collect_whole_urls(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_whole_urls(v, out)
    elif (u := _whole_url(obj)) is not None:
        out[u] = None


def retrieved_urls(args: dict[str, Any], result: Any) -> list[str]:
    """URLs a successful call opened or returned as results (see module docstring)."""
    found: dict[str, None] = {}
    for v in args.values():  # the page/video/post the tool was asked to open
        if (u := _whole_url(v)) is not None:
            found[u] = None
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict) and set(sc) == {"result"} and isinstance(sc["result"], str):
        sc = None  # a wrapped plain-text result: handled below
    if sc:
        _collect_whole_urls(sc, found)
    else:
        # Text-only results (markdown hit lists, proxied tools): no structure to tell
        # result links from body links, so take every URL in the text.
        for u in extract_urls(_result_text(result)):
            found[u] = None
    return list(found)[:MAX_URLS_PER_CALL]


def _result_text(result: Any) -> str:
    parts: list[str] = []
    try:
        for block in getattr(result, "content", None) or []:
            t = getattr(block, "text", None)
            if t:
                parts.append(t)
        sc = getattr(result, "structured_content", None)
        if sc:
            parts.append(json.dumps(sc, default=str))
    except Exception:
        pass
    return "\n".join(parts)


def recent_urls(session: str, limit: int = 100) -> tuple[dict[str, list[str]], int]:
    """The `limit` most recently retrieved distinct URLs, grouped by the first tool
    that returned each. Also returns the total number of distinct URLs."""
    first_tool: dict[str, str] = {}
    for tool, url in _session_urls.get(session, ()):
        first_tool.setdefault(url, tool)
    latest: dict[str, None] = {}
    for _, url in reversed(_session_urls.get(session, ())):
        latest.setdefault(url, None)
    keep = list(latest)[:limit][::-1]  # most recent `limit`, back in retrieval order
    by_tool: dict[str, list[str]] = {}
    for url in keep:
        by_tool.setdefault(first_tool[url], []).append(url)
    return by_tool, len(first_tool)


class ProvenanceMiddleware(Middleware):
    async def on_call_tool(self, context: MiddlewareContext, call_next):
        started = time.time()
        params = context.message
        name = getattr(params, "name", "?")
        args = getattr(params, "arguments", None) or {}
        error: str | None = None
        result = None
        try:
            result = await call_next(context)
            return result
        except Exception as e:  # logged, then re-raised
            error = f"{type(e).__name__}: {e}"
            raise
        finally:
            text = _result_text(result) if result is not None else ""
            failed = bool(error) or bool(getattr(result, "is_error", False))
            # A failed call (bot wall, spend prompt, timeout) retrieved nothing, even if
            # its message names a URL.
            urls = [] if failed or result is None else retrieved_urls(args, result)
            seen = set(urls)
            linked = [u for u in extract_urls(text) if u not in seen]
            sess = session_key(context.fastmcp_context)
            if name not in _SKIP_TOOLS:
                for u in urls:
                    _session_urls[sess].append((name, u))
            coverage.record(sess, name, args, getattr(result, "structured_content", None), failed)
            record = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "session": sess,
                "tool": name,
                "args": args,
                "duration_s": round(time.time() - started, 3),
                "is_error": failed,
                "error": error,
                "result_chars": len(text),
                "urls": urls,
                "linked_urls": linked,
            }
            _write(record)


def _write(record: dict[str, Any]) -> None:
    try:
        log_dir = get_settings().log_dir
        log_dir.mkdir(parents=True, exist_ok=True)
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with open(log_dir / f"{day}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        pass  # logging must never break a tool call
