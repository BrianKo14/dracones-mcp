"""In-memory MCP client tests: toolsets, human handoff (all 3 paths), spend guard,
provenance. No network."""

import importlib.util
import json

import pytest
from fastmcp import Client, FastMCP

from dracones_mcp.config import get_settings, reset_settings
from dracones_mcp.core.cost import CostGuardMiddleware, register_cost
from dracones_mcp.core.provenance import ProvenanceMiddleware
from dracones_mcp.server import build_server
from dracones_mcp.tools import core_tools, service_tools


def _payload(result):
    if result.is_error:  # spend-guard / handoff messages come back as error results
        return json.loads(result.content[0].text)
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    return json.loads(result.content[0].text)


async def test_all_toolsets_listed():
    async with Client(build_server()) as c:
        names = {t.name for t in await c.list_tools()}
    for n in ("find_sources", "forum_search", "org_search", "papers_search", "video_transcript", "news_search",
              "x_search", "social_fetch", "social_comments", "creator_snapshot", "survey_simulate",
              "request_human", "services", "verify_quote", "verify_citation", "paper", "research_coverage"):
        assert n in names, n
    for gone in ("spend_control", "social_endpoints", "paper_get", "paper_citations", "audio_transcribe"):
        assert gone not in names, gone  # merged into services / social_fetch / paper / video_transcript


async def test_toolset_filter(monkeypatch):
    monkeypatch.setenv("DRACONES_TOOLSETS", "aisafety")
    reset_settings()
    async with Client(build_server()) as c:
        names = {t.name for t in await c.list_tools()}
    assert "forum_search" in names and "find_sources" in names  # core always on
    assert "papers_search" not in names and "x_search" not in names


async def test_proxies_off_by_default_and_skip_unconfigured(monkeypatch):
    monkeypatch.setenv("DRACONES_PROXIES", "scite,apify")  # neither is authorized/configured
    reset_settings()
    async with Client(build_server()) as c:
        names = {t.name for t in await c.list_tools()}
    assert not any(n.startswith(("scite_", "apify_")) for n in names)
    assert "find_sources" in names


async def test_research_proxies_config(monkeypatch):
    from dracones_mcp.proxies import build_client

    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "s2key")
    reset_settings()
    s = get_settings()
    cfg, _ = build_client(s, "paper_search")
    assert cfg["mcpServers"]["paper_search"]["command"] == "uvx"
    allow = s.proxy_allowlist("paper_search")
    assert "search_europepmc" in allow and not any("scihub" in t or "fallback" in t or "google" in t for t in allow)
    assert "search_papers" not in allow  # its default sources="all" includes Google Scholar scraping
    cfg, _ = build_client(s, "semantic_scholar")
    assert cfg["mcpServers"]["semantic_scholar"]["env"] == {"SEMANTIC_SCHOLAR_API_KEY": "s2key"}
    assert "semantic_scholar_snippet_search" in s.proxy_allowlist("semantic_scholar")


def test_stdio_proxies_negotiate_their_own_protocol(monkeypatch):
    """Regression: by default a proxy mirrors the front client's protocol era, so 2026-protocol
    clients reached handshake-only stdio servers (Playwright, paper-search) without `initialize`
    and every call failed. Local stdio backends must be created with mode='auto'."""
    import fastmcp.server as fs

    from dracones_mcp.proxies import mount_proxies

    seen = {}

    def fake_create_proxy(target, name, mode=None):
        seen[name] = mode
        return FastMCP(name)

    monkeypatch.setattr(fs, "create_proxy", fake_create_proxy)
    monkeypatch.setenv("DRACONES_PROXIES", "paper_search,playwright")
    reset_settings()
    mount_proxies(FastMCP("t"), get_settings())
    assert seen == {"paper_search-proxy": "auto", "playwright-proxy": "auto"}


