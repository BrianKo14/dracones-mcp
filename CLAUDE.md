Dracones is a communications lab that builds public support for US legislation reducing catastrophic risk from AI. It runs many small, cheap message tests aimed at specific target groups fo Americans, then scales the ones that measurably change minds into large-budget campaigns. We're currently testing and aiding LLMs to perform many of the tasks necessary to support this pipeline.

Rough task goals for the benchmarks: https://app.notion.com/p/brko/Task-definitions-42321211c5f38038b336f2f1b65278aa

## Claude's notes to self

Feel free to edit this file to keep track of what you're doing.

A local (stdio) MCP server, Python 3.12 + FastMCP 4.2 + uv. The README has the full toolset docs. Keep its "Toolsets" section up to date whenever tools change: the team builds on it.

- Run: `uv run dracones-mcp` · list tools: `uv run dracones-mcp list-tools` · tests: `uv run pytest` (offline), `uv run pytest -m live`.
- A/B web UI (Claude Code / Codex, with vs without the MCP, clean env): `uv run python scripts/compare/server.py`. To isolate Claude: `--safe-mode` also drops `--mcp-config` servers, so use `--setting-sources ""` + `--strict-mcp-config` instead. A separate `CLAUDE_CONFIG_DIR` loses the OAuth login. For Codex, `--ignore-user-config` still loads ChatGPT account apps, so also pass `--disable apps`. Codex answers are short by default (GPT models ship `default_verbosity: low`, and effort doesn't change length); the composer has a Codex verbosity picker (`-c model_verbosity=…`).
- Toolsets (tags): core, aisafety, research, media, social, surveys. There are 23 tools by default (2026-12-11, after merging spend_control→services, social_endpoints→social_fetch, paper_get+paper_citations→paper, audio_transcribe→video_transcript fallback, and gating paper_download behind the paperqa extra). No hard cap, but prefer new parameters, endpoints or catalog entries over new tools.
- Vendor proxies (Scite, Consensus, Apify, Influencers.club, Playwright) are off by default (`DRACONES_PROXIES`). The server must keep working without them.
- Knowledge lives in `src/dracones_mcp/data/` (`sources.yaml`, `guides/*.md`, ScrapeCreators endpoint catalog). Edit these to change agent behavior without code changes.

Gotchas learned while building:
- FastMCP 4 / MCP 2026-07-28 is stateless: `ctx.session_id` changes on every request. Per-session state is keyed per server process (`core/provenance.session_key`).
- Elicitation has three paths (legacy `ctx.elicit`, modern `InputRequiredResult` + retry, chat fallback). Use `core.human.ask_human`, never `ctx.elicit` directly.
- Middleware that short-circuits a tool must return an error result (`is_error=True`). Otherwise structured content fails the tool's output-schema validation on the client.
- httpx: passing `params={}` wipes the URL's own query string. `core/http.request` passes `None` when empty.
- stdout is the protocol channel. Wrap chatty libraries (EDSL, yt-dlp, PaperQA) in `stdout_to_stderr()`.
- EDSL reserves the trait key `name` (we map it to `persona`). EDSL needs pandas for `to_pandas`, so use `to_dicts()`.
- EA Forum serves a Vercel bot checkpoint to scripts. We report it (BlockedError → request_human). Never spoof headers to get past it.
- GDELT allows about 1 request per 5 s per IP and penalizes bursts (429 with a plain-text "Please limit requests" body, no Retry-After; the penalty lasts minutes and retries extend it). Throttling must be cross-process, because every Claude/Codex session and A/B arm runs its own server. `http.request(min_interval=, cooldown=, limited_marker=)` books slots and records cooldowns in a `throttle` table in the cache DB.
- selectolax: use the `lexbor` backend (the `parser`/modest backend import now raises).
- `org_search` (tools/orgs.py) is driven by `search:` blocks in `sources.yaml`. To add a site, probe which route works (WordPress `/wp-json/wp/v2/search`, Substack `/api/v1/archive?search=`, sitemap, index page) and add the block; `pytest -m live -k org_search` checks each source returns hits.
- Proxying stdio MCP servers: pass `mode="auto"` to `create_proxy`. The default mirrors the front client's era, so 2026-protocol clients reach handshake-only servers without `initialize` and everything fails. `list-tools` hides this because it doesn't go through a client request, so test proxies over stdio.
- lesswrong.com sometimes stalls TLS handshakes for hours. alignmentforum.org shares its database and serves every LW post, comment and search result, but its listing views (top/new, tags) are hard-filtered to AF posts (`af:false` in terms is ignored). `forums._with_mirror` falls back on `http.UnreachableError`.
- Calling Haiku on the Claude subscription (core/checker.py): run `claude -p` with `ANTHROPIC_API_KEY` removed from its env (otherwise it bills the API), `--system-prompt` (replaces the long default prompt), `--tools "" --setting-sources "" --strict-mcp-config`, and cwd outside the repo. Don't use `--bare`: it only accepts API keys. MCP servers started by Claude Code get `CLAUDECODE=1`. The CLI still adds ~550 tokens of environment context, and `--exclude-dynamic-system-prompt-sections` doesn't remove it when a custom system prompt is set. MCP sampling isn't an option: FastMCP 4 says it's deprecated and the 2026-07-28 protocol has no channel for it.
- paper-search-mcp: `download_with_fallback` uses Sci-Hub by default and `search_papers` defaults to Google Scholar scraping. Keep both out of the allowlist.
