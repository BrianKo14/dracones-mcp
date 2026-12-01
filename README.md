# Dracones MCP

An MCP server that gives any LLM agent (Claude, GPT/Codex, Gemini, Cursor…) the tools the Dracones AI-safety comms team needs:

- finding studies, polls and quotes, including searching inside AI-safety orgs and pollsters that have no API;
- reading what's happening on X, TikTok, Instagram, Facebook, Reddit and YouTube;
- vetting influencers;
- simulating survey respondents and labeling reactions at scale;
- handing off to a human when a site is off-limits, behind a login, or costs money.

It runs locally over stdio. It works with **no vendor proxies and no paid keys**: the free toolsets (AI-safety forums, papers, YouTube, news, RSS, verification) work out of the box, and paid tools explain which key to set when called.

The task definitions it is built against are in [Notion](https://app.notion.com/p/brko/Task-definitions-42321211c5f38038b336f2f1b65278aa).

---

## Quick start

```bash
cd dracones-mcp
uv sync                      # core install
uv sync --extra edsl         # + survey tools (Expected Parrot EDSL)
cp .env.example .env         # add whatever keys you have (all optional)
uv run dracones-mcp list-tools
```

### Connect a client (local stdio)

Replace `/path/to/dracones-mcp` with the absolute path of this repo.

| Client | How |
|---|---|
| Claude Code | `claude mcp add dracones -- uv run --directory /path/to/dracones-mcp dracones-mcp` |
| Claude Desktop | `claude_desktop_config.json` → `{"mcpServers": {"dracones": {"command": "uv", "args": ["run", "--directory", "/path/to/dracones-mcp", "dracones-mcp"]}}}` |
| Codex CLI (OpenAI) | `~/.codex/config.toml` → `[mcp_servers.dracones]` / `command = "uv"` / `args = ["run", "--directory", "/path/to/dracones-mcp", "dracones-mcp"]` |
| Gemini CLI | `~/.gemini/settings.json` → same `mcpServers` JSON as Claude Desktop |
| Cursor | `~/.cursor/mcp.json` → same `mcpServers` JSON as Claude Desktop |
| ChatGPT (web/desktop) | Needs a remote HTTPS server. Not supported while we're local-only (see Roadmap). `uv run dracones-mcp --transport http` already serves HTTP locally. |

Playbooks are also exposed as MCP prompts (`playbook_finding_quotes`, …). In Claude they show up as slash commands.

---

## Toolsets

Every tool belongs to one toolset. `DRACONES_TOOLSETS=core,aisafety,research,media,social,surveys` (default: all) decides what's exposed. `core` is always on. The default surface is **27 tools**. We keep it small on purpose, because many tools make every LLM worse at picking the right one. Run `uv run dracones-mcp list-tools` to see the current set.

### `core`: knowledge map, verification, human handoff (always on)
- **`find_sources(topic, kind?)`**: keyword search over a curated registry (`src/dracones_mcp/data/sources.yaml`, about 70 entries; the 17 with a `search:` block are also searchable inside with `org_search`). It covers AI-safety forums and newsletters, orgs, polling (Pew, YouGov, AIPI, Gallup, AP-NORC…), persuasion research, analog campaigns (Yale climate comms, Truth Initiative), legislation (Congress.gov, GovInfo hearings, Open States), incident databases, news, ad libraries, survey panels and methods guides. Each entry says **which tool to use** for it and gives caveats (bias, paywall, advocacy-funded…). Topic tags score above name/notes matches.
- **`get_guide(name?)`**: playbooks in `data/guides/*.md`, one per Notion task category (`finding-studies`, `finding-quotes`, `media-coverage`, `influencers`, `ideation`, `predicting-reactions`, `sentiment`, `survey-writing`) plus `overview` and `human-handoff`. Each gives a tool sequence, quality checklists and pitfalls. Also exposed as resources (`dracones://guides/{name}`) and prompts.
- **`fetch_page(url, max_chars, offset, find?)`**: HTML → readable markdown (selectolax + markdownify, with nav/footer/scripts stripped). PDFs → text per page (pypdf, ligatures normalized), with a note that tables may come out scrambled. LessWrong/AF/EA Forum post URLs are routed to the forum's markdown API. Long pages are paged with `offset`.
  - `find="term|synonym"` returns only where the text occurs: PDF page, `char_offset` (then read around it with `offset`) and a snippet. Multi-word terms match across line breaks. Made for 50-page poll toplines and reports.
- **`verify_quote(quote, url | text)`**: normalizes case, punctuation and curly quotes, then runs an exact-substring check and falls back to `rapidfuzz.partial_ratio_alignment`. Verdicts: `exact` (≥97), `near_verbatim` (≥88), `paraphrase_or_partial` (≥70), `not_found`. It returns the surrounding context. For YouTube URLs it checks the transcript and returns a **timestamped link** to the matching moment.
- **`verify_citation(title | doi, first_author?, year?)`**: resolves a DOI via OpenAlex (Crossref fallback), or fuzzy-matches the title against OpenAlex candidates, with penalties for an author or year mismatch and for datasets/reviews. Verdicts: `verified`, `likely_match_check_details`, `not_found_possibly_fabricated`.
- **`sources_retrieved(limit)`**: every URL that any tool actually returned this session, read from the provenance log. The agent uses it to check its citations before answering.
- **`request_human(kind, instructions, url?)`**: hands a step to a human (login, CAPTCHA/bot wall, forbidden site, paywall, judgement call, offline action). See *Human handoff* below.
- **`spend_control(action, tool_name, scope, user_confirmed)`**: shows estimated spend, or records a user's approval in clients without elicitation. It refuses unless `user_confirmed=true`.

### `aisafety`: LessWrong, Alignment Forum, EA Forum, newsletters, AI-safety orgs and pollsters
- **`forum_search(query, site, type, limit, page)`**: calls the forums' agent-oriented markdown API (`/api/search`). It returns posts, comments, tags, users or sequences with author, karma and date. Relative links are rewritten to canonical `https://…/posts/<id>` URLs so they can be cited.
  - The EA Forum is a separate site and database (`forum.effectivealtruism.org`), so LessWrong results never include it. `site="both"` searches LessWrong (which also carries AF posts) and the EA Forum in parallel. If the EA Forum is behind its bot checkpoint, the LessWrong half still comes back.
- **`org_search(query, sources?, kind?, since?, limit)`**: searches *inside* AI-safety orgs and pollsters, most of which have no API. It runs every source in the registry that has a `search:` block (or only `sources=[ids]` / `kind="polling"`) concurrently. Results are page/PDF links ranked by match, and errors are reported per source without failing the rest. One adapter per site type (each checked against the live sites on 2026-12-01):

  | Method | How | Sources |
  |---|---|---|
  | `wordpress` | WordPress REST search `/wp-json/wp/v2/search`. FLI's "API" is this, and it includes its custom types (open letters, AI Safety Index, documents), returned as `type`. `strict` sites keep only title matches because their ranking is noise. | FLI, Rethink Priorities, AI Impacts, Pew (strict), AP-NORC (strict) |
  | `substack` | `/api/v1/archive?search=` | ControlAI (controlai.news), AI Safety Newsletter (CAIS), Epoch |
  | `sitemap` | scores the slug words of the URLs in the site's sitemap (follows sitemap indexes, optional `filter`/`path`, `host_rewrite` for HAI's broken `127.0.0.1` hosts), 24 h cache | AIPI, CAIS, ControlAI, PauseAI, Gallup (`space=POLL`, ~18k URLs), YouGov (`en-us/sitemap-articles.xml`), Ipsos US, Epoch, Epoch polling, AI Index |
  | `listing` | scores the links on an index page (anchor text + URL; generic anchors like "PDF" take the URL's words) | GovAI `/research`, PauseAI `/polls-and-surveys` + `/quotes`, Epoch `/data/polling`, AI Index |
  | `rss` | keyword-filtered feed | AIPI |

  - Scoring: title + snippet + URL slug against the query, with words weighted by rarity on that site. On YouGov "poll" is in thousands of URLs, so a page matching only "poll" drops out. Folds "artificial intelligence"→"ai" and "super intelligence"→"superintelligence". Title/URL-only methods need at least half the weighted query. Each source's best hit is shown first, so big sites don't crowd out small ones.
  - Sitemap and listing fetches respect robots.txt. Bot walls raise `BlockedError` (shown per source).
  - Every response has `search_elsewhere`: ready `site:` queries for the agent's own web search, a `news_search` query, a `forum_search(site="both")` call, and a reminder that pollsters outside the registry (Morning Consult, Quinnipiac, Marist, Navigator, Data for Progress, Reuters/Ipsos…) need a web search.
  - Add a site by adding a `search:` block to its entry in `sources.yaml`. No code change is needed (the format is documented at the top of the file).
- **`forum_post(post, include_comments, comment_sort, comment_limit)`**: `/api/post/<id>?compact=1` plus `/api/post/<id>/comments?sort=top|new|old`. Accepts a URL, 17-char id or slug. Paged with `offset`.
- **`forum_list(site, view, after, before, tag, min_karma)`**: `top`/`new` within a date window goes through **ForumMagnum GraphQL** (`posts(input:{terms:{view, after, before, karmaThreshold}})`). `curated` and `tag` go through the markdown API.
- **`feeds_recent(sources?, days, query?)`**: fetches the RSS feeds in the registry concurrently: AI Safety Newsletter, Transformer, Import AI, Zvi, Power Law, Understanding AI, Hyperdimensional, Obsolete, AI Futures, Epoch, ACX, ControlAI and Techmeme. It filters by date and keywords and sorts newest first.
- EA Forum note: the site sometimes serves a Vercel bot checkpoint. We **detect and report it** (`BlockedError` → suggests `request_human` or the browser) and never try to get around it.

### `research`: scholarly literature in all fields
- **`papers_search(query, source, from_year, to_year, field, preprints_only, open_access_only, sort)`**:
  - Default source is **OpenAlex**: free, covers social science, psychology, communication, public health and marketing, plus preprints. `field` maps to OpenAlex field ids (psychology=32, social sciences=33, …). `preprints_only` filters `type:preprint` (PsyArXiv/SocArXiv/SSRN/arXiv). `sort` can be relevance, citations or recent.
  - `source="semanticscholar"|"both"` adds Semantic Scholar (TLDRs, different ranking) and runs in parallel.
  - Each result has title, authors, year, venue, cited_by, DOI, OA PDF link, topic, and an abstract rebuilt from OpenAlex's inverted index.
- **`paper_get(paper)`**: one work by DOI, OpenAlex id or arXiv id (arXiv ids are mapped to `10.48550/arXiv.*` DOIs).
- **`paper_citations(paper, direction, sort)`**: `cites:` / `cited_by:` filters. `citing` finds replications and critiques. `references` finds the foundations.
- **`paper_download(paper)`**: saves the OA PDF to `~/.dracones-mcp/papers` after checking it really is a PDF. Paywalled papers go to `request_human`.
- **`paperqa_ask(question)`**: only when `uv sync --extra paperqa` is installed. Runs PaperQA2 `agent_query` over the local PDF library and gives cited answers grounded in full texts. It uses its own LLM via LiteLLM (`PQA_LLM`), so any provider works.
- Optional keys: `OPENALEX_API_KEY` (without one, OpenAlex shares a tiny daily budget per IP) and `SEMANTIC_SCHOLAR_API_KEY`.

### `media`: video transcripts and news coverage
- **`video_search(query, sort)`**: YouTube search via yt-dlp (`ytsearch`/`ytsearchdate`, flat extraction, nothing downloaded). Returns id, title, channel, duration and views.
- **`video_transcript(url, query?, window_s, languages)`**:
  - **YouTube**: free, via `youtube-transcript-api`, cached for 7 days. Falls back to any available caption track.
  - With `query` (supports `"exact phrases"`), returns only matching passages, each with a `&t=Ns` deep link. Matching runs over pairs of adjacent caption segments, so phrases split across captions still match.
  - **TikTok/Instagram/Facebook/X/Reddit/LinkedIn/Rumble**: routed to ScrapeCreators transcript endpoints (paid). WEBVTT is stripped to text.
- **`news_search(query, days, mode, source, sort)`**:
  - **GDELT DOC 2.0** supports full query syntax (`sourcecountry:US`, `domain:`, phrases). `mode="articles"` returns stories. `volume_timeline`/`tone_timeline` return coverage per day, which shows when a story peaked.
  - GDELT allows about 1 request per 5 s per IP. We throttle to 6 s, and **fall back to Google News RSS** for article searches when GDELT is rate-limited. `source="googlenews"` queries it directly.
- **`audio_transcribe(url, model_size)`**: only with `--extra whisper`. yt-dlp downloads the audio, then faster-whisper transcribes it locally, for podcasts and videos without captions.

### `social`: X, TikTok, Instagram, YouTube, Facebook, Reddit, ad libraries
- **`x_search(request, from_date, to_date, only_handles, exclude_handles, image/video understanding)`**:
  - Calls the xAI Responses API with the server-side `x_search` tool (keyword, semantic, user and thread search). Grok gets instructions to report only fetched posts, with URL, handle, date, a verbatim excerpt and engagement.
  - We return Grok's text as `findings_model_generated` plus the **cited post URLs** (from `url_citation` annotations) and usage counts.
  - Model comes from `XAI_MODEL`. About $0.05–0.15 per call (X Search bills $5 per 1k posts fetched, plus tokens).
- **`social_endpoints(platform?, search?)`**: a catalog of about 130 ScrapeCreators endpoints (`data/scrapecreators_endpoints.json`, built from their OpenAPI spec; shopping, music, GitHub and similar are left out). It covers profiles, posts, keyword/hashtag search, trending feeds, comments, transcripts, **TikTok audience demographics**, **creator email finder**, and the **Meta / Google / LinkedIn / TikTok / Reddit ad libraries**. We use a catalog plus a generic caller instead of 130 separate tools.
- **`social_fetch(endpoint, params, raw?)`**: generic caller. It checks the endpoint and the required and known params against the catalog, adds `trim=true` where supported, and strips media/tracking noise from the response (avatars, CDN URLs, bitrates…) while keeping text, counts, ids, links and **cursors** for paging.
- **`social_comments(url, max_comments, min_likes)`**: detects the platform (TikTok, Instagram, YouTube, Facebook or Reddit), follows each platform's cursor scheme across pages, and normalizes every comment to `{text, author, likes, replies, date}` sorted by likes. Its output feeds straight into `survey_label`.
- **`creator_snapshot(platform, handle)`** (TikTok/Instagram/YouTube/X): fetches the profile plus about 20 recent posts and computes follower count, median views, likes and comments, **engagement rate by followers**, and last-post date. That's enough to tell whether an account is active, real and the right size.
- Key: `SCRAPECREATORS_API_KEY` (100 free credits on signup).

### `surveys`: Expected Parrot EDSL (silicon samples and consistent labeling)
- **`survey_simulate(questions, personas, variants, models, iterations)`**:
  - Builds an EDSL `Survey` × `ScenarioList` (message variants, referenced as `{{ scenario.message }}`) × `AgentList` (persona traits; `name` is mapped to `persona`, because EDSL reserves `name`) × `ModelList`.
  - Supported question types: multiple choice, checkbox, linear scale, Likert-5, yes/no, numerical, free text.
  - Returns distributions or means per model × persona × variant, a **cross-model check** (do the models agree on the modal answer? how far apart are their means?), a **variant ranking** for numeric outcomes, and a standing caveat that respondents are simulated.
- **`survey_label(texts, instruction, labels?, multi_label, model)`**: one fixed instruction plus a fixed label set (`QuestionMultipleChoice`/`QuestionCheckBox`) over a `ScenarioList` of texts, so labels stay consistent across runs. Without `labels` it produces short free-text themes. Returns a label per item plus totals (count and %).
- Auth: `EXPECTED_PARROT_API_KEY` (one key for all models via their proxy, with remote cache), or provider keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`…). Default models come from `DRACONES_EDSL_MODELS`. Library output is redirected away from stdout so it can't corrupt the stdio protocol.

### Proxied vendor toolsets (gateway, off by default)
`DRACONES_PROXIES=scite,consensus,apify,influencers_club,playwright,paper_search,semantic_scholar` mounts vendor MCP servers behind this one. Their tools are namespaced as `scite_*`, `consensus_*`, `apify_*`, `influencers_club_*`, `playwright_*`, `paper_search_*` and `s2_*`. Any proxy that isn't configured is **skipped** with a note on stderr, and the rest keeps working.
- **Scite** (`https://api.scite.ai/mcp`): Smart Citations, i.e. whether later papers support or dispute a claim.
- **Consensus** (`https://mcp.consensus.app/mcp`): claim-level synthesis over about 220M papers.
- **Influencers.club** (`https://mcp-dashboard.influencers.club/mcp`): creator discovery with 40+ filters, plus enrichment.
- For these OAuth vendors, run `uv run dracones-mcp auth <name>` once. A browser login opens, and the token is stored in `~/.dracones-mcp/oauth`. We only mount OAuth proxies that have completed this step, so listing tools never blocks on a login.
- **Apify** (`https://mcp.apify.com/?tools=<actors>`, bearer `APIFY_TOKEN`): the curated actors in `DRACONES_APIFY_ACTORS` are TikTok, TikTok comments, Instagram, Facebook posts, Reddit and Google Trends. Add TikTok Creative Center actors as needed.
- **Playwright** (local `npx @playwright/mcp`): a headed browser with a **persistent profile** in `~/.dracones-mcp/browser-profile`, so a human logs in once (via `request_human`) and the agent reuses the session. Defaults to an 11-tool read-oriented allowlist: no arbitrary JS, uploads or form-filling.
- **paper-search-mcp** (local `uvx paper-search-mcp`, no key): indexes that complement OpenAlex, mainly biomedical/public-health and open access. The default allowlist is `search_europepmc, search_pubmed, search_doaj, search_openaire, search_arxiv, read_arxiv_paper`.
  - Tested 2026-12-01: SSRN, CORE, BASE, DBLP and CiteSeerX returned nothing, and Zenodo/HAL crashed, so they're left out.
  - Excluded on purpose: Sci-Hub (`download_scihub`, plus `download_with_fallback`, which tries Sci-Hub by default) and Google Scholar scraping (also reached through `search_papers`' default `sources="all"`).
- **Semantic Scholar** (local `uvx s2-mcp-server`, mounted as `s2_*`): only what `papers_search` lacks, i.e. full-text `snippet_search`, exact `match_paper`, and `recommendations` / `multi_recommend`. Arguments go inside `params`. Set `SEMANTIC_SCHOLAR_API_KEY` (passed through), because without it the shared pool rate-limits almost immediately.
- Locally launched servers (Playwright, paper-search, S2) are proxied with `mode="auto"`. FastMCP's default mirrors the front client's protocol era, which sent 2026-protocol requests without `initialize` to these handshake-only servers, and every call failed. Playwright was affected too.
- `DRACONES_PROXY_TOOLS_<NAME>=a,b,c` cuts any vendor down to an allowlist of its upstream tool names.

---

## How it works

- **Human handoff (MCP elicitation, three paths, picked automatically per client)** (`core/human.py`):
  1. Older clients (protocol ≤ 2025-11-25) that support elicitation get `ctx.elicit()`, so a form appears right away.
  2. Clients on the 2026-07-28 protocol, which removed server-initiated requests, get an `InputRequiredResult`. The client shows the form and retries the call with the answer attached.
  3. Clients without elicitation get a `HUMAN_ACTION_REQUIRED` payload. It tells the LLM to ask the user in chat and how to resume, e.g. `request_human(..., human_response=…)` or `spend_control(...)`.

  All three paths are covered by tests.
- **Spend guard** (`core/cost.py`, middleware, covers proxied tools too):
  - Each paid tool registers a cost estimator, e.g. x_search about $0.08 or ScrapeCreators credits × about $0.002. Apify and Influencers.club proxied calls get flat estimates.
  - The human is asked when a call is estimated above `DRACONES_COST_CONFIRM_USD` (default $0.10), or when the session would pass `DRACONES_SESSION_BUDGET_USD` (default $2).
  - Answers are `approve_once`, `approve_for_session` or `decline`.
  - When the call doesn't run, the guard returns its message as an error result, so it never conflicts with the tool's output schema.
- **Provenance log** (`core/provenance.py`, middleware): every call (tool, args, duration, error, every URL in the result) is appended to `~/.dracones-mcp/logs/YYYY-MM-DD.jsonl`. Benchmark graders can check that cited sources were really retrieved, and the agent can do the same via `sources_retrieved`.
- **"Session" = server process.** On the 2026 protocol MCP is stateless (`session_id` changes on every request). Each client launches its own stdio process, so spend and retrieved-URL state are scoped per process.
- **HTTP layer** (`core/http.py`): one async httpx client, retries with backoff on 429/5xx (honoring `Retry-After`), per-service throttling, and a sqlite response cache (`~/.dracones-mcp/cache.sqlite`; TTLs range from 15 min for news to 24 h for papers; secrets are never part of cache keys).
- **Bot walls**: we look for checkpoint markers (Vercel, Cloudflare, CAPTCHA pages). When we find one we raise `BlockedError`, which points the agent to `request_human` or the browser. We never try to get around it.
- **Missing keys**: the tool stays listed and the error names the exact env var and where to get it.
- **Output shaping** (`core/output.py`): every long text is clipped with an explicit "truncated, raise max_chars / use offset" marker. Social payloads are slimmed. Lists are capped.
- **Server instructions** (sent to every client on connect) state the rules: read the playbook first, verify quotes, cite only what was retrieved, never bypass walls or approve spending yourself, and label simulated respondents.

---

## Layout

```
src/dracones_mcp/
  server.py            build server, toolset filtering, resources/prompts, CLI (serve | list-tools | auth)
  config.py            settings from env / .env (repo root or ~/.dracones-mcp/.env)
  proxies.py           vendor MCP gateway (OAuth, bearer, stdio), allowlists, `auth` command
  core/                http (retries, throttle, cache, bot walls), human (elicitation), cost (spend guard),
                       provenance (JSONL log), output (clipping, html→md, stdout guard)
  tools/               core_tools, forums, orgs (org_search adapters), papers, paperqa_tools, media, social, surveys
  data/                sources.yaml, guides/*.md, scrapecreators_endpoints.json
tests/                 offline unit + in-memory MCP tests, stdio end-to-end test, live tests (-m live)
scripts/smoke.py       call one tool per toolset and eyeball the output
```

## Testing

```bash
uv run pytest                 # offline: units, toolsets, elicitation paths, spend guard, EDSL (test model), stdio
uv run pytest -m live         # real APIs (paid tests skip unless their key is set)
uv run python scripts/smoke.py
npx @modelcontextprotocol/inspector uv run dracones-mcp   # click through tools by hand
```

## Roadmap / known gaps
- `org_search` coverage: add `search:` blocks for more pollsters (Morning Consult, Quinnipiac, Marist, Navigator, Data for Progress) after probing each site. Roper iPoll needs an institutional login, so it stays a `request_human`.
- **Remote hosting** for ChatGPT web and claude.ai: `--transport http` exists, but auth and deployment are still to do.
- Influencer databases with audience data: Modash and HypeAuditor adapters (sales-gated).
- Official Meta Ad Library API. Reddit API. Congress.gov and Open States APIs (bill status). Podscan (podcast transcript search).
- TikTok Creative Center (trends, sounds, top ads): there's no public API, so it relies on Apify actors or the browser and may break after redesigns.
- Benchmark harness: run the Notion example tasks through several LLM clients and score them using the provenance logs.
