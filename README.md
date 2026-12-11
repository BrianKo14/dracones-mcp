# Dracones MCP

MCP server for Dracones / AI-safety comms teams.

| Toolset | What it does |
|---|---|
| core | A curated list of about 70 sources, playbook for tasks, page and PDF reading, double-checking quotes, handing steps to a human. |
| aisafety | Search and reading for LessWrong, the Alignment Forum and the EA Forum, plus AI-safety newsletters. `org_search` searches inside 17 org and pollster sites that have no API (FLI, AIPI, Pew, YouGov, Gallup, Epoch…). |
| research | Searching papers, fetching them, following their citations and downloading them. |
| media | News search, video search and video transcripts. |
| social | Social posts, comments and creator stats, plus X search. |
| surveys | Simulating survey answers from personas, and labelling survey responses. |

## External services

Set vars in `.env` (see `.env.example`). Everything is optinal. Prices here are estimates from the spend guard (`core/cost.py`). The guard asks a human before any call above `DRACONES_COST_CONFIRM_USD` (default $0.10) or once the session exceeds `DRACONES_SESSION_BUDGET_USD` (default $2).

It runs locally over stdio. It works with no vendor proxies or paid keys. The free toolsets work out of the box, paid tools explain which key to set when called.


| Service | Used by | Env var | Price estimate |
|---|---|---|---|
| xAI / Grok | Searches X posts (`x_search`). X blocks scrapers. Grok can search directly. | `XAI_API_KEY` (model: `XAI_MODEL`) | ~$0.08/call ($0.12 with video) |
| ScrapeCreators | TikTok, Instagram, Reddit, etc (`social_fetch`, `social_comments`, `creator_snapshot`, `video_transcript` for non-YouTube). They all block scrapers, these handle proxies, logins, fixes. | `SCRAPECREATORS_API_KEY` | ~$0.002/credit (100 free). ~$0.002/call, $0.03 Instagram |
| Expected Parrot (EDSL) | Runs LLM survey respondents (`survey_simulate`, `survey_label`). Uses LLMs to simuate personas across many models, and estimate survey results. | `EXPECTED_PARROT_API_KEY`, or provider keys such as `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`. Models: `DRACONES_EDSL_MODELS`. | ~$0.001/model call |
| LLM for PaperQA2 | PaperQA, reads PDFs and answers questions, keeping papers out of agent's own context (`paperqa_ask`, `--extra paperqa`) | `PQA_LLM` plus that provider's key (e.g. `ANTHROPIC_API_KEY`) | provider token prices |
| Apify (proxy) | Ready-made scrapers for odd sites (`apify_*`) | `APIFY_TOKEN` (actors: `DRACONES_APIFY_ACTORS`) | ~$0.25/actor run |
| Influencers.club (proxy) | Database of millions of creators with audience stats (`influencers_club_*`) | none: run `uv run dracones-mcp auth influencers_club` | ~$0.05/call |
| Scite (proxy) | Tags which papers support or dispute a claim, uses full texts (many paywalled) we wouldn't get (`scite_*`) | none: run `uv run dracones-mcp auth scite` | subscription |
| Consensus (proxy) | Index of papers built to answer claim-level questions (`consensus_*`) | none: run `uv run dracones-mcp auth consensus` | subscription |
| OpenAlex | Free catalog of about 250M papers, main data source (`papers_search`, `paper`, `verify_citation`) | `OPENALEX_API_KEY` (optional) | free |
| Semantic Scholar | Paper ranking + full-text snipper search (`papers_search(source="semanticscholar")` · `s2_*` | `SEMANTIC_SCHOLAR_API_KEY` (optional, also passed to `s2_*`) | free |
| Crossref | DOI lookup, `verify_citation` fallback | `DRACONES_CONTACT_EMAIL` (optional, for their polite pool) | free |
| Claude Haiku (claim checker) | Checks a cited paper supports the claim (`verify_citation(claim=…)`) | none under Claude Code (uses the `claude` CLI on your subscription), else `ANTHROPIC_API_KEY`. `DRACONES_CHECKER`, `DRACONES_CHECKER_MODEL` | free on the subscription, ~$0.0005/check on the API |

Also using: GDELT and Google News RSS (`news_search`), YouTube search and captions (`video_search`, `video_transcript`), the forums, RSS feeds, `org_search`, `fetch_page`, `paper_search_*`, `playwright_*`, and local Whisper (`--extra whisper`, the no-captions fallback in `video_transcript`).


## Useful installs

- Recommend installing Whisper to transcribe audio without captions (`uv sync --extra whisper`), the MCP will know to use it.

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

| Client | How |
|---|---|
| Claude Code | `claude mcp add dracones -- uv run --directory /path/to/dracones-mcp dracones-mcp` <br/><br/> Run one session in this directory with `claude --mcp-config '{"mcpServers":{"dracones":{"command":"uv","args":["run","--directory",".","dracones-mcp"]}}}'` |
| Claude Desktop | `claude_desktop_config.json` → `{"mcpServers": {"dracones": {"command": "uv", "args": ["run", "--directory", "/path/to/dracones-mcp", "dracones-mcp"]}}}` |
| Codex CLI (OpenAI) | `~/.codex/config.toml` → `[mcp_servers.dracones]` / `command = "uv"` / `args = ["run", "--directory", "/path/to/dracones-mcp", "dracones-mcp"]` |
| Gemini CLI | `~/.gemini/settings.json` → same `mcpServers` JSON as Claude Desktop |
| ChatGPT (web/desktop) | Needs a remote HTTPS server. Not supported while we're local-only (see Roadmap). `uv run dracones-mcp --transport http` already serves HTTP locally. |

Playbooks are also exposed as MCP prompts (`playbook_finding_quotes`, …). In Claude they show up as slash commands.


---

## Toolsets

Every tool belongs to a toolset. `DRACONES_TOOLSETS=core,aisafety,research,media,social,surveys` (default: all) decides what's exposed. `core` is always on. The default surface is **23 tools** (plus `survey_label`, `paper_download` and `paperqa_ask` when their extras are installed). We should try to keep it small and focused, because many tools make every LLM worse at picking the right one. Run `uv run dracones-mcp list-tools` to see the current set.

<details>
<summary><b><code>core</code></b>: knowledge map, verification, human handoff (always on)<br><sub><code>find_sources</code> · <code>get_guide</code> · <code>fetch_page</code> · <code>verify_quote</code> · <code>verify_citation</code> · <code>sources_retrieved</code> · <code>request_human</code> · <code>services</code></sub></summary>

<br/>

- **`find_sources(topic, kind?)`**: keyword search over a curated registry (`src/dracones_mcp/data/sources.yaml`, about 70 entries; the 17 with a `search:` block are also searchable inside with `org_search`). It covers AI-safety forums and newsletters, orgs, polling (Pew, YouGov, AIPI, Gallup, AP-NORC…), persuasion research, analog campaigns (Yale climate comms, Truth Initiative), legislation (Congress.gov, GovInfo hearings, Open States), incident databases, news, ad libraries, survey panels and methods guides. Each entry says **which tool to use** for it and gives caveats (bias, paywall, advocacy-funded…). Topic tags score above name/notes matches.
<br/><br/>
- **`get_guide(name?)`**: playbooks in `data/guides/*.md`, one per Notion task category (`finding-studies`, `public-opinion`, `finding-quotes`, `media-coverage`, `influencers`, `ideation`, `predicting-reactions`, `sentiment`, `survey-writing`) plus `overview` and `human-handoff`. The names are an enum in the tool schema, and loose spellings (`finding studies`, `Finding_Studies`) are normalized. Each gives a tool sequence, quality checklists and pitfalls. Also exposed as resources (`dracones://guides/{name}`) and prompts.
<br/><br/>
- **`fetch_page(url, max_chars, offset, find?)`**: HTML → readable markdown (selectolax + markdownify, with nav/footer/scripts stripped). PDFs → text per page (pypdf, ligatures normalized), with a note that tables may come out scrambled. LessWrong/AF/EA Forum post URLs are routed to the forum's markdown API. Long pages are paged with `offset`.
  - `find="term|synonym"` returns only where the text occurs: PDF page, `char_offset` (then read around it with `offset`) and a snippet. Multi-word terms match across line breaks. Made for 50-page poll toplines and reports.
<br/><br/>
- **`verify_quote(quote, url | text)`**: normalizes case, punctuation and curly quotes, then runs an exact-substring check and falls back to `rapidfuzz.partial_ratio_alignment`. Verdicts: `exact` (≥97), `near_verbatim` (≥88), `paraphrase_or_partial` (≥70), `not_found`. It returns the surrounding context. For YouTube URLs it checks the transcript and returns a **timestamped link** to the matching moment.
<br/><br/>
- **`verify_citation(title | doi, first_author?, year?, claim?, full_text?)`**: resolves a DOI via OpenAlex (Crossref fallback) and checks the title, first author and year against it, or fuzzy-matches the title against OpenAlex candidates, with penalties for an author or year mismatch and for datasets/reviews. Verdicts: `verified`, `likely_match_check_details`, `doi_title_mismatch` (real DOI, different paper, with `title_matches` when the title points elsewhere), `not_found_possibly_fabricated`. Returns compact metadata, never the abstract, to save the agent's context.
  With `claim`, a small model (`DRACONES_CHECKER_MODEL`, default Claude Haiku 5.5) reads the abstract, plus about 3 excerpts of the open-access full text with `full_text=true` (picked by word overlap, reference list dropped). It returns `supports` / `partially` / `contradicts` / `not_addressed` and the sentence that shows it. That sentence is then checked against the text with `verify_quote`'s matcher. If it isn't there, the verdict becomes `uncertain`. Results are cached for 30 days. Checker backend (`DRACONES_CHECKER`): `auto` (default) uses the `claude` CLI on the user's Claude subscription when the server was started by Claude Code (`CLAUDECODE=1`), else the Anthropic API if `ANTHROPIC_API_KEY` is set, else skips the claim check. `claude-cli`, `api`, `off` force one. Measured cost: about 1.3k Haiku tokens per check on an abstract, 2.5k with full text (the CLI adds about 550 of these), and 150–850 characters back to the agent.
<br/><br/>
- **`sources_retrieved(limit)`**: the URLs tools opened or returned as results this session, grouped by tool and deduplicated, read from the provenance log. Links that only appear inside a fetched page's text don't count (nobody opened them), and failed calls record nothing. The agent uses it to check its citations before answering.
<br/><br/>
- **`request_human(kind, instructions, url?)`**: hands a step to a human (login, CAPTCHA/bot wall, forbidden site, paywall, judgement call, offline action). See *Human handoff* below.
<br/><br/>
- **`services(action, tool?, scope?, extra_budget_usd?, user_confirmed?)`**: the session's spend on paid tools (`tools/service_tools.py`).
  - `spend`: estimated spend on paid tools this session, budget, approvals and the last 20 paid calls.
  - `approve`: records the user's approval of a paid call (`tool`, `scope="once"|"session"`, optional `extra_budget_usd`) in clients without elicitation. It refuses unless `user_confirmed=true`.

</details>

<br/>
<details>
<summary><b><code>aisafety</code></b>: LessWrong, Alignment Forum, EA Forum, newsletters, AI-safety orgs and pollsters<br><sub><code>forum_search</code> · <code>org_search</code> · <code>forum_post</code> · <code>forum_list</code> · <code>feeds_recent</code></sub></summary>

<br/>

- **`forum_search(query, site, type, limit, page)`**: calls the forums' agent-oriented markdown API (`/api/search`). It returns posts, comments, tags, users or sequences with author, karma and date. Relative links are rewritten to canonical `https://…/posts/<id>` URLs so they can be cited.
  - The EA Forum is a separate site and database (`forum.effectivealtruism.org`), so LessWrong results never include it. `site="both"` searches LessWrong (which also carries AF posts) and the EA Forum in parallel. If the EA Forum is behind its bot checkpoint, the LessWrong half still comes back.
<br/><br/>
- **`org_search(query, sources?, kind?, since?, limit)`**: searches *inside* AI-safety orgs and pollsters, most of which have no API. It runs every source in the registry that has a `search:` block (or only `sources=[ids]` / `kind="polling"`) concurrently. Results are page/PDF links ranked by match, and errors are reported per source without failing the rest. One adapter per site type (each checked against the live sites on 2026-12-01).

<details>
<summary><code>org_search</code> adapters, scoring, and adding a site</summary>

| Method | How | Sources |
|---|---|---|
| `wordpress` | WordPress REST search `/wp-json/wp/v2/search`. FLI's "API" is this, and it includes its custom types (open letters, AI Safety Index, documents), returned as `type`. `strict` sites keep only title matches because their ranking is noise. | FLI, Rethink Priorities, AI Impacts, Pew (strict), AP-NORC (strict) |
| `substack` | `/api/v1/archive?search=` | ControlAI (controlai.news), AI Safety Newsletter (CAIS), Epoch |
| `sitemap` | scores the slug words of the URLs in the site's sitemap (follows sitemap indexes, optional `filter`/`path`, `host_rewrite` for HAI's broken `127.0.0.1` hosts), 24 h cache | AIPI, CAIS, ControlAI, PauseAI, Gallup (`space=POLL`, ~18k URLs), YouGov (`en-us/sitemap-articles.xml`), Ipsos US, Epoch, Epoch polling, AI Index |
| `listing` | scores the links on an index page (anchor text + URL; generic anchors like "PDF" take the URL's words) | GovAI `/research`, PauseAI `/polls-and-surveys` + `/quotes`, Epoch `/data/polling`, AI Index |
| `rss` | keyword-filtered feed | AIPI |

- Scoring: title + snippet + URL slug against the query, with words weighted by rarity on that site. On YouGov "poll" is in thousands of URLs, so a page matching only "poll" drops out. Folds "artificial intelligence"→"ai" and "super intelligence"→"superintelligence". Title/URL-only methods need at least half the weighted query. Each source's best hit is shown first, so big sites don't crowd out small ones.
<br/><br/>
- Sitemap and listing fetches respect robots.txt. Bot walls raise `BlockedError` (shown per source).
<br/><br/>
- Every response has `search_elsewhere`: ready `site:` queries for the agent's own web search, a `news_search` query, a `forum_search(site="both")` call, and a reminder that pollsters outside the registry (Morning Consult, Quinnipiac, Marist, Navigator, Data for Progress, Reuters/Ipsos…) need a web search.
<br/><br/>
- Add a site by adding a `search:` block to its entry in `sources.yaml`. No code change is needed (the format is documented at the top of the file).

</details>

<br/><br/>

- **`forum_post(post, include_comments, comment_sort, comment_limit)`**: `/api/post/<id>?compact=1` plus `/api/post/<id>/comments?sort=top|new|old`. Accepts a URL, 17-char id or slug. Paged with `offset`.
<br/><br/>
- **`forum_list(site, view, after, before, tag, min_karma)`**: `top`/`new` within a date window goes through **ForumMagnum GraphQL** (`posts(input:{terms:{view, after, before, karmaThreshold}})`). `curated` and `tag` go through the markdown API.
- **LessWrong outages:** lesswrong.com and alignmentforum.org share one database. If lesswrong.com is unreachable (no connection, or 429/5xx after a retry), every forum call and `fetch_page` on a LessWrong post falls back to the same endpoint on alignmentforum.org. For the next 10 minutes, calls go straight there. Posts, comments and search are complete on the mirror. Listings (`forum_list` top/new/tag/curated) only include AF posts, and the response says so. Links stay on lesswrong.com for citing.
<br/><br/>
- **`feeds_recent(sources?, days, query?)`**: fetches the RSS feeds in the registry concurrently: AI Safety Newsletter, Transformer, Import AI, Zvi, Power Law, Understanding AI, Hyperdimensional, Obsolete, AI Futures, Epoch, ACX, ControlAI and Techmeme. It filters by date and keywords and sorts newest first.
<br/><br/>
- EA Forum note: the site sometimes serves a Vercel bot checkpoint. We **detect and report it** (`BlockedError` → suggests `request_human` or the browser) and never try to get around it.

</details>

<br/>
<details>
<summary><b><code>research</code></b>: scholarly literature in all fields<br><sub><code>papers_search</code> · <code>paper</code> · <code>paper_download</code> + <code>paperqa_ask</code> (optional)</sub></summary>

<br/>

- **`papers_search(query, source, from_year, to_year, field, preprints_only, open_access_only, sort)`**:
  - Default source is **OpenAlex**: free, covers social science, psychology, communication, public health and marketing, plus preprints. `field` maps to OpenAlex field ids (psychology=32, social sciences=33, …). `preprints_only` filters `type:preprint` (PsyArXiv/SocArXiv/SSRN/arXiv). `sort` can be relevance, citations or recent.
  - `source="semanticscholar"|"both"` adds Semantic Scholar (TLDRs, different ranking) and runs in parallel.
  - Each result has title, authors, year, venue, cited_by, DOI, OA PDF link, topic, and an abstract rebuilt from OpenAlex's inverted index.
<br/><br/>
- **`paper(paper, citations?, sort, limit)`**: one work by DOI, OpenAlex id or arXiv id (arXiv ids are mapped to `10.48550/arXiv.*` DOIs), with full metadata and abstract.
  - `citations="citing"|"references"` walks the citation graph instead (OpenAlex `cites:` / `cited_by:` filters). `citing` finds replications and critiques. `references` finds the foundations. `sort` is citations or recent.
<br/><br/>
- **`paper_download(paper)`**: only with `--extra paperqa`. Saves the OA PDF to `~/.dracones-mcp/papers` (PaperQA's library) after checking it really is a PDF. Paywalled papers go to `request_human`. Without PaperQA, `fetch_page` reads OA PDFs directly.
<br/><br/>
- **`paperqa_ask(question)`**: only when `uv sync --extra paperqa` is installed. Runs PaperQA2 `agent_query` over the local PDF library and gives cited answers grounded in full texts. It uses its own LLM via LiteLLM (`PQA_LLM`), so any provider works.
<br/><br/>
- Optional keys: `OPENALEX_API_KEY` (without one, OpenAlex shares a tiny daily budget per IP) and `SEMANTIC_SCHOLAR_API_KEY`.

</details>

<br/>
<details>
<summary><b><code>media</code></b>: video transcripts and news coverage<br><sub><code>video_search</code> · <code>video_transcript</code> · <code>news_search</code></sub></summary>

<br/>

- **`video_search(query, sort)`**: YouTube search via yt-dlp (`ytsearch`/`ytsearchdate`, flat extraction, nothing downloaded). Returns id, title, channel, duration and views.
<br/><br/>
- **`video_transcript(url, query?, window_s, languages, whisper_model)`**:
  - **YouTube**: free, via `youtube-transcript-api`, cached for 7 days. Falls back to any available caption track.
  - With `query` (supports `"exact phrases"`), returns only matching passages, each with a `&t=Ns` deep link. Matching runs over pairs of adjacent caption segments, so phrases split across captions still match.
  - **TikTok/Instagram/Facebook/X/Reddit/LinkedIn/Rumble**: routed to ScrapeCreators transcript endpoints (paid). WEBVTT is stripped to text.
  - **No captions, podcasts, other audio** (only with `--extra whisper`): yt-dlp downloads the audio and faster-whisper transcribes it locally (`whisper_model`, default `base`). Free but slow, cached for 30 days, and the response notes that it's a machine transcription. Without Whisper, these cases return an error that says how to install it.
<br/><br/>
- **`news_search(query, days, mode, source, sort)`**:
  - **GDELT DOC 2.0** supports full query syntax (`sourcecountry:US`, `domain:`, phrases). `mode="articles"` returns stories. `volume_timeline`/`tone_timeline` return coverage per day, which shows when a story peaked.
  - GDELT allows about 1 request per 5 s per IP. We throttle to 6 s, and **fall back to Google News RSS** for article searches when GDELT is rate-limited. `source="googlenews"` queries it directly. Google News results have headline, outlet, outlet site and date but **no article link**: its redirect links are long and open a consent page instead of the article, so we drop them. Default `limit` is 10.

</details>

<br/>
<details>
<summary><b><code>social</code></b>: X, TikTok, Instagram, YouTube, Facebook, Reddit, ad libraries<br><sub><code>x_search</code> · <code>social_fetch</code> · <code>social_comments</code> · <code>creator_snapshot</code></sub></summary>

<br/>

- **`x_search(request, from_date, to_date, only_handles, exclude_handles, image/video understanding)`**:
  - Calls the xAI Responses API with the server-side `x_search` tool (keyword, semantic, user and thread search). Grok gets instructions to report only fetched posts, with URL, handle, date, a verbatim excerpt and engagement.
  - We return Grok's text as `findings_model_generated` plus the **cited post URLs** (from `url_citation` annotations) and usage counts.
  - Model comes from `XAI_MODEL`. About $0.05–0.15 per call (X Search bills $5 per 1k posts fetched, plus tokens).
<br/><br/>
- **`social_fetch(endpoint?, params?, platform?, search?, raw?)`**: one tool for about 130 ScrapeCreators endpoints (`data/scrapecreators_endpoints.json`, built from their OpenAPI spec; shopping, music, GitHub and similar are left out), instead of 130 separate tools. They cover profiles, posts, keyword/hashtag search, trending feeds, comments, transcripts, **TikTok audience demographics**, **creator email finder**, and the **Meta / Google / LinkedIn / TikTok / Reddit ad libraries**.
  - Without `endpoint` it browses the catalog (free, no key needed): no args lists platforms, `platform=`/`search=` list endpoints with their params (`*` = required).
  - With `endpoint` + `params` it calls the endpoint. It checks the endpoint and the required and known params against the catalog, adds `trim=true` where supported, and strips media/tracking noise from the response (avatars, CDN URLs, bitrates…) while keeping text, counts, ids, links and **cursors** for paging.
<br/><br/>
- **`social_comments(url, max_comments, min_likes)`**: detects the platform (TikTok, Instagram, YouTube, Facebook or Reddit), follows each platform's cursor scheme across pages, and normalizes every comment to `{text, author, likes, replies, date}` sorted by likes. Its output feeds straight into `survey_label`.
<br/><br/>
- **`creator_snapshot(platform, handle)`** (TikTok/Instagram/YouTube/X): fetches the profile plus about 20 recent posts and computes follower count, median views, likes and comments, **engagement rate by followers**, and last-post date. That's enough to tell whether an account is active, real and the right size.
<br/><br/>
- Key: `SCRAPECREATORS_API_KEY` (100 free credits on signup).

</details>

<br/>
<details>
<summary><b><code>surveys</code></b>: Expected Parrot EDSL (silicon samples and consistent labeling)<br><sub><code>survey_simulate</code> · <code>survey_label</code></sub></summary>

<br/>

- **`survey_simulate(questions, personas, variants, models, iterations)`**:
  - Builds an EDSL `Survey` × `ScenarioList` (message variants, referenced as `{{ scenario.message }}`) × `AgentList` (persona traits; `name` is mapped to `persona`, because EDSL reserves `name`) × `ModelList`.
  - Supported question types: multiple choice, checkbox, linear scale, Likert-5, yes/no, numerical, free text.
  - Returns distributions or means per model × persona × variant, a **cross-model check** (do the models agree on the modal answer? how far apart are their means?), a **variant ranking** for numeric outcomes, and a standing caveat that respondents are simulated.
<br/><br/>
- **`survey_label(texts, instruction, labels?, multi_label, model)`**: one fixed instruction plus a fixed label set (`QuestionMultipleChoice`/`QuestionCheckBox`) over a `ScenarioList` of texts, so labels stay consistent across runs. Without `labels` it produces short free-text themes. Returns a label per item plus totals (count and %).
<br/><br/>
- Auth: `EXPECTED_PARROT_API_KEY` (one key for all models via their proxy, with remote cache), or provider keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`…). Default models come from `DRACONES_EDSL_MODELS`. Library output is redirected away from stdout so it can't corrupt the stdio protocol.

</details>

<br/>
<details>
<summary><b>Proxied vendor toolsets</b> (gateway, off by default)<br><sub>Scite · Consensus · Influencers.club · Apify · Playwright · paper-search-mcp · Semantic Scholar</sub></summary>

<br/>

`DRACONES_PROXIES=scite,consensus,apify,influencers_club,playwright,paper_search,semantic_scholar` mounts vendor MCP servers behind this one. Their tools are namespaced as `scite_*`, `consensus_*`, `apify_*`, `influencers_club_*`, `playwright_*`, `paper_search_*` and `s2_*`. Any proxy that isn't configured is **skipped** with a note on stderr, and the rest keeps working.
<br/><br/>
- **Scite** (`https://api.scite.ai/mcp`): Smart Citations, i.e. whether later papers support or dispute a claim.
<br/><br/>
- **Consensus** (`https://mcp.consensus.app/mcp`): claim-level synthesis over about 220M papers.
<br/><br/>
- **Influencers.club** (`https://mcp-dashboard.influencers.club/mcp`): creator discovery with 40+ filters, plus enrichment.
<br/><br/>
- For these OAuth vendors, run `uv run dracones-mcp auth <name>` once. A browser login opens, and the token is stored in `~/.dracones-mcp/oauth`. We only mount OAuth proxies that have completed this step, so listing tools never blocks on a login.
<br/><br/>
- **Apify** (`https://mcp.apify.com/?tools=<actors>`, bearer `APIFY_TOKEN`): the curated actors in `DRACONES_APIFY_ACTORS` are TikTok, TikTok comments, Instagram, Facebook posts, Reddit and Google Trends. Add TikTok Creative Center actors as needed.
<br/><br/>
- **Playwright** (local `npx @playwright/mcp`): a headed browser with a **persistent profile** in `~/.dracones-mcp/browser-profile`, so a human logs in once (via `request_human`) and the agent reuses the session. Defaults to an 11-tool read-oriented allowlist: no arbitrary JS, uploads or form-filling.
<br/><br/>
- **paper-search-mcp** (local `uvx paper-search-mcp`, no key): indexes that complement OpenAlex, mainly biomedical/public-health and open access. The default allowlist is `search_europepmc, search_pubmed, search_doaj, search_openaire, search_arxiv, read_arxiv_paper`.
  - Tested 2026-12-01: SSRN, CORE, BASE, DBLP and CiteSeerX returned nothing, and Zenodo/HAL crashed, so they're left out.
  - Excluded on purpose: Sci-Hub (`download_scihub`, plus `download_with_fallback`, which tries Sci-Hub by default) and Google Scholar scraping (also reached through `search_papers`' default `sources="all"`).
<br/><br/>
- **Semantic Scholar** (local `uvx s2-mcp-server`, mounted as `s2_*`): only what `papers_search` lacks, i.e. full-text `snippet_search`, exact `match_paper`, and `recommendations` / `multi_recommend`. Arguments go inside `params`. Set `SEMANTIC_SCHOLAR_API_KEY` (passed through), because without it the shared pool rate-limits almost immediately.
<br/><br/>
- Locally launched servers (Playwright, paper-search, S2) are proxied with `mode="auto"`. FastMCP's default mirrors the front client's protocol era, which sent 2026-protocol requests without `initialize` to these handshake-only servers, and every call failed. Playwright was affected too.
<br/><br/>
- `DRACONES_PROXY_TOOLS_<NAME>=a,b,c` cuts any vendor down to an allowlist of its upstream tool names.

</details>

---

## How it works

<details>
<summary><b>Human handoff</b>: MCP elicitation, three paths, picked automatically per client<br><sub><code>core/human.py</code></sub></summary>

<br/>

1. Older clients (protocol ≤ 2025-11-25) that support elicitation get `ctx.elicit()`, so a form appears right away.
<br/><br/>
2. Clients on the 2026-07-28 protocol, which removed server-initiated requests, get an `InputRequiredResult`. The client shows the form and retries the call with the answer attached.
<br/><br/>
3. Clients without elicitation get a `HUMAN_ACTION_REQUIRED` payload. It tells the LLM to ask the user in chat and how to resume, e.g. `request_human(..., human_response=…)` or `services(action="approve", ...)`.

All three paths are covered by tests.

</details>

<br/>
<details>
<summary><b>Spend guard</b>: asks a human before paid calls, proxied tools included<br><sub><code>core/cost.py</code> · middleware</sub></summary>

<br/>

- Each paid tool registers a cost estimator, e.g. x_search about $0.08 or ScrapeCreators credits × about $0.002. Apify and Influencers.club proxied calls get flat estimates.
<br/><br/>
- The human is asked when a call is estimated above `DRACONES_COST_CONFIRM_USD` (default $0.10), or when the session would pass `DRACONES_SESSION_BUDGET_USD` (default $2).
<br/><br/>
- Answers are `approve_once`, `approve_for_session` or `decline`.
<br/><br/>
- When the call doesn't run, the guard returns its message as an error result, so it never conflicts with the tool's output schema.

</details>

<br/>
<details>
<summary><b>Provenance log</b>: every call and every returned URL, on disk<br><sub><code>core/provenance.py</code> · middleware</sub></summary>

<br/>

Every call (tool, args, duration, error, URLs) is appended to `~/.dracones-mcp/logs/YYYY-MM-DD.jsonl`. `urls` holds what the call opened (URL arguments) or returned as results (fields whose whole value is a URL); `linked_urls` holds links that only appeared inside returned text, such as a page body. Text-only results (markdown hit lists, proxied tools) put every URL in `urls`. Benchmark graders can check that cited sources were really retrieved, and the agent can do the same via `sources_retrieved`.

</details>

<br/>
<details>
<summary><b>"Session" = server process</b>: why state is per process</summary>

<br/>

On the 2026 protocol MCP is stateless (`session_id` changes on every request). Each client launches its own stdio process, so spend and retrieved-URL state are scoped per process.

</details>

<br/>
<details>
<summary><b>HTTP layer</b>: retries, throttling, cache<br><sub><code>core/http.py</code></sub></summary>

<br/>

One async httpx client, retries with backoff on 429/5xx (honoring `Retry-After`), per-service throttling, and a sqlite response cache (`~/.dracones-mcp/cache.sqlite`; TTLs range from 15 min for news to 24 h for papers; secrets are never part of cache keys).

</details>

<br/>
<details>
<summary><b>Bot walls</b>: detected and reported, never bypassed</summary>

<br/>

We look for checkpoint markers (Vercel, Cloudflare, CAPTCHA pages). When we find one we raise `BlockedError`, which points the agent to `request_human` or the browser. We never try to get around it.

</details>

<br/>
<details>
<summary><b>Missing keys</b>: the tool stays listed</summary>

<br/>

The tool stays listed and the error names the exact env var and where to get it.

</details>

<br/>
<details>
<summary><b>Output shaping</b>: clipping and slimming<br><sub><code>core/output.py</code></sub></summary>

<br/>

Every long text is clipped with an explicit "truncated, raise max_chars / use offset" marker. Social payloads are slimmed. Lists are capped.

</details>

<br/>
<details>
<summary><b>Server instructions</b>: the rules every client receives on connect</summary>

<br/>

They state the rules: read the playbook first, verify quotes, cite only what was retrieved, never bypass walls or approve spending yourself, and label simulated respondents.

</details>

---

## Layout

```
src/dracones_mcp/
  server.py            build server, toolset filtering, resources/prompts, CLI (serve | list-tools | auth)
  config.py            settings from env / .env (repo root or ~/.dracones-mcp/.env)
  proxies.py           vendor MCP gateway (OAuth, bearer, stdio), allowlists, `auth` command
  core/                http (retries, throttle, cache, bot walls), human (elicitation), cost (spend guard),
                       provenance (JSONL log), output (clipping, html→md, stdout guard)
  tools/               core_tools, service_tools, forums, orgs (org_search adapters), papers, paperqa_tools, media, social, surveys
  data/                sources.yaml, guides/*.md, scrapecreators_endpoints.json
tests/                 offline unit + in-memory MCP tests, stdio end-to-end test, live tests (-m live)
scripts/smoke.py       call one tool per toolset and eyeball the output
scripts/compare/       web UI: ask Claude Code / Codex a question, see answers with vs without the MCP
```

## Answer comparator across models + with vs without the MCP

```
uv run python scripts/compare/server.py      # opens http://127.0.0.1:8765
```

It runs once per CLI (Claude Code, Codex) **without** and once **with** the Dracones MCP, in parallel, in a clean environment. Showcasts results + follows trace, time, tokens, cost.

- **Claude**: empty temp folder as the working directory, `--setting-sources ""` (no user or project settings, plugins, CLAUDE.md or account-synced skills), `--strict-mcp-config`, auto-memory off, no saved session. Built-in tools are limited to `WebSearch,WebFetch`.
- **Codex**: empty temp folder, `--ignore-user-config --ignore-rules --ephemeral`, ChatGPT apps/plugins/hooks turned off, live web search, read-only sandbox.

Both use your existing CLI logins. To change the tool set or which features are off, edit the constants at the top of `scripts/compare/server.py`.

The **Dracones MCP** drawer (bottom left) shows what the MCP exposes, and lets you change the setup for the next runs. You can add, change or remove API keys, turn vendor proxies on or off, sign in to the OAuth vendors (it runs `dracones-mcp auth <name>`, which opens your browser), and install extras (`uv sync --inexact --extra <name>`, which keeps the extras you already have). Changes go to the repo's `.env`, which is gitignored and is the file the arms' MCP loads last. Key values never go back to the page. A variable set in the shell that started the UI overrides `.env`, so the drawer marks it as read-only.

## Up next

- [ ] Curating the list of sources and guides.
- [ ] Shrinking context returned by MCP
- [ ] Direct more depth reading of top sources?
- [ ] Research into what kinds of prompts elicit the most useful behavior.

- [ ] Influencer databases with audience data: Modash and HypeAuditor adapters (sales-gated).
- [ ] TikTok Creative Center (trends, sounds, top ads): there's no public API, so it relies on Apify actors or the browser.
- [ ] Official Meta Ad Library API. Reddit API. Congress.gov and Open States APIs (bill status). Podscan (podcast transcript search).
