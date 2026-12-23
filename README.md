# Dracones MCP

MCP server for Dracones / AI-safety comms teams.

| Toolset | What it does |
|---|---|
| core | A curated list of about 90 sources, playbook for tasks, page, PDF and spreadsheet reading (with poll tables as clean rows), double-checking quotes, numbers, dates and attributions, a coverage checklist, handing steps to a human. |
| aisafety | Search and reading for LessWrong, the Alignment Forum and the EA Forum, plus AI-safety newsletters. `org_search` searches inside 38 org and pollster sites that have no API (FLI, AIPI, Pew, YouGov, Gallup, Quinnipiac, Navigator, Epoch…). |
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

Every tool belongs to a toolset. `DRACONES_TOOLSETS=core,aisafety,research,media,social,surveys` (default: all) decides what's exposed. `core` is always on. The default surface is **24 tools** (plus `survey_label`, `paper_download` and `paperqa_ask` when their extras are installed). We should try to keep it small and focused, because many tools make every LLM worse at picking the right one. Run `uv run dracones-mcp list-tools` to see the current set.

<details>
<summary><b><code>core</code></b>: knowledge map, verification, human handoff (always on)<br><sub><code>find_sources</code> · <code>get_guide</code> · <code>fetch_page</code> · <code>verify_quote</code> · <code>verify_citation</code> · <code>sources_retrieved</code> · <code>research_coverage</code> · <code>request_human</code> · <code>services</code></sub></summary>

<br/>

- **`find_sources(topic, kind?)`**: keyword search over a curated registry (`src/dracones_mcp/data/sources.yaml`, about 90 entries; the 38 with a working `search:` block are also searchable inside with `org_search`). It covers AI-safety forums and newsletters, orgs, polling (Pew, YouGov, AIPI, Gallup, AP-NORC, Quinnipiac, Marist, Morning Consult, Echelon, Navigator…), persuasion research, analog campaigns (Yale climate comms, Truth Initiative), legislation (Congress.gov, GovInfo hearings, Open States), incident databases, news, ad libraries, survey panels and methods guides. Each entry says **which tool to use** for it and gives caveats (bias, paywall, advocacy-funded…). Topic tags score above name/notes matches.
<br/><br/>
- **`get_guide(name?)`**: playbooks in `data/guides/*.md`, one per Notion task category (`finding-studies`, `public-opinion`, `finding-quotes`, `media-coverage`, `influencers`, `ideation`, `predicting-reactions`, `sentiment`, `survey-writing`) plus `overview` and `human-handoff`. The names are an enum in the tool schema, and loose spellings (`finding studies`, `Finding_Studies`) are normalized. Each gives a tool sequence, quality checklists and pitfalls. Also exposed as resources (`dracones://guides/{name}`) and prompts.
<br/><br/>
- **`fetch_page(url, max_chars, offset, find?, pages?, tables?, look?)`** (`core/documents.py`, `core/pdf.py`, `core/page_parts.py`, `core/pictures.py`): web pages → readable markdown, PDFs → text per page, `.xlsx`/CSV/public Google Sheets → rows, Datawrapper charts → their data. LessWrong/AF/EA Forum URLs go through the forums' own APIs. Long pages are paged with `offset`.
  - `find="term|synonym"` returns only where the text occurs: PDF page, `char_offset` (then read around it with `offset`) and a snippet. Multi-word terms match across line breaks.
  - `tables=true, pages="4-6"` rebuilds a PDF's tables as rows and columns, with blank cells left blank. Plain text extraction drops them, which shifts every number after the gap. Tables with drawn borders are read from the borders (AP-NORC). The rest are rebuilt from word positions (YouGov, Navigator, Quinnipiac, AIPI), including questions printed to the left of their answers (Navigator). `table_pages` says where the tables are.
  - **Charts aren't dropped silently.** Each one leaves a `[CHART 2 not shown: …]` marker in the text and an entry with its link in `charts_not_shown`. "See chart 37" mentions and PDF pages that are mostly pictures are flagged too. On pages full of percentages, PNGs without a description count as probable charts (AP-NORC, Ipsos and IFS publish them that way). Pictures that belong to "related article" boxes don't.
  - **Charts can be looked at.** `fetch_page` on an image URL returns the picture itself, and `look=true, pages="12"` returns PDF pages as pictures (up to 3 per call), so a model that sees images can read the printed numbers. Checked in Claude Code. The result says to use only printed numbers and to tell the reader they came from a chart, because `verify_quote` can't check a picture.
  - **Primary documents.** Links to toplines, crosstabs, questionnaires and full reports are listed under `primary_documents`, and `next_step` tells the model to open them before citing the page's numbers, until it has.
  - `published` gives the page's date, and `age_note` warns when it's over a year old.
  - Failures say what happened (refused, bot wall, 404, unreachable, empty page) and what to try instead. AWS's silent wall (an empty HTTP 202) is recognized. A dead site costs at most about 35 s.
