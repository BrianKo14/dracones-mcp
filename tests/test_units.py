"""Pure-function tests (no network)."""

from dracones_mcp.config import get_settings
from dracones_mcp.core.output import clip, html_to_markdown, prune
from dracones_mcp.core.provenance import extract_urls, retrieved_urls
from dracones_mcp.tools.core_tools import (
    find_in_text,
    list_guides,
    read_guide,
    load_sources,
    match_quote,
    search_sources,
)
from dracones_mcp.tools.forums import _absolutize, _post_ref
from dracones_mcp.tools.media import (
    _search_windows,
    _strip_vtt,
    detect_platform,
    youtube_id,
)
from dracones_mcp.tools.papers import _abstract, _openalex_ref
from dracones_mcp.tools.social import endpoint_catalog, normalize_comment, slim
from dracones_mcp.tools.surveys import SurveyQuestion, _aggregate


def test_match_quote_exact_and_fuzzy():
    src = "He said: “For too long, the industry lied to people about the risks.” Then he left."
    assert match_quote("for too long the industry lied to people", src)["verdict"] == "exact"
    fuzzy = match_quote("for too long the industry lied to the people", src)
    assert fuzzy["verdict"] in ("near_verbatim", "exact")
    assert match_quote("we must stop all AI research immediately", src)["verdict"] in ("not_found", "paraphrase_or_partial")


def test_clip_and_prune():
    assert "truncated" in clip("x" * 100, 10)
    assert prune({"a": None, "b": [], "c": {"d": ""}, "e": 1}) == {"e": 1}


def test_html_to_markdown_strips_chrome():
    title, md = html_to_markdown("<html><head><title>T</title></head><body><nav>menu</nav>"
                                 "<article><h1>Hi</h1><p>Body text</p></article><script>x()</script></body></html>")
    assert title == "T" and "Body text" in md and "menu" not in md and "x()" not in md


def test_extract_urls_dedup():
    assert extract_urls("see https://a.com/x, and https://a.com/x. also (https://b.org/y)") == [
        "https://a.com/x", "https://b.org/y"]


def test_retrieved_urls_skips_links_in_text():
    class R:
        structured_content = {"url": "https://a.com/p", "content": "links: https://b.com/1 [c](https://c.com)",
                              "items": [{"oa_pdf": "https://d.org/x.pdf"}, {"title": "no url"}]}
        content = []

    assert retrieved_urls({"url": "https://a.com/p", "find": "x"}, R()) == ["https://a.com/p", "https://d.org/x.pdf"]

    class Text:  # plain-text result (e.g. a markdown hit list): every URL counts
        structured_content = {"result": "# Hits\n- https://e.com/1\n- https://e.com/2"}
        content = []

    assert retrieved_urls({}, Text()) == ["https://e.com/1", "https://e.com/2"]


def test_google_news_item_drops_redirect_link():
    import feedparser

    from dracones_mcp.tools.media import _google_news_item

    feed = feedparser.parse(
        '<rss><channel><item><title>Big AI bill advances - GeekWire</title>'
        '<link>https://news.google.com/rss/articles/CBMiwgFBVV95cUxN?oc=5</link>'
        '<pubDate>Tue, 08 Dec 2026 12:00:00 GMT</pubDate>'
        '<source url="https://www.geekwire.com">GeekWire</source></item></channel></rss>')
    assert _google_news_item(feed.entries[0]) == {
        "title": "Big AI bill advances", "outlet": "GeekWire", "site": "geekwire.com", "date": "2026-12-08 12:00",
        "web_search": '"Big AI bill advances" site:geekwire.com'}


def test_news_query_translation():
    from dracones_mcp.tools.media import to_gdelt, to_google

    assert to_google('"AI bill" domain:nytimes.com sourcecountry:US') == '"AI bill" site:nytimes.com'
    assert to_google("AI (domain:cnn.com OR domainis:foxnews.com) tone<-5") == "AI (site:cnn.com OR site:foxnews.com)"
    assert to_google("near the border") == "near the border"  # a word, not an operator
    assert to_gdelt("AI poll site:www.nytimes.com/politics") == "AI poll domain:nytimes.com"


def test_social_zeros_and_x_dates_survive():
    from dracones_mcp.tools.social import _iso, normalize_comment, slim

    assert slim({"likes": 0, "text": "", "seen": False, "tags": [], "n": 0.0}) == {"likes": 0, "n": 0.0}
    assert normalize_comment({"text": "a", "digg_count": 0})["likes"] == 0
    assert _iso("Wed Oct 10 20:19:24 +0000 2018") == "2018-10-10 20:19"
    assert _iso(1760000000) == _iso("1760000000") == _iso(1760000000000)