async def test_org_search_mocked():
    import httpx
    import respx

    from dracones_mcp.tools import orgs

    registry = [
        {"id": "wp", "name": "WP org", "url": "https://wp.example.org", "kind": "org",
         "search": [{"method": "wordpress"}]},
        {"id": "ss", "name": "Substack org", "url": "https://ss.example.org", "kind": "org",
         "search": [{"method": "substack", "base": "https://news.example.org"}]},
        {"id": "broken", "name": "Broken", "url": "https://broken.example.org", "kind": "polling",
         "search": [{"method": "sitemap"}]},
    ]
    orig = orgs.searchable_sources
    orgs.searchable_sources = lambda: registry
    try:
        with respx.mock(assert_all_called=False) as m:
            m.get("https://wp.example.org/wp-json/wp/v2/search").mock(return_value=httpx.Response(200, json=[
                {"title": "Poll: voters back a superintelligence ban", "url": "https://wp.example.org/poll-ban/",
                 "subtype": "post"},
                {"title": "Open letter", "url": "https://wp.example.org/open-letter/x/", "subtype": "open-letter"}]))
            m.get("https://news.example.org/api/v1/archive").mock(return_value=httpx.Response(200, json={
                "posts": [{"title": "New Poll: People Don't Want Superintelligence", "post_date": "2026-03-12T10:00:00Z",
                           "canonical_url": "https://news.example.org/p/new-poll", "subtitle": "results"}],
                "nextCursor": None}))
            m.get("https://broken.example.org/robots.txt").mock(return_value=httpx.Response(404))
            m.get("https://broken.example.org/sitemap.xml").mock(return_value=httpx.Response(500))
            async with Client(build_server()) as c:
                r = await c.call_tool("org_search", {"query": "superintelligence poll"}, raise_on_error=False)
                bad = await c.call_tool("org_search", {"query": "poll", "sources": ["nope"]}, raise_on_error=False)
    finally:
        orgs.searchable_sources = orig
    assert not r.is_error, r.content[0].text
    p = _payload(r)
    urls = [i["url"] for i in p["results"]]
    assert urls[:2] == ["https://wp.example.org/poll-ban/", "https://news.example.org/p/new-poll"] or \
        set(urls[:2]) == {"https://wp.example.org/poll-ban/", "https://news.example.org/p/new-poll"}
    assert "https://wp.example.org/open-letter/x/" in urls  # WordPress matched it in the body: kept, lower score
    assert p["failed"]["broken"] and set(p["sources_with_hits"]) == {"wp", "ss"}
    assert "not the web" in p["scope_warning"] and list(p)[0] == "scope_warning"
    assert "site:broken.example.org superintelligence poll" in p["run_these_too"]["your_web_search"]
    assert bad.is_error and "Searchable ids" in bad.content[0].text


async def test_org_search_returns_partial_results_when_a_site_is_slow(monkeypatch):
    import asyncio
    import time

    from dracones_mcp.tools import orgs

    finished = []

    async def adapter(cfg, query, qtok, limit):
        await asyncio.sleep(cfg["wait"])
        finished.append(cfg["wait"])
        return [{"title": "ai poll", "url": f"https://x.example/{cfg['wait']}", "date": cfg["date"], "score": 1.0}]

    monkeypatch.setitem(orgs.ADAPTERS, "rss", adapter)
    monkeypatch.setattr(orgs, "searchable_sources", lambda: [
        {"id": "old", "url": "https://old.example", "kind": "polling", "search": [{"method": "rss", "wait": 0, "date": "2021-01-01"}]},
        {"id": "new", "url": "https://new.example", "kind": "polling", "search": [{"method": "rss", "wait": 0.01, "date": "2026-12-01"}]},
        {"id": "slow", "url": "https://slow.example", "kind": "polling", "timeout": 0.2,
         "search": [{"method": "rss", "wait": 0.5, "date": None}]}])
    async with Client(build_server()) as c:
        t = time.monotonic()
        p = _payload(await c.call_tool("org_search", {"query": "ai poll"}))
        assert time.monotonic() - t < 0.45
        await asyncio.sleep(0.5)
    assert [r["source"] for r in p["results"]] == ["new", "old"]  # same match: the recent one leads
    assert "years old" in p["results"][1]["stale"]
    assert "slow" in p["unfinished"] and "sources=['slow']" in p["unfinished_tip"]
    assert 0.5 in finished  # it kept loading for the next call


async def test_sitemap_filter_that_matches_nothing_is_an_error():
    import httpx
    import respx

    from dracones_mcp.core import http
    from dracones_mcp.tools import orgs

    with respx.mock() as m:
        m.get("https://s.example/robots.txt").mock(return_value=httpx.Response(404))
        m.get("https://s.example/sitemap.xml").mock(return_value=httpx.Response(
            200, text="<sitemapindex><sitemap><loc>https://s.example/renamed.xml</loc></sitemap></sitemapindex>"))
        with pytest.raises(http.UpstreamError, match="update sources.yaml"):
            await orgs._sitemap_pages({"url": "https://s.example/sitemap.xml", "filter": "polls"})


