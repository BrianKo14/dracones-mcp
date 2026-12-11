"""Gateway: mount vendor MCP servers behind Dracones MCP, so a client connects once.

Off by default. Enable with DRACONES_PROXIES=scite,consensus,apify,influencers_club,playwright,
paper_search,semantic_scholar (or `all`). A proxy that isn't configured is skipped with a note on stderr, and
the rest of the server keeps working.

Auth:
- OAuth vendors (Scite, Consensus, Influencers.club): run `uv run dracones-mcp auth <name>`
  once. A browser opens, you sign in, and the token is stored in ~/.dracones-mcp/oauth.
  We only mount OAuth proxies that have completed this step, so a tools/list call
  never blocks waiting for a browser login.
- Apify: APIFY_TOKEN (bearer). The actors exposed come from DRACONES_APIFY_ACTORS.
- Playwright: local `npx @playwright/mcp`, headed, with a persistent profile in
  ~/.dracones-mcp/browser-profile, so a human can log in to sites once and the agent
  reuses that session.
- paper_search / semantic_scholar: local `uvx paper-search-mcp` / `uvx s2-mcp-server`, no key
  needed (SEMANTIC_SCHOLAR_API_KEY is passed on if set; without it S2 rate-limits hard).
  Default allowlists keep only tools that work and add coverage; Sci-Hub and Google Scholar
  scraping are excluded.

Each proxy's tools are namespaced (scite_*, consensus_*, apify_*, influencers_club_*,
playwright_*, paper_search_*, s2_semantic_scholar_*) and can be cut down with DRACONES_PROXY_TOOLS_<NAME>=tool_a,tool_b
(upstream names).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastmcp import Client, FastMCP

from dracones_mcp.config import Settings

# Mount prefix when it differs from the proxy name (s2-mcp-server's tools already start
# with "semantic_scholar_", so the default would double it).
NAMESPACES = {"semantic_scholar": "s2"}

OAUTH_SERVERS = {
    "scite": "https://api.scite.ai/mcp",
    "consensus": "https://mcp.consensus.app/mcp",
    "influencers_club": "https://mcp-dashboard.influencers.club/mcp",
}


@dataclass
class ProxyStatus:
    name: str
    mounted: bool
    detail: str


def _log(msg: str) -> None:
    print(f"[dracones-mcp] {msg}", file=sys.stderr)


def oauth_dir(settings: Settings) -> Path:
    d = settings.data_dir / "oauth"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _oauth(settings: Settings, url: str) -> Any:
    from fastmcp.client.auth import OAuth
    from key_value.aio.stores.filetree import FileTreeStore

    store = FileTreeStore(data_directory=oauth_dir(settings) / "tokens")
    return OAuth(mcp_url=url, token_storage=store, client_name="Dracones MCP")


def oauth_client(settings: Settings, name: str) -> Client:
    url = OAUTH_SERVERS[name]
    return Client(url, auth=_oauth(settings, url))


def is_authorized(settings: Settings, name: str) -> bool:
    return _authed_marker(settings, name).exists()


def _authed_marker(settings: Settings, name: str) -> Path:
    return oauth_dir(settings) / f"{name}.ok"


def build_client(settings: Settings, name: str) -> tuple[Any | None, str]:
    """Return (client_or_config, detail). None means skip."""
    if name in OAUTH_SERVERS:
        if not _authed_marker(settings, name).exists():
            return None, f"not authorized yet. Run `uv run dracones-mcp auth {name}`."
        return oauth_client(settings, name), f"OAuth → {OAUTH_SERVERS[name]}"
    if name == "apify":
        if not settings.apify_token:
            return None, "APIFY_TOKEN not set."
        from fastmcp.client.transports import StreamableHttpTransport

        actors = ",".join(a.strip() for a in settings.apify_actors.split(",") if a.strip())
        url = f"https://mcp.apify.com/?tools={quote(actors, safe=',/')}"
        transport = StreamableHttpTransport(url, headers={"Authorization": f"Bearer {settings.apify_token}"})
        return Client(transport), f"Apify actors: {actors}"
    if name == "playwright":
        profile = settings.data_dir / "browser-profile"
        profile.mkdir(parents=True, exist_ok=True)
        cfg = {"mcpServers": {"playwright": {
            "command": "npx",
            "args": ["-y", settings.playwright_mcp_package, "--user-data-dir", str(profile)],
        }}}
        return cfg, f"local {settings.playwright_mcp_package} (profile {profile})"
    if name == "paper_search":
        cfg = {"mcpServers": {"paper_search": {
            "command": "uvx", "args": ["--with", "mcp<2", settings.paper_search_mcp_package],
        }}}
        return cfg, f"local uvx {settings.paper_search_mcp_package}"
    if name == "semantic_scholar":
        server: dict[str, Any] = {"command": "uvx", "args": [settings.semantic_scholar_mcp_package]}
        if settings.semantic_scholar_api_key:
            server["env"] = {"SEMANTIC_SCHOLAR_API_KEY": settings.semantic_scholar_api_key}
        return {"mcpServers": {"semantic_scholar": server}}, f"local uvx {settings.semantic_scholar_mcp_package}"
    return None, "unknown proxy name."


def mount_proxies(mcp: FastMCP, settings: Settings) -> list[ProxyStatus]:
    from fastmcp.server import create_proxy

    statuses: list[ProxyStatus] = []
    for name in sorted(settings.enabled_proxies):
        try:
            target, detail = build_client(settings, name)
            if target is None:
                statuses.append(ProxyStatus(name, False, detail))
                _log(f"proxy {name}: skipped ({detail})")
                continue
            # Locally launched servers (paper-search-mcp, s2-mcp-server, Playwright) only speak
            # the handshake-era protocol. By default the proxy mirrors the front client's era, so
            # a 2026-protocol client would reach them without `initialize` and every call fails.
            # "auto" lets each backend negotiate its own era. Client targets carry their own mode.
            mode = None if isinstance(target, Client) else "auto"
            proxy = create_proxy(target, name=f"{name}-proxy", mode=mode)
            allow = settings.proxy_allowlist(name)
            if allow:
                proxy.enable(names=allow, only=True)
            mcp.mount(proxy, namespace=NAMESPACES.get(name, name))
            statuses.append(ProxyStatus(name, True, detail))
            _log(f"proxy {name}: mounted ({detail})")
        except Exception as e:  # a broken vendor must never take the server down
            statuses.append(ProxyStatus(name, False, f"error: {e}"))
            _log(f"proxy {name}: failed to mount: {e}")
    return statuses


async def authorize(settings: Settings, name: str) -> int:
    """Interactive one-time OAuth for a vendor MCP server."""
    if name not in OAUTH_SERVERS:
        _log(f"{name} doesn't use OAuth. Options: {', '.join(OAUTH_SERVERS)}")
        return 2
    _log(f"Opening browser to authorize {name} ({OAUTH_SERVERS[name]})…")
    async with oauth_client(settings, name) as client:
        tools = await client.list_tools()
    _authed_marker(settings, name).write_text("ok")
    _log(f"Authorized {name}: {len(tools)} tools available: {', '.join(t.name for t in tools[:30])}")
    _log(f"Add '{name}' to DRACONES_PROXIES to mount it.")
    return 0