def test_paper_rows_are_short():
    from dracones_mcp.tools.papers import search_row

    w = {"id": "W1", "title": "T", "year": 2025, "authors": list("ABCDE"), "doi": "https://doi.org/10.1/x",
         "url": "https://doi.org/10.1/x", "abstract": "word " * 400, "topic": "t", "cited_by": 0, "type": "article"}
    row = search_row(w, "short")
    assert row["authors"] == "A, B, C et al." and len(row["abstract"]) <= 301 and row["cited_by"] == 0
    assert "url" not in row and "topic" not in row
    assert len(search_row(w, "full")["abstract"]) == 2000 and "abstract" not in search_row(w, "none")


def test_sources_registry_and_guides():
    srcs = load_sources()
    assert len(srcs) > 50 and len({s["id"] for s in srcs}) == len(srcs)
    assert all({"id", "name", "url", "kind", "topics", "access"} <= set(s) for s in srcs)
    hits = search_sources("public opinion polling")
    assert any(h["kind"] == "polling" for h in hits[:5])
    guides = list_guides()
    for g in ("overview", "finding-studies", "finding-quotes", "public-opinion", "media-coverage", "influencers",
              "ideation", "predicting-reactions", "sentiment", "survey-writing", "human-handoff"):
        assert g in guides
    for loose in ("finding studies", "Finding_Studies", " finding-studies.md "):
        assert read_guide(loose) == read_guide("finding-studies")


def test_forum_helpers():
    assert _post_ref("https://www.lesswrong.com/posts/5cWtwATHL6KyzChck/risks-from-ai-persuasion") == "5cWtwATHL6KyzChck"
    md = _absolutize("[x](/api/post/5cWtwATHL6KyzChck) [u](/users/bob)", "https://www.lesswrong.com")
    assert "https://www.lesswrong.com/posts/5cWtwATHL6KyzChck" in md and "https://www.lesswrong.com/users/bob" in md


def test_media_helpers():
    assert youtube_id("https://www.youtube.com/watch?v=h0x7KpG4Lf0&t=3") == "h0x7KpG4Lf0"
    assert youtube_id("https://youtu.be/h0x7KpG4Lf0") == "h0x7KpG4Lf0"
    assert youtube_id("https://www.youtube.com/shorts/h0x7KpG4Lf0") == "h0x7KpG4Lf0"
    assert detect_platform("https://www.tiktok.com/@a/video/1") == "tiktok"
    assert detect_platform("https://x.com/a/status/1") == "twitter"
    assert _strip_vtt("WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n\n00:01.000 --> 00:02.000\nworld") == "hello world"
    segs = [{"start": 0, "text": "nobody"}, {"start": 2, "text": "elected us to do this"}, {"start": 90, "text": "other"}]
    hits = _search_windows(segs, '"nobody elected"', "abcdefghijk", 20)
    assert len(hits) == 1 and hits[0]["link"].endswith("t=0s")


def test_papers_helpers():
    assert _abstract({"world": [1], "hello": [0]}) == "hello world"
    assert _openalex_ref("https://doi.org/10.1126/science.aad9713") == "doi:10.1126/science.aad9713"
    assert _openalex_ref("W123") == "W123"
    assert _openalex_ref("2401.01234") == "doi:10.48550/arXiv.2401.01234"


def test_social_helpers():
    cat = endpoint_catalog()
    assert any(e["path"] == "/v1/tiktok/search/keyword" for e in cat)
    assert not any("github" in e["path"] for e in cat)
    c = normalize_comment({"text": "hi", "user": {"unique_id": "bob"}, "digg_count": 5, "create_time": 1750216932})
    assert c["author"] == "bob" and c["likes"] == 5 and c["date"].startswith("2025-06-18")
    assert normalize_comment({"body": "x", "author": "a", "score": 3})["likes"] == 3
    s = slim({"text": "ok", "avatar_thumb": {"url_list": ["x"]}, "statistics": {"digg_count": 1}, "cursor": 20})
    assert s == {"text": "ok", "statistics": {"digg_count": 1}, "cursor": 20}


def test_toolset_parsing(monkeypatch):
    monkeypatch.setenv("DRACONES_TOOLSETS", "research,social")
    from dracones_mcp.config import reset_settings

    reset_settings()
    assert get_settings().enabled_toolsets == {"core", "research", "social"}