async def test_eaforum_goes_through_the_official_mirror():
    import httpx
    import respx

    pid = "ConFiY9cRmg37fs2p"
    with respx.mock() as m:  # any request to the main site would fail the test
        m.post("https://forum-bots.effectivealtruism.org/api/search").mock(return_value=httpx.Response(200, json=[{
            "nbHits": 1, "hits": [{"objectID": pid, "title": "AI poll", "slug": "ai-poll", "baseScore": 9,
                                   "postedAt": "2026-01-02T00:00:00Z", "authorDisplayName": "Jo", "body": "text"}]}]))
        m.post("https://forum-bots.effectivealtruism.org/graphql").mock(return_value=httpx.Response(200, json={"data": {"post": {
            "result": {"_id": pid, "title": "AI poll", "slug": "ai-poll", "baseScore": 9, "postedAt": "2026-01-02T00:00:00Z",
                       "user": {"displayName": "Jo"}, "tags": [], "contents": {
                           "markdown": "See https://forum-bots.effectivealtruism.org/posts/x"}}}}}))
        async with Client(build_server()) as c:
            found = _payload(await c.call_tool("forum_search", {"query": "poll", "site": "eaforum"}))
            page = _payload(await c.call_tool("fetch_page", {"url": f"https://forum.effectivealtruism.org/posts/{pid}/ai-poll"}))
    assert f"https://forum.effectivealtruism.org/posts/{pid}/ai-poll" in found
    assert page["title"] == "AI poll" and page["published"] == "2026-01-02" and "forum-bots" not in page["content"]


async def test_prompts_and_resources():
    async with Client(build_server()) as c:
        prompts = {p.name for p in await c.list_prompts()}
        assert "playbook_finding_quotes" in prompts
        r = await c.read_resource("dracones://guides/overview")
        assert "which tool" in r[0].text.lower()


async def test_missing_key_message():
    async with Client(build_server()) as c:
        r = await c.call_tool("social_fetch", {"endpoint": "/v1/tiktok/search/keyword",
                                               "params": {"query": "AI"}}, raise_on_error=False)
    assert r.is_error and "SCRAPECREATORS_API_KEY" in r.content[0].text


async def test_social_fetch_validates_params(monkeypatch):
    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "dummy")
    reset_settings()
    async with Client(build_server()) as c:
        r = await c.call_tool("social_fetch", {"endpoint": "/v1/tiktok/search/keyword",
                                               "params": {"q": "AI"}}, raise_on_error=False)
        assert r.is_error and "Missing required" in r.content[0].text
        r = await c.call_tool("social_fetch", {"endpoint": "/v9/nope", "params": {}}, raise_on_error=False)
        assert r.is_error and "Unknown endpoint" in r.content[0].text


async def test_social_fetch_browses_catalog_without_key():
    async with Client(build_server()) as c:  # no SCRAPECREATORS_API_KEY: browsing is free and local
        plats = _payload(await c.call_tool("social_fetch", {}))
        assert plats["platforms"]["tiktok"] > 0
        eps = _payload(await c.call_tool("social_fetch", {"platform": "tiktok", "search": "comments"}))
        assert eps["count"] > 0 and all("comment" in (e["endpoint"] + e["what"] + e["desc"]).lower()
                                        for e in eps["endpoints"])


