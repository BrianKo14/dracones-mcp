"""Dracones MCP server: build, configure, run.

    uv run dracones-mcp                  # stdio (what MCP clients launch)
    uv run dracones-mcp list-tools       # what's exposed with the current config
    uv run dracones-mcp auth scite       # one-time OAuth for a proxied vendor
    uv run dracones-mcp --transport http --port 8765   # optional local HTTP
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from fastmcp import FastMCP

from dracones_mcp.config import ALL_TOOLSETS, Settings, get_settings
from dracones_mcp.core.cost import CostGuardMiddleware
from dracones_mcp.core.provenance import ProvenanceMiddleware

INSTRUCTIONS = """\
Dracones MCP: research, social-listening, influencer and survey tools for an AI-safety
communications lab that tests messages on US audiences and scales the ones that work.

How to work:
1. For multi-step tasks, read the matching playbook first: get_guide() lists them.
   If you're unsure where evidence lives, call find_sources(topic). To search inside AI-safety
   orgs and pollsters (AIPI, Pew, Gallup, YouGov, FLI, CAIS, Epoch…) use org_search; for
   LessWrong and the EA Forum (a separate site) use forum_search(site="both").
2. Prefer primary sources. Before presenting a quote as verbatim, run verify_quote.
   Before citing a paper, make sure it came from a tool result (verify_citation if unsure).
   sources_retrieved lists the URLs tools opened or returned this session (not links seen inside pages).
3. Paid tools (x_search, social_*, creator_snapshot, survey_*, apify_*) may ask the user
   to approve spending. If a result says HUMAN_ACTION_REQUIRED, ask the user in chat and
   follow how_to_resume. Never approve spending or invent a human's answer yourself.
4. If a site shows a login, paywall or bot wall, don't try to bypass it. Call request_human.
5. Simulated survey respondents (survey_simulate) only screen ideas. Label them as simulated.
6. The registry (find_sources, org_search) covers known sources. It's a starting point, not the
   limit: if results are thin or the question is broader, use your own web search or news_search
   too, and say where you looked.
"""


def build_server(settings: Settings | None = None) -> FastMCP:
    settings = settings or get_settings()
    mcp = FastMCP(
        name="dracones",
        instructions=INSTRUCTIONS,
        version="0.1.0",
        middleware=[ProvenanceMiddleware(), CostGuardMiddleware()],
    )

    from dracones_mcp.tools import (core_tools, forums, media, orgs, paperqa_tools, papers, service_tools,
                                    social, surveys)

    core_tools.register(mcp)
    service_tools.register(mcp)
    forums.register(mcp)
    orgs.register(mcp)
    papers.register(mcp)
    paperqa_tools.register(mcp)
    media.register(mcp)
    social.register(mcp)
    surveys.register(mcp)
    _register_resources_and_prompts(mcp)

    disabled = set(ALL_TOOLSETS) - settings.enabled_toolsets
    if disabled:
        mcp.disable(tags=disabled)

    if settings.enabled_proxies:
        from dracones_mcp.proxies import mount_proxies

        mount_proxies(mcp, settings)
    return mcp


def _register_resources_and_prompts(mcp: FastMCP) -> None:
    from dracones_mcp.tools.core_tools import list_guides, read_guide
    from importlib import resources

    @mcp.resource("dracones://sources", mime_type="application/yaml", tags={"core"})
    def sources_resource() -> str:
        """Curated map of AI-safety, polling, research, legislation, news and marketing sources."""
        return (resources.files("dracones_mcp") / "data" / "sources.yaml").read_text("utf-8")

    @mcp.resource("dracones://guides/{name}", mime_type="text/markdown", tags={"core"})
    def guide_resource(name: str) -> str:
        """A Dracones task playbook."""
        return read_guide(name)

    # One prompt per playbook. In Claude these show up as slash commands.
    for name, title in list_guides().items():
        _add_playbook_prompt(mcp, name, title)


def _add_playbook_prompt(mcp: FastMCP, name: str, title: str) -> None:
    from dracones_mcp.tools.core_tools import read_guide

    def playbook(task: str) -> str:
        return f"{read_guide(name)}\n\n---\nTask: {task}\nFollow the playbook above using the Dracones tools."

    mcp.prompt(name=f"playbook_{name.replace('-', '_')}", description=f"Playbook: {title}", tags={"core"})(playbook)


async def _list_tools(settings: Settings) -> int:
    mcp = build_server(settings)
    tools = await mcp.list_tools()
    by_set: dict[str, list[str]] = {}
    for t in tools:
        tag = next(iter(sorted(t.tags or {"proxied"})))
        by_set.setdefault(tag, []).append(t.name)
    for k in sorted(by_set):
        print(f"{k} ({len(by_set[k])}): {', '.join(sorted(by_set[k]))}")
    print(f"TOTAL: {len(tools)} tools")
    return 0


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="dracones-mcp", description="Dracones MCP server")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="Run the server (default)")
    a = sub.add_parser("auth", help="One-time OAuth for a proxied vendor (scite, consensus, influencers_club)")
    a.add_argument("name")
    sub.add_parser("list-tools", help="Print the tools exposed with the current configuration")
    p.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args(argv)
    settings = get_settings()

    if args.cmd == "auth":
        from dracones_mcp.proxies import authorize

        sys.exit(asyncio.run(authorize(settings, args.name)))
    if args.cmd == "list-tools":
        sys.exit(asyncio.run(_list_tools(settings)))

    mcp = build_server(settings)
    if args.transport == "http":
        mcp.run(transport="http", host=args.host, port=args.port, show_banner=False)
    else:
        mcp.run(show_banner=False)


if __name__ == "__main__":
    main()