def test_survey_aggregate():
    qs = [SurveyQuestion(name="concern", text="?", type="multiple_choice", options=["low", "high"]),
          SurveyQuestion(name="share", text="?", type="linear_scale")]
    personas = [{"name": "teacher"}]
    variants = [{"label": "A", "message": "m1"}, {"label": "B", "message": "m2"}]
    rows = []
    for model in ("m1", "m2"):
        for v, share in (("A", 4), ("B", 2)):
            rows.append({"model": model, "name": "teacher", "label": v, "message": "x",
                         "concern": "high" if model == "m1" else "low", "share": share})
    out = _aggregate(rows, qs, personas, variants)
    assert out["share"]["variant_ranking"][0]["variant"] == "A"
    assert any(c["models_agree"] is False for c in out["concern"]["cross_model"])


async def test_http_keeps_url_query_string():
    import httpx
    import respx

    from dracones_mcp.core import http

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://example.org/rss", params={"q": "a b"}).mock(
            return_value=httpx.Response(200, text="ok"))
        assert await http.get_text("https://example.org/rss?q=a+b") == "ok"
        assert route.called


# ---------------------------------------------------------------- org_search helpers
def test_org_registry_search_blocks_are_valid():
    from dracones_mcp.tools.orgs import METHODS, search_specs, searchable_sources

    srcs = searchable_sources()
    ids = {s["id"] for s in srcs}
    for must in ("fli", "aipi", "pew-ai", "gallup-ai", "yougov-ai", "controlai", "pauseai", "cais",
                 "rethink-priorities", "ai-impacts", "govai", "epoch-polling", "stanford-ai-index", "ipsos-ai"):
        assert must in ids, must
    for s in srcs:
        for spec in search_specs(s):
            assert spec["method"] in METHODS, (s["id"], spec)
            if spec["method"] in ("wordpress", "substack"):
                assert spec["base"].startswith("https://"), s["id"]
            if spec["method"] in ("sitemap", "listing", "rss"):
                assert spec["url"].startswith("https://"), s["id"]


def test_tokens_and_slugs():
    from dracones_mcp.tools.orgs import date_from_url, slug_text, tokens

    assert tokens("Polls on Artificial Intelligence") == ["poll", "ai"]
    assert "superintelligence" in tokens("the White House Accord on Super Intelligence")
    assert slug_text("https://news.gallup.com/poll/648953/americans-express-real-concerns-artificial-intelligence.aspx") \
        == "americans express real concerns artificial intelligence"
    assert slug_text("https://yougov.com/en-us/articles/56084-folding-phones") == "folding phones"
    assert slug_text("https://epoch.ai/data/polling/2026-10") == "polling 2026 10"
    assert slug_text("https://hai.stanford.edu/ai-index/2026-ai-index-report/science").startswith("2026 ai index")
    assert date_from_url("https://www.pewresearch.org/short-reads/2026/10/16/the-gender-gap-in-ai/") == "2026-10-16"


def test_parse_sitemap_index_urlset_and_rewrite():
    from dracones_mcp.tools.orgs import parse_sitemap, rewrite_host

    index = ('<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
             "<sitemap><loc>https://news.gallup.com/sitemap-content.xml?space=POLL</loc></sitemap>"
             "<sitemap><loc>https://news.gallup.com/sitemap-content.xml?space=OTHER</loc></sitemap></sitemapindex>")
    pages, children = parse_sitemap(index)
    assert pages == [] and len(children) == 2
    urlset = ('<urlset xmlns="https://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://127.0.0.1/ai-index/x'
              "</loc><lastmod>2026-10-02T10:00:00Z</lastmod></url><url><loc><![CDATA[https://a.org/b?x=1&amp;y=2]]>"
              "</loc></url></urlset>")
    pages, children = parse_sitemap(urlset)
    assert children == [] and pages[0] == {"url": "https://127.0.0.1/ai-index/x", "lastmod": "2026-10-02"}
    assert pages[1]["url"] == "https://a.org/b?x=1&y=2"
    assert rewrite_host(pages[0]["url"], {"https://127.0.0.1": "https://hai.stanford.edu"}) == \
        "https://hai.stanford.edu/ai-index/x"


def test_rank_weights_rare_words():
    from dracones_mcp.tools.orgs import MIN_SCORE, rank, tokens

    items = [{"title": f"economist yougov poll week {i}", "url": f"https://y.com/articles/{i}-weekly-poll"}
             for i in range(40)]
    items.append({"title": "Americans fear superintelligence, poll finds", "url": "https://y.com/articles/9-super"})
    items.append({"title": "superintelligence explainer", "url": "https://y.com/articles/8-explainer"})
    out = rank(items, tokens("superintelligence poll"), keep_unmatched=False, min_score=MIN_SCORE)
    titles = [o["title"] for o in out]
    assert titles[0] == "Americans fear superintelligence, poll finds"
    assert "superintelligence explainer" in titles  # the rare word alone is a real hit
    assert not any(t.startswith("economist") for t in titles)  # the common word alone is not