async def test_video_transcript_falls_back_to_whisper(monkeypatch):
    from dracones_mcp.core import http
    from dracones_mcp.tools import media

    async def no_captions(vid, languages=None):
        raise http.UpstreamError("No YouTube transcript")

    seen = []

    async def fake_whisper(url, model_size="base"):
        seen.append((url, model_size))
        return [{"start": 0.0, "duration": 4.0, "text": "hello there"},
                {"start": 75.0, "duration": 4.0, "text": "nobody elected the labs"}]

    monkeypatch.setattr(media, "youtube_segments", no_captions)
    monkeypatch.setattr(media, "whisper_segments", fake_whisper)
    monkeypatch.setattr(media, "whisper_available", lambda: True)
    async with Client(build_server()) as c:
        r = _payload(await c.call_tool("video_transcript", {"url": "https://youtu.be/abcdefghijk",
                                                            "query": "elected", "whisper_model": "tiny"}))
        assert r["matches"] >= 1 and "Whisper" in r["note"]
        assert any("nobody elected" in p["text"] for p in r["passages"])
        assert all(p["link"].startswith("https://www.youtube.com/watch?v=abcdefghijk&t=") for p in r["passages"])
        pod = _payload(await c.call_tool("video_transcript", {"url": "https://example.com/ep1.mp3"}))
        assert "nobody elected" in pod["transcript"] and "link" not in str(pod)
    assert seen == [("https://www.youtube.com/watch?v=abcdefghijk", "tiny"), ("https://example.com/ep1.mp3", "base")]
    monkeypatch.setattr(media, "whisper_available", lambda: False)
    async with Client(build_server()) as c:
        r = await c.call_tool("video_transcript", {"url": "https://example.com/ep1.mp3"}, raise_on_error=False)
        assert r.is_error and "--extra whisper" in r.content[0].text


# ---------------------------------------------------------------- human handoff
async def test_request_human_fallback_without_elicitation():
    async with Client(build_server()) as c:
        r = await c.call_tool("request_human", {"kind": "login_needed", "instructions": "Log into TikTok"})
        p = _payload(r)
        assert p["status"] == "HUMAN_ACTION_REQUIRED" and "how_to_resume" in p
        r2 = await c.call_tool("request_human", {"kind": "login_needed", "instructions": "Log into TikTok",
                                                 "human_response": "done"})
        assert _payload(r2) == {"status": "answered", "via": "chat", "response": "done"}


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_request_human_with_elicitation(mode):
    seen = []

    async def handler(message, response_type, params, context):
        seen.append(message)
        return {"response": "pasted content"}

    async with Client(build_server(), elicitation_handler=handler, mode=mode) as c:
        r = await c.call_tool("request_human", {"kind": "paywall", "instructions": "Get the PDF"})
    assert _payload(r)["response"] == "pasted content"
    assert seen and "Get the PDF" in seen[0]


# ---------------------------------------------------------------- spend guard
async def call(c, name, args=None):
    return await c.call_tool(name, args or {}, raise_on_error=False)

def _paid_server() -> FastMCP:
    mcp = FastMCP("t", middleware=[ProvenanceMiddleware(), CostGuardMiddleware()])
    core_tools.register(mcp)
    service_tools.register(mcp)

    @mcp.tool
    def pricey(x: int = 1) -> str:
        return f"ran https://example.com/{x}"

    @mcp.tool
    def cheap() -> str:
        return "ran"

    register_cost("pricey", 0.50)
    register_cost("cheap", 0.001)
    return mcp


async def test_spend_guard_fallback_then_approve():
    async with Client(_paid_server()) as c:
        assert _payload(await call(c, "cheap", {})) == "ran"  # below threshold: no prompt
        p = _payload(await call(c, "pricey", {}))
        assert p["status"] == "HUMAN_ACTION_REQUIRED"
        r = await call(c, "services", {"action": "approve", "tool": "pricey"})
        assert r.is_error  # user_confirmed missing
        await call(c, "services", {"action": "approve", "tool": "pricey", "user_confirmed": True})
        assert _payload(await call(c, "pricey", {})) == "ran https://example.com/1"
        assert _payload(await call(c, "pricey", {}))["status"] == "HUMAN_ACTION_REQUIRED"  # 'once' consumed
        status = _payload(await call(c, "services", {"action": "spend"}))
        assert status["spent_usd_est"] == pytest.approx(0.501)
        urls = _payload(await call(c, "sources_retrieved", {}))
        assert "https://example.com/1" in urls["by_tool"]["pricey"]
        assert "https://example.com/2" not in str(urls)  # the declined call retrieved nothing


