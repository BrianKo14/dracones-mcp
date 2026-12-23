"""Real API calls. Run with: uv run pytest -m live
Paid tools are skipped unless their key is set in the environment."""

import json
import os

import pytest
from fastmcp import Client

from dracones_mcp.config import reset_settings
from dracones_mcp.server import build_server

pytestmark = pytest.mark.live


async def _call(name, args):
    async with Client(build_server()) as c:
        r = await c.call_tool(name, args, raise_on_error=False)
    text = r.content[0].text if r.content else json.dumps(r.structured_content)
    assert not r.is_error, text
    return text


async def test_forum_search_lesswrong():
    assert "lesswrong.com/posts/" in await _call("forum_search", {"query": "AI risk messaging", "limit": 3})


async def test_forum_search_both():
    out = await _call("forum_search", {"query": "AI polling", "site": "both", "limit": 2})
    assert "# EA Forum" in out and "lesswrong.com/posts/" in out
    assert "forum.effectivealtruism.org/posts/" in out and "search failed" not in out


async def test_eaforum_read_list_comments():
    url = "https://forum.effectivealtruism.org/posts/42reWndoTEhFqu6T8/ai-governance-opportunity-and-theory-of-impact"
    post = json.loads(await _call("forum_post", {"post": url, "include_comments": True}))
    assert "Dafoe" in post["content"] and "karma" in post["comments"]
    assert "Dafoe" in await _call("fetch_page", {"url": url})
    assert "forum.effectivealtruism.org/posts/" in await _call("forum_list", {"site": "eaforum", "view": "tag", "tag": "ai-governance"})
    assert "forum.effectivealtruism.org/posts/" in await _call("forum_list", {"site": "eaforum", "after": "2026-01-01", "limit": 3})


@pytest.mark.parametrize("source,query", [
    ("fli", "AI safety index"), ("rethink-priorities", "AI survey"), ("aipi", "poll"),
    ("controlai", "poll"), ("epoch-polling", "polling"), ("gallup-ai", "artificial intelligence"),
    ("govai", "survey"), ("pew-ai", "artificial intelligence"), ("yougov-ai", "artificial intelligence"),
    ("pauseai", "survey"), ("stanford-ai-index", "ai index report"), ("ap-norc", "AI"), ("ipsos-ai", "ai poll"),
    ("quinnipiac", "artificial intelligence"), ("marist", "artificial intelligence"), ("abc-post-ipsos", "poll"),
    ("morning-consult", "ai poll"), ("echelon", "american voter"), ("navigator", "AI"), ("data-for-progress", "ai"),
    ("searchlight", "ai"), ("harris-poll", "AI"), ("emerson", "national poll"), ("siena", "poll"),
    ("marquette", "poll"), ("kff", "AI"), ("ppc-umd", "artificial intelligence"),
    ("elon-itdf", "artificial intelligence"), ("ifs", "ai poll"),
    ("prri", "artificial intelligence"), ("cygnal", "AI"), ("public-first", "AI"), ("more-in-common", "AI"),
])
async def test_org_search_each_source(source, query):
    out = json.loads(await _call("org_search", {"query": query, "sources": [source], "limit": 3}))
    assert out["count"] >= 1, out


async def test_registry_addresses_still_exist():
    """A page that moved (like AIPI's /polls) sends agents to a 404. Refusals to scripts don't count."""
    import asyncio

    from dracones_mcp.core import http
    from dracones_mcp.tools.core_tools import load_sources

    gate = asyncio.Semaphore(12)

    async def check(s):
        async with gate:
            try:
                await http.fetch_raw(s["url"])
            except http.UpstreamError as e:
                return f"{s['id']}: {s['url']}" if e.status in (404, 410) else None
            except Exception:  # walls and outages say nothing about the address
                return None

    gone = [r for r in await asyncio.gather(*[check(s) for s in load_sources() if "api." not in s["url"]]) if r]
    assert not gone, gone


async def test_fetch_page_poll_tables():
    url = "https://poll.qu.edu/images/polling/us/us09302026_uruk99.pdf"
    out = json.loads(await _call("fetch_page", {"url": url, "tables": True, "pages": "4"}))
    rows = [r for t in out["tables"] for r in t["rows"]]
    assert ["Support", "21%", "26%", "15%", "14%", "21%", "23%", "27%"] in rows


async def test_fetch_page_charts_and_documents():
    out = json.loads(await _call("fetch_page", {"url": "https://www.searchlightinstitute.org/research/"
                                                "americans-arent-buying-what-the-ai-ceos-are-selling/"}))
    assert {"toplines", "crosstabs"} <= {d["what"] for d in out["primary_documents"]}
    chart = json.loads(await _call("fetch_page", {"url": out["charts_not_shown"][0]["url"]}))
    assert "Somewhat positive" in chart["content"]


async def test_fetch_page_find_pdf():
    url = "https://futureoflife.org/wp-content/uploads/2025/10/FLI-Advanced-AI-Survey-Analysis-BG25-140.pdf"
    out = json.loads(await _call("fetch_page", {"url": url, "find": "Expert-level"}))
    assert out["matches"] and out["matches"][0]["page"]


async def test_forum_list_dates():
    assert '"posts"' in await _call("forum_list", {"view": "top", "after": "2025-01-01", "before": "2025-02-01", "limit": 3})


async def test_papers_search():
    assert "openalex" in await _call("papers_search", {"query": "durability of persuasion effects", "limit": 3})


async def test_feeds_recent():
    await _call("feeds_recent", {"days": 30, "limit": 3})


async def test_youtube_transcript_and_verify():
    url = "https://www.youtube.com/watch?v=h0x7KpG4Lf0"
    out = await _call("verify_quote", {"quote": "for too long the industry lied", "url": url})
    assert '"exact"' in out


async def test_news_search():
    await _call("news_search", {"query": "artificial intelligence", "days": 3, "limit": 3})


@pytest.mark.skipif(not os.getenv("SCRAPECREATORS_API_KEY"), reason="no SCRAPECREATORS_API_KEY")
async def test_scrapecreators(monkeypatch):
    monkeypatch.setenv("DRACONES_COST_CONFIRM_USD", "10")
    reset_settings()
    await _call("social_fetch", {"endpoint": "/v1/tiktok/search/keyword", "params": {"query": "AI safety"}})


@pytest.mark.skipif(not os.getenv("XAI_API_KEY"), reason="no XAI_API_KEY")
async def test_x_search(monkeypatch):
    monkeypatch.setenv("DRACONES_COST_CONFIRM_USD", "10")
    reset_settings()
    assert "cited_posts" in await _call("x_search", {"request": "Top posts about AI safety legislation in the last week"})


async def test_verify_citation_doi_checks():
    numpy = "10.1038/s41586-020-2649-2"
    ok = json.loads(await _call("verify_citation", {"doi": numpy, "title": "Array programming with NumPy"}))
    assert ok["verdict"] == "verified" and "abstract" not in ok["work"]
    wrong = json.loads(await _call("verify_citation", {"doi": numpy, "title": "Deep Residual Learning for Image Recognition"}))
    assert wrong["verdict"] == "doi_title_mismatch" and "Residual" in wrong["title_matches"]["title"]
    fake = json.loads(await _call("verify_citation", {"doi": "10.1126/science.2023.998877"}))
    assert fake["verdict"] == "not_found_possibly_fabricated"