def test_extract_links_drops_nav_and_names_generic_anchors():
    from dracones_mcp.tools.orgs import extract_links

    page = ('<html><body><nav><a href="/about">About us</a></nav><main>'
            '<a href="/research-paper/what-does-the-public-think"><span>Survey Research</span><span>What Does'
            ' the Public Think About AI?</span></a>'
            '<a href="https://x.org/reports/fli-ai-survey-2025.pdf">PDF</a><a href="#top">Back to top</a>'
            "</main></body></html>")
    links = extract_links(page, "https://www.governance.ai/research")
    assert [l["url"] for l in links] == ["https://www.governance.ai/research-paper/what-does-the-public-think",
                                         "https://x.org/reports/fli-ai-survey-2025.pdf"]
    assert links[0]["text"] == "Survey Research What Does the Public Think About AI?"
    assert links[1]["text"] == "fli ai survey 2025 (PDF)"


def test_find_in_text_pages_and_linebreaks():
    text = "[page 1]\nIntro text.\n\n[page 2]\nShould superhuman\nAI be built?\n\n[page 3]\nBenefits ..."
    hits = find_in_text(text, "superhuman AI|benefits")
    assert [h["page"] for h in hits] == [2, 3]
    assert hits[0]["match"] == "superhuman\nAI" and text[hits[0]["char_offset"]:].startswith("superhuman")
    assert find_in_text("plain html text without pages", "html")[0]["page"] is None


async def test_forum_falls_back_to_af_mirror_when_lesswrong_down(monkeypatch):
    from dracones_mcp.core import http
    from dracones_mcp.tools import core_tools, forums

    calls: list[str] = []

    async def fake_get_text(url, **kw):
        calls.append(url)
        if "lesswrong.com" in url:
            raise http.UnreachableError("lesswrong API unreachable after 2 attempts: ConnectTimeout")
        return "# A post\n\n[author](/users/zvi)"

    monkeypatch.setattr(http, "get_text", fake_get_text)
    monkeypatch.setattr(forums, "_down_until", {})

    title, text = await core_tools.fetch_readable(
        "https://www.lesswrong.com/posts/7Skw6caJxPrBDetCC/gpt-6-2-astra-and-sol-the-system-card")
    assert title == "A post"
    assert "https://www.lesswrong.com/users/zvi" in text  # links stay citable on LessWrong
    assert "alignmentforum.org" in calls[-1] and "shares LessWrong's database" in text
    assert "only includes Alignment Forum posts" not in text  # posts are complete on the mirror

    # Once marked down, the next call goes straight to the mirror.
    calls.clear()
    listing = await forums.forum_markdown("lesswrong", "/api/tag/ai-governance")
    assert calls == ["https://www.alignmentforum.org/api/tag/ai-governance"]
    assert "only includes Alignment Forum posts" in listing

    # Bad requests (4xx) are not outages: no fallback.
    async def rejecting(url, **kw):
        raise http.UpstreamError("lesswrong API returned HTTP 404")

    monkeypatch.setattr(http, "get_text", rejecting)
    monkeypatch.setattr(forums, "_down_until", {})
    import pytest

    with pytest.raises(http.UpstreamError, match="404"):
        await forums.forum_markdown("lesswrong", "/api/post/nope")


# ---------------------------------------------------------------- citation / claim checks
import pytest

from dracones_mcp.core import checker
from dracones_mcp.tools import core_tools as ct


def test_clean_doi_and_compare():
    assert ct._clean_doi("https://doi.org/10.1038/S41586-020-2649-2.") == "10.1038/s41586-020-2649-2"
    assert ct._clean_doi("not a doi") is None
    work = {"title": "Array programming with NumPy", "authors": ["Charles R. Harris", "K. Millman"], "year": 2020}
    assert ct._compare(work, "Array programming with NumPy", "Harris", 2020)["verdict"] == "verified"
    assert ct._compare(work, "Deep residual learning for image recognition", None, None)["verdict"] == "doi_title_mismatch"
    r = ct._compare(work, "Array programming with NumPy", "Smith", 2015)
    assert r["verdict"] == "likely_match_check_details" and "year" in r["reason"] and "author" in r["reason"]
    assert "abstract" not in ct._compact({**work, "abstract": "x" * 2000})


