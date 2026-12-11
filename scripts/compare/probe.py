"""Launch the Dracones MCP exactly as the compare arms do and report what it exposes.

    uv run python scripts/compare/probe.py      # prints one JSON object

Reports the tools (with toolset tags), which services have keys (booleans only:
key values are never printed), proxy status, optional extras, and spend limits.
Used by the compare web UI's "MCP" panel.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from dotenv import dotenv_values
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from server import MCP_CMD  # noqa: E402  (same launch command as the arms)

from dracones_mcp.config import ALL_PROXIES, ALL_TOOLSETS, HOME_DIR, Settings  # noqa: E402
from dracones_mcp.proxies import NAMESPACES, is_authorized  # noqa: E402

# (id, name, kind, env vars (any one is enough), tools that need it, one-line description)
SERVICES = [
    ("xai", "xAI / Grok", "paid", ["XAI_API_KEY"], ["x_search"],
     "Searches X/Twitter posts through Grok."),
    ("scrapecreators", "ScrapeCreators", "paid", ["SCRAPECREATORS_API_KEY"],
     ["social_fetch", "social_comments", "creator_snapshot"],
     "Pulls posts, comments and profiles from TikTok, Instagram, Reddit and more."),
    ("edsl", "Expected Parrot (EDSL)", "paid", ["EXPECTED_PARROT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"],
     ["survey_simulate", "survey_label"], "Runs surveys on simulated respondents (LLM personas)."),
    ("paperqa", "PaperQA2 LLM", "paid", ["PQA_LLM"], ["paperqa_ask"],
     "The LLM PaperQA2 uses to read PDFs and answer questions about them."),
    ("openalex", "OpenAlex", "optional key", ["OPENALEX_API_KEY"],
     ["papers_search", "paper", "verify_citation"],
     "Free catalog of ~250M papers, the main paper source. A key raises rate limits."),
    ("semantic_scholar", "Semantic Scholar", "optional key", ["SEMANTIC_SCHOLAR_API_KEY"], [],
     "Paper ranking and full-text snippet search. A key raises rate limits."),
    ("crossref", "Crossref polite pool", "optional key", ["DRACONES_CONTACT_EMAIL"], [],
     "DOI lookups for citation checks. An email gets faster, more reliable access."),
]
# (name, module, tools, one-line description)
EXTRAS = [("edsl", "edsl", ["survey_simulate", "survey_label"], "Library behind the simulated surveys."),
          ("paperqa", "paperqa", ["paperqa_ask", "paper_download"], "PaperQA2: answers questions from PDFs without filling the agent's context."),
          ("whisper", "faster_whisper", ["video_transcript"], "Local speech-to-text fallback in video_transcript for audio and video without captions.")]
PROXY_ABOUT = {
    "scite": "Shows which papers support or dispute a claim, using full texts.",
    "consensus": "Paper index built to answer claim-level questions.",
    "apify": "Ready-made scrapers for sites with no API.",
    "influencers_club": "Database of millions of creators with audience stats.",
    "playwright": "Drives a real browser for pages simple fetches can't read.",
    "paper_search": "Extra paper indexes: PubMed, Europe PMC, DOAJ, OpenAIRE, arXiv.",
    "semantic_scholar": "Full-text snippets, exact title match and paper recommendations.",
}
PROXY_AUTH = {"apify": "APIFY_TOKEN", "scite": "oauth", "consensus": "oauth", "influencers_club": "oauth"}


def env_view() -> dict[str, str]:
    """What the MCP process will see: its .env files, overridden by the real environment."""
    values: dict[str, str] = {}
    for path in (HOME_DIR / ".env", REPO / ".env"):
        if path.exists():
            values.update({k: v for k, v in dotenv_values(path).items() if v})
    values.update({k: v for k, v in os.environ.items() if v})
    return values


async def list_tools(log: Path) -> tuple[list, float]:
    started = time.time()
    with log.open("w") as fh:
        transport = StdioTransport(command=MCP_CMD[0], args=MCP_CMD[1:], cwd=str(REPO), log_file=fh)
        async with Client(transport) as client:
            tools = await client.list_tools()
    return tools, time.time() - started


def main() -> None:
    os.chdir(REPO)
    settings = Settings()
    env = env_view()
    out: dict = {"checked_at": time.time(), "ok": True, "error": ""}
    log = Path(tempfile.mkstemp(prefix="dracones-probe-", suffix=".log")[1])
    tools = []
    try:
        tools, elapsed = asyncio.run(asyncio.wait_for(list_tools(log), 60))
        out["startup_s"] = round(elapsed, 1)
    except Exception as e:  # report, don't crash: the panel shows it
        out.update(ok=False, error=f"{type(e).__name__}: {e}")
    stderr = log.read_text(errors="replace") if log.exists() else ""
    log.unlink(missing_ok=True)
    if not out["ok"]:
        out["stderr"] = "\n".join(stderr.strip().splitlines()[-15:])

    out["tools"] = []
    for t in tools:
        tags = ((t.meta or {}).get("fastmcp") or {}).get("tags") or []
        out["tools"].append({"name": t.name, "toolset": tags[0] if tags else "proxied",
                             "description": (t.description or "").strip().split("\n")[0][:240]})
    names = {t["name"] for t in out["tools"]}

    out["toolsets"] = [{"name": ts, "enabled": ts in settings.enabled_toolsets,
                        "tools": sum(1 for t in out["tools"] if t["toolset"] == ts)} for ts in ALL_TOOLSETS]

    out["services"] = []
    for sid, name, kind, keys, used_by, about in SERVICES:
        set_keys = [k for k in keys if env.get(k)]
        out["services"].append({"id": sid, "name": name, "kind": kind, "about": about, "env": keys, "set": set_keys,
                                "configured": bool(set_keys), "tools": [t for t in used_by if t in names],
                                # Set in the shell that started the compare UI: beats .env, so the UI can't change it.
                                "from_shell": [k for k in keys if os.environ.get(k)],
                                "secret": [k for k in keys if k.endswith(("_KEY", "_TOKEN"))]})

    proxy_log = dict(re.findall(r"\[dracones-mcp\] proxy (\w+): (.+)", stderr))
    out["proxies"] = []
    for p in ALL_PROXIES:
        prefix = NAMESPACES.get(p, p) + "_"
        n = sum(1 for t in names if t.startswith(prefix))
        enabled = p in settings.enabled_proxies
        status = "off" if not enabled else ("connected" if n else "not connected")
        auth = PROXY_AUTH.get(p, "none")
        ready = (is_authorized(settings, p) if auth == "oauth" else bool(env.get(auth)) if auth != "none" else True)
        out["proxies"].append({"name": p, "about": PROXY_ABOUT.get(p, ""), "enabled": enabled, "status": status, "tools": n,
                               "detail": proxy_log.get(p, ""), "auth": auth, "auth_ready": ready})
    out["proxies_from_shell"] = bool(os.environ.get("DRACONES_PROXIES"))

    out["extras"] = [{"name": n, "about": about, "installed": importlib.util.find_spec(mod) is not None, "tools": used}
                     for n, mod, used, about in EXTRAS]
    out["limits"] = {"cost_confirm_usd": settings.cost_confirm_usd, "session_budget_usd": settings.session_budget_usd}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