<br/><br/>
- **`verify_quote(quote?, url | text, claim?, speaker?, date?)`** (`core/quotes.py`): checks what's about to be written against its source. Every result is in the source's own wording (`matched_text`), so it can be copied.
  - `quote`: `exact`, `near_verbatim` (small differences, listed in `differences`), `altered` (a number or its sign, a negation, a direction word such as support/oppose, a degree such as somewhat/strongly, or a content word such as Democrats/Republicans is different; see `problems`), `paraphrase_or_partial`, `not_found`. "61%", "61 percent" and "sixty-one percent" are the same, and so are "don't" and "do not". A `warning` appears when the source has a "not" right before the quoted words. Quotes with "…" are checked piece by piece, in order.
  - `claim`: every number in it must be in the source with the same unit and scale ("1,200,000" = "1.2 million", but "5%" isn't "$5 billion"), otherwise `number_not_in_source`. It says when a number is a rounding (`rounded_from`), the same share in words (`said_in_words`: 60% for "6 in 10"), a sum or difference of the claim's other numbers (`calculated_from`), or has the opposite sign in the source. Then the checker model (see `verify_citation`) judges the closest passages. Without a checker, it returns the passages to compare.
  - `speaker`: whether the source names them near the quote, elsewhere, or not at all, or names somebody else with that surname (`different_person_in_source`). `date`: whether it matches the publication date or appears in the text, in any common format. A day with another year, or with no year, is reported as such.
  - For YouTube URLs it checks the transcript and returns a **timestamped link**.
<br/><br/>
- **`verify_citation(title | doi, first_author?, year?, claim?, full_text?)`**: resolves a DOI via OpenAlex (Crossref fallback) and checks the title, first author and year against it, or fuzzy-matches the title against OpenAlex candidates, with penalties for an author or year mismatch and for datasets/reviews. Verdicts: `verified`, `likely_match_check_details`, `doi_title_mismatch` (real DOI, different paper, with `title_matches` when the title points elsewhere), `not_found_possibly_fabricated`. Returns compact metadata, never the abstract, to save the agent's context.
  With `claim`, a small model (`DRACONES_CHECKER_MODEL`, default Claude Haiku 5.5) reads the abstract, plus about 3 excerpts of the open-access full text with `full_text=true` (picked by word overlap, reference list dropped). It returns `supports` / `partially` / `contradicts` / `not_addressed` and the sentence that shows it. That sentence is then checked against the text with `verify_quote`'s matcher. If it isn't there, the verdict becomes `uncertain`. Results are cached for 30 days. Checker backend (`DRACONES_CHECKER`): `auto` (default) uses the `claude` CLI on the user's Claude subscription when the server was started by Claude Code (`CLAUDECODE=1`), else the Anthropic API if `ANTHROPIC_API_KEY` is set, else skips the claim check. `claude-cli`, `api`, `off` force one. Measured cost: about 1.3k Haiku tokens per check on an abstract, 2.5k with full text (the CLI adds about 550 of these), and 150–850 characters back to the agent.
<br/><br/>
- **`sources_retrieved(limit)`**: the URLs tools opened or returned as results this session, grouped by tool and deduplicated, read from the provenance log. Links that only appear inside a fetched page's text don't count (nobody opened them), and failed calls record nothing. The agent uses it to check its citations before answering. It also lists primary documents that were linked but never opened.
<br/><br/>
- **`research_coverage(topics?, answered?, web_searches?, start_over?)`** (`core/coverage.py`): a checklist for a research question. The model says which topics a complete answer needs, and the tool shows which are still empty, what was searched, which routes were never tried (its own web search included, which it reports through `web_searches`) and which primary documents are unread. Search results repeat the empty topics as a reminder. After a few searches without a topic list they suggest making one, with starting points for that kind of question. Primary documents that couldn't be opened are marked `tried`. The `public-opinion` guide has a default topic list.
<br/><br/>
- **`request_human(kind, instructions, url?)`**: hands a step to a human (hard-to-access source worth fetching by hand, login, CAPTCHA/bot wall, forbidden site, paywall, judgement call, offline action). See *Human handoff* below.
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
  - The EA Forum is a separate site and database (`forum.effectivealtruism.org`), so LessWrong results never include it. `site="both"` searches LessWrong (which also carries AF posts) and the EA Forum in parallel. If one site fails, the other's results still come back.
  - **EA Forum**: the main site shows scripts a bot checkpoint, so we use `forum-bots.effectivealtruism.org`, the read-only mirror its operators run for bots and agents (at most 1 request per second, as its robots.txt asks). Search, posts, comments, tags and listings all work there. Links in the output point to `forum.effectivealtruism.org`. If the mirror is down, posts are read from the Internet Archive's copy (and say so), and searches return a ready `site:` query for the model's own web search.
  - Results over a year old are marked `STALE`.
<br/><br/>
- **`org_search(query, sources?, kind?, since?, limit)`**: searches *inside* AI-safety orgs and pollsters, most of which have no API. It runs every source in the registry that has a `search:` block (or only `sources=[ids]` / `kind="polling"`) concurrently. Results are page/PDF links ranked by match and age, and errors are reported per source without failing the rest. One adapter per site type (each checked against the live sites on 2026-12-23).
  - **Time limits**: each source has its own (`timeout:` in `sources.yaml`, default 10 s, at most 15 s). What's ready is returned. Slow sites are listed under `unfinished` and keep loading in the background, so a second call gets them from the cache.
  - **It says what it isn't**: every response starts with `scope_warning` (these sites only, not the web) and has `run_these_too`, with ready queries for the model's own web search.
  - **Age**: results older than about six months rank lower, and anything over a year old is marked `stale`. Sitemap dates are labelled `last modified`, because sites re-stamp old pages, and never rank as high as a real recent date. Dates are also read from addresses (`/2023/5/10/`, `…-december-4-7-2026`).
  - **No match isn't nothing**: when a site has no title matching an AI question, its AI polls in general are returned lower down, marked `loose_match`, because a topline often covers a topic its title doesn't name.

<details>
<summary><code>org_search</code> adapters, scoring, and adding a site</summary>

| Method | How | Sources |
|---|---|---|
| `wordpress` | WordPress REST search `/wp-json/wp/v2/search`. FLI's "API" is this, and it includes its custom types (open letters, AI Safety Index, documents), returned as `type`. `strict` sites keep only title matches because their ranking is noise. | FLI, Rethink Priorities, AI Impacts, Pew (strict), AP-NORC (strict), Marist, PRRI, Cygnal, Public First, More in Common, Navigator, Harris, Emerson, Marquette, Siena (strict), KFF (strict), Public Consultation, Elon |
| `substack` | `/api/v1/archive?search=` | ControlAI (controlai.news), AI Safety Newsletter (CAIS), Epoch |
| `sitemap` | scores the slug words of the URLs in the site's sitemap (follows sitemap indexes, optional `filter`/`path`, `host_rewrite` for HAI's broken `127.0.0.1` hosts), 24 h cache | AIPI, CAIS, ControlAI, PauseAI, Gallup (`sitemap-content-poll`, ~18k URLs), YouGov (`en-us/sitemap-articles.xml`), Ipsos US, Morning Consult, Echelon, Data for Progress, Searchlight, IFS, Epoch, Epoch polling, AI Index. If a site renames its sitemaps and the `filter` matches nothing, that's reported as an error |
| `listing` | scores the links on an index page (anchor text + URL; generic anchors like "PDF" take the URL's words) | GovAI `/research`, PauseAI `/polls-and-surveys` + `/quotes`, Epoch `/data/polling`, Quinnipiac, Washington Post polls (joint polls with ABC and Ipsos), AI Index |
| `rss` | keyword-filtered feed | AIPI |

- Scoring: title + snippet + URL slug against the query, with words weighted by rarity on that site. On YouGov "poll" is in thousands of URLs, so a page matching only "poll" drops out. Folds "artificial intelligence"→"ai" and "super intelligence"→"superintelligence". Title/URL-only methods need at least half the weighted query. Each source's best hit is shown first, so big sites don't crowd out small ones.
<br/><br/>
- Sitemap and listing fetches respect robots.txt. Bot walls raise `BlockedError` (shown per source).
<br/><br/>
- Monmouth is in the registry but not searchable: its site search returns nothing to scripts, and we found no reports after December 2024. The entry says so and points to a web search.
<br/><br/>
- Add a site by adding a `search:` block to its entry in `sources.yaml`. No code change is needed (the format is documented at the top of the file).

</details>

<br/><br/>

- **`forum_post(post, include_comments, comment_sort, comment_limit)`**: `/api/post/<id>?compact=1` plus `/api/post/<id>/comments?sort=top|new|old`. Accepts a URL (greaterwrong.com links too), 17-char id or slug. If one forum doesn't have a bare id, the other is tried. Paged with `offset`.
<br/><br/>
- **`forum_list(site, view, after, before, tag, min_karma)`**: `top`/`new` within a date window goes through **ForumMagnum GraphQL** (`posts(input:{terms:{view, after, before, karmaThreshold}})`). `curated` and `tag` go through the markdown API (GraphQL on the EA Forum).
- **LessWrong outages:** lesswrong.com and alignmentforum.org share one database. If lesswrong.com is unreachable (no connection, or 429/5xx after a retry), every forum call and `fetch_page` on a LessWrong post falls back to the same endpoint on alignmentforum.org. For the next 10 minutes, calls go straight there. Posts, comments and search are complete on the mirror. Listings (`forum_list` top/new/tag/curated) only include AF posts, and the response says so. Links stay on lesswrong.com for citing.
<br/><br/>
- **`feeds_recent(sources?, days, query?)`**: fetches the RSS feeds in the registry concurrently: AI Safety Newsletter, Transformer, Import AI, Zvi, Power Law, Understanding AI, Hyperdimensional, Obsolete, AI Futures, Epoch, ACX, ControlAI and Techmeme. It filters by date and keywords and sorts newest first.
<br/><br/>

</details>

<br/>
<details>
<summary><b><code>research</code></b>: scholarly literature in all fields<br><sub><code>papers_search</code> · <code>paper</code> · <code>paper_download</code> + <code>paperqa_ask</code> (optional)</sub></summary>

<br/>

- **`papers_search(query, source, from_year, to_year, field, preprints_only, open_access_only, sort)`**:
  - Default source is **OpenAlex**: free, covers social science, psychology, communication, public health and marketing, plus preprints. `field` maps to OpenAlex field ids (psychology=32, social sciences=33, …). `preprints_only` filters `type:preprint` (PsyArXiv/SocArXiv/SSRN/arXiv). `sort` can be relevance, citations or recent.
  - `source="semanticscholar"|"both"` adds Semantic Scholar (TLDRs, different ranking) and runs in parallel.
  - Each result has title, first authors, year, venue, cited_by, DOI, OA PDF link and the first ~300 characters of the abstract (or Semantic Scholar's TLDR), which is enough to choose from. The model then calls `paper(<doi>)` for the full abstract. `abstracts="full"|"none"` changes that. With `source="both"`, a paper found by both is listed once.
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

- **`video_search(query, sort)`**: YouTube search via yt-dlp (`ytsearch`/`ytsearchdate`, flat extraction, nothing downloaded). Returns id, title, channel, duration, views and an approximate date (YouTube only says "2 years ago").
<br/><br/>
- **`video_transcript(url, query?, window_s, languages, whisper_model)`**:
  - **YouTube**: free, via `youtube-transcript-api`, cached for 7 days. Falls back to any available caption track.
  - With `query` (supports `"exact phrases"`), returns only matching passages, each with a `&t=Ns` deep link. Matching runs over pairs of adjacent caption segments, so phrases split across captions still match.
  - **TikTok/Instagram/Facebook/X/Reddit/LinkedIn/Rumble**: routed to ScrapeCreators transcript endpoints (paid). WEBVTT is stripped to text.
  - **No captions, podcasts, other audio** (only with `--extra whisper`): yt-dlp downloads the audio and faster-whisper transcribes it locally (`whisper_model`, default `base`). Free but slow, cached for 30 days, and the response notes that it's a machine transcription. Without Whisper, these cases return an error that says how to install it.
<br/><br/>
- **`news_search(query, days, mode, source, sort)`**:
  - **GDELT DOC 2.0** supports full query syntax (`sourcecountry:US`, `domain:`, phrases) and returns article URLs. `site:` and `domain:` both work with either source: we translate them. `mode="articles"` returns stories. `volume_timeline`/`tone_timeline` return coverage per day, which shows when a story peaked.
  - GDELT allows about 1 request per 5 s per IP and keeps refusing for a while after a burst. We send one request at a time and leave 6 s after each answer, across every server process on the machine (shared through the cache DB, since A/B arms and parallel sessions share the IP). A search waits up to 30 s in that queue. Results are in English unless the query sets `sourcelang:` or `sourcecountry:`. After a 429 we don't retry: every process skips GDELT for 2 minutes and fails fast. Article searches **fall back to Google News RSS** when GDELT is rate-limited or unreachable, and timeline errors say which of the two happened. `source="googlenews"` queries it directly. Google News results have headline, outlet, outlet site and date but **no article link**: its redirect links open a consent page instead of the article, so we drop them. Instead, each headline has a ready-made `web_search` query (`"headline" site:outlet.com`) for the model to find and read the article. (Bing News has real links, but its terms only allow personal RSS readers.) Default `limit` is 10.

</details>

<br/>
<details>
<summary><b><code>social</code></b>: X, TikTok, Instagram, YouTube, Facebook, Reddit, ad libraries<br><sub><code>x_search</code> · <code>social_fetch</code> · <code>social_comments</code> · <code>creator_snapshot</code></sub></summary>

<br/>

- **`x_search(request, from_date, to_date, only_handles, exclude_handles, image/video understanding)`**:
  - Calls the xAI Responses API with the server-side `x_search` tool (keyword, semantic, user and thread search). Grok gets instructions to report only fetched posts, with URL, handle, date, a verbatim excerpt and engagement.
  - We return Grok's text as `findings_model_generated` plus the **cited post URLs** (from `url_citation` annotations) and usage counts.
  - Slow (1–3 minutes), so repeats are cached: the same question returns at once and costs nothing for 6 hours, or 7 days when `to_date` is in the past. Case, spacing and handle order don't matter. `fresh=true` searches again. A timeout isn't retried, because that doubles the wait and the bill.
  - Model comes from `XAI_MODEL`. About $0.05–0.15 per call (X Search bills $5 per 1k posts fetched, plus tokens).
<br/><br/>
- **`social_fetch(endpoint?, params?, platform?, search?, raw?)`**: one tool for about 130 ScrapeCreators endpoints (`data/scrapecreators_endpoints.json`, built from their OpenAPI spec; shopping, music, GitHub and similar are left out), instead of 130 separate tools. They cover profiles, posts, keyword/hashtag search, trending feeds, comments, transcripts, **TikTok audience demographics**, **creator email finder**, and the **Meta / Google / LinkedIn / TikTok / Reddit ad libraries**.
  - Without `endpoint` it browses the catalog (free, no key needed): no args lists platforms, `platform=`/`search=` list endpoints with their params (`*` = required).
  - With `endpoint` + `params` it calls the endpoint. It checks the endpoint and the required and known params against the catalog, adds `trim=true` where supported, and strips media/tracking noise from the response (avatars, CDN URLs, bitrates…) while keeping text, counts (zeros included), ids, links and **cursors** for paging.
<br/><br/>
- **`social_comments(url, max_comments, min_likes)`**: detects the platform (TikTok, Instagram, YouTube, Facebook or Reddit), follows each platform's cursor scheme across pages, and normalizes every comment to `{text, author, likes, replies, date}` sorted by likes. Its output feeds straight into `survey_label`.
<br/><br/>
- **`creator_snapshot(platform, handle)`** (TikTok/Instagram/YouTube/X): fetches the profile plus about 20 recent posts and computes follower count, median views, likes and comments, **engagement rate by followers**, and last-post date. That's enough to tell whether an account is active, real and the right size. **X is different**: the endpoint only returns the account's ~100 most popular posts, in no order, so the result says `last_post_seen` and `popular_posts`, with a note that activity needs an `x_search`.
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
- Parallel calls count each other: an estimate is reserved before the call runs and released if it fails. Only one prompt is open at a time, and calls waiting behind it check again once it's answered. Two "once" approvals allow two calls.
<br/><br/>
- Answers are `approve_once`, `approve_for_session` or `decline`. Over the session budget, "once" covers that call only, while "for session" also adds another session budget (the prompt says how much).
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

One async httpx client, retries with backoff on 429/5xx (honoring `Retry-After`), per-service throttling, and a sqlite response cache (`~/.dracones-mcp/cache.sqlite`; TTLs range from 15 min for news to 24 h for papers; secrets are never part of cache keys). Entries are compressed, and expired ones are deleted the first time a server opens the cache and every few hundred writes.

PDFs are files in `~/.dracones-mcp/pdfs` (kept 7 days, at most 300 MB), never database rows, and their extracted text is cached. Parallel reads of the same URL share one download.

Certificates are checked against the system's trust store (`truststore`), which also handles sites that forget to send an intermediate certificate.

</details>

<br/>
<details>
<summary><b>Bot walls</b>: detected and reported, never bypassed</summary>

<br/>

We look for checkpoint markers (Vercel, Cloudflare, CAPTCHA pages). When we find one we raise `BlockedError` right away, without retrying. A plain 403 raises `RefusedError`, which says it's the site's choice and not an API-key problem. Both point the agent to its own web search for another copy, then to `request_human` or the browser. We never try to get around a wall.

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

They state the rules: read the playbook first, list the topics to cover, always search the web too, open the primary documents, prefer recent evidence, give complete answers (Claude Code asks for very short ones by default), verify quotes and numbers, cite only what was retrieved, never bypass walls or approve spending yourself, and label simulated respondents.

</details>

---

## Layout

```
src/dracones_mcp/
  server.py            build server, toolset filtering, resources/prompts, CLI (serve | list-tools | auth)
  config.py            settings from env / .env (repo root or ~/.dracones-mcp/.env)
  proxies.py           vendor MCP gateway (OAuth, bearer, stdio), allowlists, `auth` command
  core/                http (retries, throttle, cache, bot walls), human (elicitation), cost (spend guard),
                       provenance (JSONL log), output (clipping, html→md, stdout guard),
                       documents (any URL → text), pdf (file cache, tables), page_parts (charts, primary
                       documents, dates), quotes (matching), coverage (checklist), recency (age)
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

- **Claude**: empty temp folder as the working directory, `--setting-sources ""` (no user or project settings, plugins, CLAUDE.md or account-synced skills), `--strict-mcp-config`, auto-memory off, no saved session. Built-in tools are limited to `WebSearch,WebFetch`. Claude Code's own prompt asks for very short answers, so the **length** picker (default: full) tells both arms to give complete ones. "default" leaves Claude Code's style alone.
- **Codex**: empty temp folder, `--ignore-user-config --ignore-rules --ephemeral`, ChatGPT apps/plugins/hooks turned off, live web search, read-only sandbox.

Both use your existing CLI logins. To change the tool set or which features are off, edit the constants at the top of `scripts/compare/server.py`.

## Pending

- [ ] Curating the list of sources and guides.
- [ ] Direct more depth reading of top sources?

<br />

- [ ] Influencer databases with audience data: Modash and HypeAuditor adapters (sales-gated).
- [ ] TikTok Creative Center (trends, sounds, top ads): there's no public API, so it relies on Apify actors or the browser.
- [ ] Official Meta Ad Library API. Reddit API. Congress.gov and Open States APIs (bill status). Podscan (podcast transcript search).