def test_checker_parse_and_backends(monkeypatch):
    assert checker.parse_reply('```json\n{"verdict":"Supports","evidence":"x","reason":"y"}\n```')["verdict"] == "supports"
    with pytest.raises(checker.CheckerError):
        checker.parse_reply('{"verdict":"maybe"}')
    from dracones_mcp import config
    monkeypatch.setattr(checker.shutil, "which", lambda _: "/usr/bin/claude")
    assert checker.backends() == []  # not under Claude Code, no key
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    config.reset_settings()
    assert checker.backends() == ["claude-cli", "api"]
    monkeypatch.setenv("DRACONES_CHECKER", "off")
    config.reset_settings()
    assert checker.backends() == []


def test_select_passages_picks_relevant_and_drops_references():
    filler = "\n\n".join(f"Unrelated paragraph {i} about weather and soil." for i in range(40))
    body = (filler + "\n\nExtinction warnings from AI researchers increased support for regulation by 6 points.\n\n"
            + filler + "\n\nReferences\n\nSmith (2020) extinction warnings regulation support AI researchers.")
    out = checker.select_passages(body, "AI extinction warnings increase support for regulation", k=1, window=300)
    assert "6 points" in out and "Smith (2020)" not in out and len(out) <= 300


async def test_check_claim_rejects_invented_evidence(monkeypatch):
    work = {"doi": "https://doi.org/10.1/x", "title": "T",
            "abstract": "Respondents shown expert warnings were 6 points more likely to support regulation."}
    monkeypatch.setattr(checker, "backends", lambda: ["api"])

    async def fake_judge(claim, text, source):
        return {"verdict": "supports", "evidence": "Warnings doubled support among Republicans.",
                "reason": "r", "checker": "api/m", "tokens": 900}
    monkeypatch.setattr(checker, "judge", fake_judge)
    r = await ct._check_claim(work, "Expert warnings raise support for regulation", False)
    assert r["verdict"] == "uncertain"

    async def honest_judge(claim, text, source):
        return {"verdict": "supports", "evidence": "Respondents shown expert warnings were 6 points more likely "
                "to support regulation.", "reason": "r", "checker": "api/m", "tokens": 900}
    monkeypatch.setattr(checker, "judge", honest_judge)
    r = await ct._check_claim(work, "Expert warnings boost support for regulation", False)
    assert r["verdict"] == "supports" and r["read"] == "abstract"
    r2 = await ct._check_claim(work, "Expert warnings boost support for regulation", False)
    assert r2.get("cached") is True


async def test_check_claim_without_backend(monkeypatch):
    monkeypatch.setattr(checker, "backends", lambda: [])
    r = await ct._check_claim({"abstract": "x"}, "claim", False)
    assert r["verdict"] == "skipped"


# ---------------------------------------------------------------- shared throttle / 429 cooldown
def test_throttle_slots_are_shared_through_the_db():
    from dracones_mcp.core import http

    # Each call opens its own connection, as a separate server process would.
    assert http._reserve_slot("Svc", 6.0) == 0
    assert 5.9 < http._reserve_slot("Svc", 6.0) <= 6.0
    assert 11.9 < http._reserve_slot("Svc", 6.0) <= 12.0
    assert http._reserve_slot("Other", 6.0) == 0


async def test_429_with_cooldown_fails_fast_without_retrying():
    import httpx
    import pytest
    import respx

    from dracones_mcp.core import http

    with respx.mock() as mock:
        route = mock.get("https://api.example.org/x").mock(return_value=httpx.Response(429, text="slow down"))
        with pytest.raises(http.RateLimitedError) as e:
            await http.get_text("https://api.example.org/x", service="Svc", retries=2, cooldown=60)
        assert route.call_count == 1 and e.value.retry_in == 60
        with pytest.raises(http.RateLimitedError):  # in cooldown: no request at all
            await http.get_text("https://api.example.org/x", service="Svc", retries=2, cooldown=60)
        assert route.call_count == 1
    assert 55 < http.cooldown_left("Svc") <= 60
    assert isinstance(e.value, http.UnreachableError)  # mirrors' fallbacks still catch it


async def test_limited_marker_on_200_is_a_rate_limit_and_not_cached():
    import httpx
    import pytest
    import respx

    from dracones_mcp.core import http

    kw = {"service": "Svc", "cache_ttl": 900, "cooldown": 60, "limited_marker": "Please limit requests"}
    with respx.mock() as mock:
        mock.get("https://api.example.org/y").mock(side_effect=[
            httpx.Response(200, text="Please limit requests to one every 5 seconds"),
            httpx.Response(200, text="real data")])
        with pytest.raises(http.RateLimitedError):
            await http.get_text("https://api.example.org/y", **kw)
        http.start_cooldown("Svc", 0)  # cooldown over
        assert await http.get_text("https://api.example.org/y", **kw) == "real data"