async def test_sources_retrieved_ignores_links_inside_pages():
    mcp = FastMCP("t", middleware=[ProvenanceMiddleware()])
    core_tools.register(mcp)

    @mcp.tool
    def page(url: str) -> dict:
        return {"url": url, "content": "See [x](https://linked.example/a) and https://linked.example/b.",
                "pdf": "https://prov.example/doc.pdf"}

    @mcp.tool
    def blocked(url: str) -> dict:
        raise ValueError(f"Blocked by a bot wall at {url}")

    async with Client(mcp) as c:
        await call(c, "page", {"url": "https://prov.example/page"})
        await call(c, "page", {"url": "https://prov.example/page"})  # repeat: listed once
        assert (await call(c, "blocked", {"url": "https://prov.example/walled"})).is_error
        got = _payload(await call(c, "sources_retrieved", {}))
    assert [u for u in got["by_tool"]["page"] if "prov.example" in u] == [
        "https://prov.example/page", "https://prov.example/doc.pdf"]
    assert "linked.example" not in str(got) and "walled" not in str(got)
    assert "sources_retrieved" not in got["by_tool"]


async def test_parallel_paid_calls_cannot_pass_the_budget_together(monkeypatch):
    import asyncio

    monkeypatch.setenv("DRACONES_SESSION_BUDGET_USD", "1.0")
    monkeypatch.setenv("DRACONES_COST_CONFIRM_USD", "5")
    reset_settings()
    mcp = FastMCP("t", middleware=[CostGuardMiddleware()])
    service_tools.register(mcp)
    ran = []

    @mcp.tool
    async def paid(x: int) -> str:
        ran.append(x)
        await asyncio.sleep(0.05)
        if x == 99:
            raise ValueError("boom")
        return "ok"

    register_cost("paid", 0.4)
    async with Client(mcp) as c:
        out = await asyncio.gather(*[call(c, "paid", {"x": i}) for i in range(6)])
        assert len(ran) == 2 and sum(r.is_error for r in out) == 4  # 2 x $0.40 fit in $1
        # Two approvals allow two parallel calls, not one and not three.
        for _ in range(2):
            await call(c, "services", {"action": "approve", "tool": "paid", "user_confirmed": True})
        out = await asyncio.gather(*[call(c, "paid", {"x": i}) for i in range(3)])
        assert sum(not r.is_error for r in out) == 2
        # A call that fails gives its reservation back.
        await call(c, "services", {"action": "approve", "tool": "paid", "user_confirmed": True})
        assert (await call(c, "paid", {"x": 99})).is_error
        spend = _payload(await call(c, "services", {"action": "spend"}))
    assert spend["spent_usd_est"] == pytest.approx(1.6) and spend["running_usd_est"] == 0


async def test_one_session_approval_covers_the_calls_waiting_behind_it():
    import asyncio

    asked = []

    async def handler(message, response_type, params, context):
        asked.append(message)
        await asyncio.sleep(0.02)
        return {"decision": "approve_for_session"}

    async with Client(_paid_server(), elicitation_handler=handler, mode="legacy") as c:
        out = await asyncio.gather(*[call(c, "pricey", {"x": i}) for i in range(3)])
    assert not any(r.is_error for r in out) and len(asked) == 1


async def test_x_search_repeats_are_cached_and_free(monkeypatch):
    import httpx
    import respx

    monkeypatch.setenv("XAI_API_KEY", "k")
    reset_settings()
    with respx.mock() as m:
        route = m.post("https://api.x.ai/v1/responses").mock(return_value=httpx.Response(200, json={
            "output": [{"content": [{"type": "output_text", "text": "Findings"}]}], "citations": ["https://x.com/a/status/1"]}))
        async with Client(build_server()) as c:
            first = _payload(await call(c, "x_search", {"request": "Top posts about AI", "only_handles": ["@Sama", "b"]}))
            again = _payload(await call(c, "x_search", {"request": "top posts  about AI.", "only_handles": ["b", "sama"]}))
            spend = _payload(await call(c, "services"))
            await call(c, "x_search", {"request": "Top posts about AI", "only_handles": ["@Sama", "b"], "fresh": True})
    assert "cached" not in first and again["cited_posts"] == first["cited_posts"] and "min old" in again["cached"]
    assert spend["spent_usd_est"] == pytest.approx(0.08) and route.call_count == 2


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_spend_guard_with_elicitation(mode):
    answers = iter(["approve_for_session", "decline"])

    async def handler(message, response_type, params, context):
        return {"decision": next(answers)}

    async with Client(_paid_server(), elicitation_handler=handler, mode=mode) as c:
        assert _payload(await call(c, "pricey", {})) == "ran https://example.com/1"
        assert _payload(await call(c, "pricey", {"x": 2})) == "ran https://example.com/2"  # session approval


