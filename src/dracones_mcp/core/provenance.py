"""Provenance log: every tool call (ours and proxied) is appended to a JSONL file
together with the URLs it returned.

Why: the benchmarks score "no fabricated citations / quotes". With this log a
grader (or the agent itself, via `sources_retrieved`) can check that every
source cited in an answer was actually retrieved in the session.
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

URL_RE = re.compile(r"https?://[^\s\"'<>)\]}]+")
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


def recent_urls(session: str, limit: int = 100) -> list[dict[str, str]]:
    items = list(_session_urls.get(session, ()))[-limit:]
    return [{"tool": t, "url": u} for t, u in items]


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
            urls = extract_urls(text)
            sess = session_key(context.fastmcp_context)
            for u in urls:
                _session_urls[sess].append((name, u))
            record = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "session": sess,
                "tool": name,
                "args": args,
                "duration_s": round(time.time() - started, 3),
                "is_error": bool(error) or bool(getattr(result, "is_error", False)),
                "error": error,
                "result_chars": len(text),
                "urls": urls,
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