async def test_spend_guard_decline():
    async def handler(message, response_type, params, context):
        return {"decision": "decline"}

    async with Client(_paid_server(), elicitation_handler=handler, mode="legacy") as c:
        assert _payload(await call(c, "pricey", {}))["status"] == "DECLINED"


async def test_session_budget_triggers_prompt(monkeypatch):
    monkeypatch.setenv("DRACONES_SESSION_BUDGET_USD", "0.0025")
    reset_settings()
    assert get_settings().session_budget_usd == 0.0025
    async with Client(_paid_server()) as c:
        assert _payload(await call(c, "cheap", {})) == "ran"
        assert _payload(await call(c, "cheap", {})) == "ran"
        assert _payload(await call(c, "cheap", {}))["status"] == "HUMAN_ACTION_REQUIRED"


# ---------------------------------------------------------------- surveys (EDSL offline "test" model)
# A module-level importorskip here would skip every test in this file, so mark only these.
needs_edsl = pytest.mark.skipif(importlib.util.find_spec("edsl") is None, reason="needs `uv sync --extra edsl`")


@needs_edsl
async def test_survey_simulate_with_test_model():
    q = [{"name": "concern", "text": "After reading: {{ scenario.message }} How concerned are you?",
          "type": "multiple_choice", "options": ["Not at all", "Somewhat", "Very"]}]
    async with Client(build_server()) as c:
        r = await c.call_tool("survey_simulate", {
            "questions": q, "personas": [{"name": "teacher"}, {"name": "farmer"}],
            "variants": [{"label": "A", "message": "AI may slip out of control."},
                         {"label": "B", "message": "Nobody voted for this."}],
            "models": ["test"]}, raise_on_error=False)
    assert not r.is_error, r.content[0].text
    p = _payload(r)
    assert p["respondent_rows"] == 4 and "caveat" in p
    concern = p["questions"]["concern"]
    # The offline "test" model returns placeholder text, so answers may fail validation;
    # either way every respondent must be accounted for.
    assert sum(c["n"] for c in concern["cells"]) + concern["failed_answers"] == 4
    for c in concern["cells"]:
        assert c["variant"] in {"A", "B"} and c["persona"] in {"teacher", "farmer"}


@needs_edsl
async def test_survey_label_with_test_model():
    async with Client(build_server()) as c:
        r = await c.call_tool("survey_label", {"texts": ["love it", "this is fearmongering"],
                                               "instruction": "Stance", "labels": ["agrees", "disagrees"],
                                               "model": "test"}, raise_on_error=False)
    assert not r.is_error, r.content[0].text
    assert _payload(r)["n"] == 2


# ---------------------------------------------------------------- ScrapeCreators (mocked HTTP)
async def test_creator_snapshot_and_comments_mocked(monkeypatch):
    import httpx
    import respx

    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "k")
    monkeypatch.setenv("DRACONES_COST_CONFIRM_USD", "100")
    reset_settings()
    base = "https://api.scrapecreators.com"
    with respx.mock(assert_all_called=False) as m:
        m.get(f"{base}/v1/tiktok/profile").mock(return_value=httpx.Response(200, json={
            "success": True, "user": {"uniqueId": "teachme", "nickname": "Ms T", "signature": "bio"},
            "stats": {"followerCount": 50000, "heartCount": 1, "videoCount": 3}}))
        m.get(f"{base}/v3/tiktok/profile/videos").mock(return_value=httpx.Response(200, json={
            "success": True, "aweme_list": [
                {"aweme_id": "1", "desc": "a", "create_time": 1764000000,
                 "statistics": {"play_count": 1000, "digg_count": 100, "comment_count": 10}},
                {"aweme_id": "2", "desc": "b", "create_time": 1763000000,
                 "statistics": {"play_count": 3000, "digg_count": 300}}]}))
        page1 = {"success": True, "comments": [{"text": "great", "digg_count": 5, "user": {"unique_id": "u1"}}],
                 "cursor": 20, "has_more": True}
        page2 = {"success": True, "comments": [{"text": "scary", "digg_count": 50, "user": {"unique_id": "u2"}}],
                 "cursor": 40, "has_more": False}
        m.get(f"{base}/v1/tiktok/video/comments").mock(side_effect=[
            httpx.Response(200, json=page1), httpx.Response(200, json=page2)])
        async with Client(build_server()) as c:
            snap = _payload(await c.call_tool("creator_snapshot", {"platform": "tiktok", "handle": "@teachme"}))
            com = _payload(await c.call_tool("social_comments", {"url": "https://www.tiktok.com/@a/video/1"}))
    assert snap["profile"]["followers"] == 50000
    assert snap["metrics"]["median_views"] == 2000 and snap["metrics"]["recent_posts_analyzed"] == 2
    # engagement per post: 110 and 300 -> median 205 -> 0.41% of 50k
    assert snap["metrics"]["engagement_rate_by_followers_pct"] == 0.41
    assert com["count"] == 2 and com["pages_fetched"] == 2 and com["comments"][0]["text"] == "scary"


async def test_news_search_gdelt_429_cooldown_and_messages(monkeypatch):
    import httpx
    import respx

    from dracones_mcp.core import http

    gdelt = "https://api.gdeltproject.org/api/v2/doc/doc"
    rss = '<rss><channel><item><title>AI story - Outlet</title><source url="https://o.com">Outlet</source></item></channel></rss>'
    with respx.mock(assert_all_called=False) as m:
        g = m.get(gdelt).mock(return_value=httpx.Response(429, text="Please limit requests to one every 5 seconds"))
        m.get(url__startswith="https://news.google.com/rss/search").mock(return_value=httpx.Response(200, text=rss))
        async with Client(build_server()) as c:
            tl = await c.call_tool("news_search", {"query": "AI", "mode": "volume_timeline"}, raise_on_error=False)
            arts = await c.call_tool("news_search", {"query": "AI"}, raise_on_error=False)
    assert tl.is_error and "rate-limiting" in tl.content[0].text and "2 min" in tl.content[0].text
    assert g.call_count == 1  # no retries into the penalty, and the second call skipped GDELT
    out = _payload(arts)
    assert out["source"] == "googlenews" and "rate-limiting" in out["note"]

    async def down(*a, **kw):
        raise http.UnreachableError("GDELT unreachable after 2 attempts: ReadTimeout")

    monkeypatch.setattr(http, "get_text", down)
    async with Client(build_server()) as c:
        r = await c.call_tool("news_search", {"query": "AI", "mode": "tone_timeline"}, raise_on_error=False)
    assert r.is_error and "unreachable" in r.content[0].text and "not a rate limit" in r.content[0].text


# ---------------------------------------------------------------- what the first round of fixes missed
def test_instructions_fit_in_claude_code():
    from dracones_mcp.server import INSTRUCTIONS

    assert len(INSTRUCTIONS) < 3_800  # Claude Code cuts them at about 4,096 characters


async def test_approving_once_covers_one_call_only(monkeypatch):
    """Over the session budget, a single "once" used to add a whole new budget for the calls behind it."""
    import asyncio

    monkeypatch.setenv("DRACONES_SESSION_BUDGET_USD", "0.4")
    monkeypatch.setenv("DRACONES_COST_CONFIRM_USD", "5")
    reset_settings()
    asked = []

    async def handler(message, response_type, params, context):
        asked.append(message)
        await asyncio.sleep(0.02)
        return {"decision": "approve_once"}

    async with Client(_paid_server(), elicitation_handler=handler) as c:
        rs = await asyncio.gather(*[call(c, "pricey", {"x": i}) for i in range(3)])
    assert not any(r.is_error for r in rs)
    assert len(asked) == 3


def test_a_once_approval_is_kept_for_a_call_that_needs_it():
    from dracones_mcp.core.cost import SpendState

    st = SpendState()
    st.approved_once["t"] = 1
    assert st.try_reserve("t", 0.001) and st.approved_once["t"] == 1  # cheap: no approval used
    assert st.try_reserve("t", 0.5) and st.approved_once["t"] == 0
    assert not st.try_reserve("t", 0.5)


async def test_x_snapshot_says_its_posts_are_the_popular_ones(monkeypatch):
    import httpx
    import respx

    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "k")
    monkeypatch.setenv("DRACONES_COST_CONFIRM_USD", "100")
    reset_settings()
    base = "https://api.scrapecreators.com"
    old = [{"legacy": {"created_at": "Wed Oct 08 12:00:00 +0000 2025", "favorite_count": 0, "id_str": str(i)}} for i in range(25)]
    new = {"legacy": {"created_at": "Tue Dec 01 12:00:00 +0000 2026", "favorite_count": 5, "id_str": "99"}}
    with respx.mock as m:
        m.get(f"{base}/v1/twitter/profile").mock(return_value=httpx.Response(200, json={
            "success": True, "legacy": {"name": "A", "screen_name": "a", "followers_count": 10}}))
        m.get(f"{base}/v1/twitter/user-tweets").mock(return_value=httpx.Response(200, json={
            "success": True, "tweets": [*old, new]}))
        async with Client(build_server()) as c:
            snap = _payload(await c.call_tool("creator_snapshot", {"platform": "twitter", "handle": "a"}))
    assert snap["metrics"]["last_post_seen"].startswith("2026-12-01")  # it's the 26th in the list
    assert "last_post" not in snap["metrics"] and "most popular" in snap["note"]


async def test_forum_links_reach_the_right_forum(monkeypatch):
    from dracones_mcp.core import http
    from dracones_mcp.tools import forums

    assert forums.official_url("https://ea.greaterwrong.com/posts/x") == "https://forum.effectivealtruism.org/posts/x"
    assert forums.official_url("https://www.greaterwrong.com/posts/x") == "https://www.lesswrong.com/posts/x"

    async def read(site, ref, ttl=3600):
        if site != "eaforum":
            raise http.UpstreamError("no such post", 404)
        return f"# Post {ref}\nhttps://forum.effectivealtruism.org/posts/{ref}/s\nBy A · 2026-11-02"

    monkeypatch.setattr(forums, "read_post", read)
    site, _, _ = await forums.find_post("abcdefghijklmnopq", None)  # a bare id may be from either forum
    assert site == "eaforum"


async def test_ea_post_falls_back_on_the_archive_when_the_mirror_is_down(monkeypatch):
    import httpx
    import respx

    from dracones_mcp.core import http
    from dracones_mcp.tools import forums

    async def down(*a, **k):
        raise http.UnreachableError("EA Forum unreachable.")

    monkeypatch.setattr(forums, "_ea_post", down)
    ref = "abcdefghijklmnopq"
    with respx.mock as m:
        m.get(url__startswith="https://web.archive.org/web/").mock(return_value=httpx.Response(
            200, html=f"<html><title>Archived</title><body><article><p>{'Body text. ' * 60}</p></article></body></html>"))
        text = await forums.ea_post(ref)
    assert "Internet Archive" in text and "Body text." in text
    with pytest.raises(http.UnreachableError, match="site:forum.effectivealtruism.org"):
        await forums.ea_search("ai polls", "posts", 5, 0)


def test_dates_in_addresses():
    from dracones_mcp.tools.orgs import date_from_url

    assert date_from_url("https://x.example/blog/2023/5/10/a/") == "2023-05-10"
    assert date_from_url("https://x.example/economist-poll-december-4-7-2026") == "2026-12-07"
    assert date_from_url("https://x.example/toplines-nov-2026.pdf") == "2026-11"
    assert date_from_url("https://x.example/what-may-come") is None


async def test_a_pollster_without_a_match_still_shows_its_ai_polls(monkeypatch):
    from dracones_mcp.tools import orgs

    async def adapter(cfg, query, qtok, limit):
        items = [{"title": "The Age of AI: 73% Concerned", "url": "https://p.example/ai", "date": "2026-09-30"}]
        return orgs.rank(items, qtok, keep_unmatched=False, min_score=0.9)

    monkeypatch.setitem(orgs.ADAPTERS, "listing", adapter)
    entry = {"id": "p", "url": "https://p.example", "search": [{"method": "listing"}]}
    rows, status = await orgs._search_one(entry, "AI regulation", orgs.tokens("AI regulation"), 10, None)
    assert rows[0]["loose_match"] and status["related"] == 1
    rows, _ = await orgs._search_one(entry, "minimum wage", orgs.tokens("minimum wage"), 10, None)
    assert rows == []


async def test_gdelt_takes_one_request_at_a_time():
    import asyncio

    from dracones_mcp.core import http

    assert http._take_slot("svc", 60) == 0.0
    assert http._take_slot("svc", 60) > 50  # someone is on it
    with pytest.raises(http.BusyError):
        await http._wait_turn("svc", 60, max_wait=0)
    http._free_slot("svc", 0.0)
    await asyncio.sleep(0.01)
    assert http._take_slot("svc", 60) == 0.0
