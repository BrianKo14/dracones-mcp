"""Reading pages and PDFs, checking quotes and claims, and the coverage checklist. No network."""

import asyncio
import sqlite3

import httpx
import pytest
import respx
from fastmcp import Client
from pdf_maker import crosstab_page, make_pdf

from dracones_mcp.config import get_settings
from dracones_mcp.core import coverage, http, page_parts, pdf, quotes, recency
from dracones_mcp.core.documents import read_document
from dracones_mcp.core.output import read_html
from dracones_mcp.server import build_server


async def call(c, name, **args):
    r = await c.call_tool(name, args, raise_on_error=False)
    assert not r.is_error, r.content[0].text
    sc = r.structured_content
    return sc.get("result", sc) if set(sc) == {"result"} else sc


# ---------------------------------------------------------------- PDF tables
def test_blank_cells_stay_in_their_column():
    (t,) = pdf.extract_tables(make_pdf([crosstab_page()]), [1])
    assert t["columns"] == ["", "All", "Dem", "Ind", "Rep"]
    assert ["Oppose", "22", "15", "", "33"] in t["rows"]  # 33 is Rep's, not Ind's
    assert ["Support", "61%", "70%", "58%", "49%"] in t["rows"]
    assert "safety testing" in t["title"]


def test_group_headers_spread_and_wrapped_names_do_not():
    x = [250, 320, 390, 460]
    grouped = [(50, 80, "Q2. How often do you use AI?"), (388, 100, "Party"),  # centred over Dem, Ind, Rep
               *[(a, 112, t) for a, t in zip(x, ("All", "Dem", "Ind", "Rep"))],
               (50, 128, "Often"), *[(a, 128, t) for a, t in zip(x, ("40%", "45%", "41%", "33%"))],
               (50, 144, "Never"), *[(a, 144, t) for a, t in zip(x, ("60", "55", "59", "67"))]]
    (t,) = pdf.extract_tables(make_pdf([grouped]), [1])
    assert t["columns"][1:] == ["All", "Party Dem", "Party Ind", "Party Rep"]
    wrapped = [(50, 80, "Q3. How often do you use AI?"), (250, 100, "Several"), (390, 100, "Several"),
               (244, 112, "times a day"), (320, 112, "Once a day"), (384, 112, "times a week"), (460, 112, "Never"),
               *[(50, 128 + 16 * i, lab) for i, lab in enumerate(("Feb 2026", "Jun 2025"))],
               *[(a + 8, 128 + 16 * i, v) for i, vals in enumerate((("29", "15", "16", "40"), ("26", "15", "17", "42")))
                 for a, v in zip(x, vals)]]
    (t,) = pdf.extract_tables(make_pdf([wrapped]), [1])
    assert t["columns"][1:] == ["Several times a day", "Once a day", "Several times a week", "Never"]


def test_parse_pages():
    assert pdf.parse_pages("3-5,8", 10) == [3, 4, 5, 8]
    assert pdf.parse_pages("9-20", 10) == [9, 10]
    with pytest.raises(ValueError):
        pdf.parse_pages("abc", 10)


async def test_pdf_is_downloaded_once_and_never_put_in_the_database():
    data = make_pdf([crosstab_page(), [(50, 80, "Methodology: online panel")]])
    with respx.mock() as m:
        route = m.get("https://poll.example/top.pdf").mock(
            return_value=httpx.Response(200, content=data, headers={"content-type": "application/pdf"}))
        async with Client(build_server()) as c:
            url = "https://poll.example/top.pdf"
            page, *_ = await asyncio.gather(*[call(c, "fetch_page", url=url) for _ in range(3)])
            rows = await call(c, "fetch_page", url=url, tables=True, pages="1")
            one = await call(c, "fetch_page", url=url, pages="2")
            bad = await c.call_tool("fetch_page", {"url": url, "pages": "7"}, raise_on_error=False)
            http.cache.reset()  # even without the database, the file is still there
            await call(c, "fetch_page", url=url)
        assert route.call_count == 1
    assert page["pages"] == 2 and "tables=true" in page["tables_tip"]
    assert ["Oppose", "22", "15", "", "33"] in rows["tables"][0]["rows"]
    assert "Methodology" in one["content"] and "Q1" not in one["content"]
    assert bad.is_error and "2" in bad.content[0].text
    with sqlite3.connect(get_settings().cache_path) as db:
        assert not [v for (v,) in db.execute("SELECT v FROM cache") if b"%PDF" in (v if isinstance(v, bytes) else v.encode())]


def test_pdf_files_are_pruned(monkeypatch):
    for i in range(3):
        pdf.store(f"https://x.example/{i}.pdf", b"%PDF" + bytes(1000))
    pdf.prune_files(max_total=2100)
    assert sum(pdf.load(f"https://x.example/{i}.pdf") is not None for i in range(3)) == 2


# ---------------------------------------------------------------- cache
def test_cache_compresses_and_purges_expired_rows():
    http.cache.set("long", "word " * 5000, 60)
    http.cache.set("old", "x", -1)
    assert http.cache.get("long") == "word " * 5000
    path = get_settings().cache_path
    http.purge_expired(str(path))
    with sqlite3.connect(path) as db:
        rows = dict(db.execute("SELECT k, length(v) FROM cache"))
    assert "z1:old" not in rows and rows["z1:long"] < 1000


def test_a_locked_cache_never_fails_a_call():
    http.cache.set("a", 1, 60)
    http.cache._db().execute("PRAGMA busy_timeout = 50")
    other = sqlite3.connect(get_settings().cache_path, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        assert http.cache.get("a") is None  # a miss, not an exception
        http.cache.set("b", 2, 60)
    finally:
        other.execute("COMMIT")
        other.close()
    assert http.cache.get("a") == 1


# ---------------------------------------------------------------- page parts
PAGE = """<html><head><title>Most adults
 worry</title><meta property="article:published_time" content="2026-10-08T10:00:00Z"></head><body>
<nav><a href="/sitewide.pdf">Full report</a></nav>
<article><h1>Most adults worry</h1><p>61% agree (see chart 3).</p>
<iframe src="https://datawrapper.dwcdn.net/AbC12/2/" title="Worry by party"></iframe>
<figure><img src="/img/plain.png"><figcaption>Share of adults who worry</figcaption></figure>
<img src="/logo.svg" alt="logo"><iframe src="https://www.googletagmanager.com/ns.html"></iframe>
<svg><path d="M0 0"/></svg>
<p><a href="/files/topline-oct.pdf">Topline</a> and <a href="/files/xt.pdf">crosstabs</a>.
<a href="/other-story">Poll results show voters want more regulation of very powerful AI systems now</a></p>
</article></body></html>"""


def test_page_reports_charts_and_primary_documents():
    d = read_html(PAGE, "https://poll.example/story")
    assert d["title"] == "Most adults worry" and d["published"] == "2026-10-08"
    charts = [v for v in d["visuals"] if v["kind"] == "chart"]
    assert [v["url"] for v in charts] == ["https://datawrapper.dwcdn.net/AbC12/2/", "https://poll.example/img/plain.png"]
    assert "[CHART 1 not shown: Worry by party]" in d["text"].replace("\\", "")
    assert {(x["what"], x["url"]) for x in d["leads"]} == {
        ("toplines", "https://poll.example/files/topline-oct.pdf"), ("crosstabs", "https://poll.example/files/xt.pdf")}


def test_charts_that_only_exist_in_page_data():
    raw = r'<script>{"url":"https://datawrapper.dwcdn.net/wstHC/1/","snippet":"\u003Ciframe title=\"AI use is up\" x"}</script>'
    assert page_parts.scripted_charts(raw, []) == [
        {"kind": "chart", "label": "AI use is up", "url": "https://datawrapper.dwcdn.net/wstHC/1/"}]


async def test_fetch_page_insists_on_the_primary_document_until_opened():
    data = make_pdf([crosstab_page()])
    with respx.mock() as m:
        m.get("https://poll.example/story").mock(return_value=httpx.Response(200, html=PAGE))
        m.get(url__regex=r"https://poll\.example/files/.*").mock(return_value=httpx.Response(200, content=data))
        async with Client(build_server()) as c:
            first = await call(c, "fetch_page", url="https://poll.example/story")
            unread = (await call(c, "research_coverage"))["unread_primary_documents"]
            for f in ("topline-oct", "xt"):
                await call(c, "fetch_page", url=f"https://poll.example/files/{f}.pdf")
            again = await call(c, "fetch_page", url="https://poll.example/story")
            after = await call(c, "research_coverage")
            got = await call(c, "sources_retrieved")
    assert "topline-oct.pdf" in first["next_step"] and "see chart 3" in first["visuals_note"]
    assert len(unread) == 2 and not after["unread_primary_documents"]
    assert "next_step" not in again
    assert "datawrapper" not in str(got)  # listed, never opened


async def test_datawrapper_link_returns_the_data():
    with respx.mock() as m:
        m.get("https://datawrapper.dwcdn.net/AbC12/2/").mock(return_value=httpx.Response(200, html="<html><title>Worry</title></html>"))
        m.get("https://datawrapper.dwcdn.net/AbC12/2/dataset.csv").mock(return_value=httpx.Response(200, text="Party,Worry\nDem,61\n"))
        d = await read_document("https://datawrapper.dwcdn.net/AbC12/2/")
    assert d["title"] == "Worry" and "Dem,61" in d["text"]


async def test_spreadsheets_keep_blank_cells():
    import io

    import openpyxl

    book = openpyxl.Workbook()
    book.active.append(["Q1", "All", "Dem", "Rep"])
    book.active.append(["Support", 61, None, 49])
    buf = io.BytesIO()
    book.save(buf)
    with respx.mock() as m:
        m.get("https://poll.example/xt.xlsx").mock(return_value=httpx.Response(200, content=buf.getvalue()))
        d = await read_document("https://poll.example/xt.xlsx")
    assert "Support\t61\t\t49" in d["text"]


# ---------------------------------------------------------------- errors
async def test_page_errors_say_what_to_do(monkeypatch):
    async def no_sleep(_):
        pass

    monkeypatch.setattr(http.asyncio, "sleep", no_sleep)
    with respx.mock() as m:
        refused = m.get("https://a.example/x").mock(return_value=httpx.Response(403, html="<title>Forbidden</title>"))
        m.get("https://a.example/gone").mock(return_value=httpx.Response(404, html="<title>Oops</title>" + "x" * 5000))
        wall = m.get("https://a.example/wall").mock(return_value=httpx.Response(429, html="Vercel Security Checkpoint"))
        dead = m.get("https://dead.example/").mock(side_effect=httpx.ConnectTimeout("t"))
        m.get("https://api.example/v1").mock(return_value=httpx.Response(403, json={"error": "bad key"}))
        m.get("https://ok.example/").mock(return_value=httpx.Response(200, html="<p>Hi</p><script src='/cdn-cgi/challenge-platform/x.js'>"))
        with pytest.raises(http.RefusedError) as e:
            await http.fetch_raw("https://a.example/x")
        assert "API key/plan" not in str(e.value) and "web search" in str(e.value) and refused.call_count == 1
        with pytest.raises(http.UpstreamError) as e:
            await http.fetch_raw("https://a.example/gone")
        assert "web.archive.org" in str(e.value) and len(str(e.value)) < 500
        with pytest.raises(http.BlockedError):
            await http.fetch_raw("https://a.example/wall")
        assert wall.call_count == 1  # a wall doesn't fall on retry
        with pytest.raises(http.UnreachableError):
            await http.fetch_raw("https://dead.example/")
        assert dead.call_count == 2
        with pytest.raises(http.UpstreamError, match="API key/plan"):
            await http.get_json("https://api.example/v1", headers={"x-api-key": "k"})
        assert "Hi" in (await http.fetch_raw("https://ok.example/")).text  # that script alone isn't a wall
        with pytest.raises(http.UpstreamError, match="local files"):
            await http.fetch_raw("/Users/me/file.pdf")


# ---------------------------------------------------------------- quotes
SRC = ("In the survey, 61% of voters said they do not believe AI companies can be trusted. "
       "“We must slow down,” said Jane Doe, the group's director, on October 8, 2026. Support fell to 1,008 people.")


@pytest.mark.parametrize("quote,verdict", [
    ("they do not believe AI companies can be trusted", "exact"),
    ("they do believe AI companies can be trusted", "altered"),
    ("61 percent of voters said they do not believe", "exact"),
    ("sixty-one percent of voters said", "exact"),
    ("16% of voters said they do not believe AI companies", "altered"),
    ("Support rose to 1008 people", "altered"),
    ("voters said that they do not believe AI companies can be trusted", "near_verbatim"),
    ("61% of voters … can be trusted", "exact"),
    ("can be trusted … 61% of voters", "altered"),
    ("robots will take every job by Christmas", "not_found"),
])
def test_quote_verdicts(quote, verdict):
    assert quotes.match_quote(quote, SRC)["verdict"] == verdict


def test_quote_returns_the_real_wording_and_the_difference():
    r = quotes.match_quote("they do believe ai companies can be trusted", SRC)
    assert r["matched_text"] == "they do not believe AI companies can be trusted."
    assert r["differences"] == [{"quote": "", "source": "not"}] and "negation" in r["problems"][0]
    cut = quotes.match_quote("believe AI companies can be trusted", SRC)
    assert cut["verdict"] == "exact" and "not" in cut["warning"]


def test_who_and_when():
    at = quotes.match_quote("We must slow down", SRC)["char_offset"]
    assert quotes.check_speaker("Jane Doe", SRC, at)["verdict"] == "named_near_quote"
    assert quotes.check_speaker("Sam Altman", SRC, at)["verdict"] == "not_named_in_source"
    for d in ("2026-10-08", "Oct. 8, 2026", "8 October 2026", "October 2026", "2026"):
        assert quotes.check_date(d, SRC, None)["verdict"] == "date_in_source", d
    assert quotes.check_date("2026-10-09", SRC, None)["verdict"] == "date_not_in_source"
    assert quotes.check_date("2026-10", "no date here", "2026-10-08")["verdict"] == "matches_published_date"
    assert quotes.check_date("October 9, 2026", "fielded October 5-9, 2026", None)["verdict"] == "date_in_source"


async def test_verify_quote_checks_claims():
    async with Client(build_server()) as c:  # no checker model in offline tests
        wrong = await call(c, "verify_quote", text=SRC, claim="64% of voters don't trust AI companies")
        right = await call(c, "verify_quote", text=SRC, claim="61% of voters don't trust AI companies", date="2026-10-08",
                           speaker="Jane Doe")
        nothing = await c.call_tool("verify_quote", {"text": SRC}, raise_on_error=False)
    assert wrong["claim_check"]["verdict"] == "number_not_in_source"
    assert wrong["claim_check"]["numbers_not_in_source"] == ["64%"]
    assert right["claim_check"]["verdict"] == "read_the_passages" and "61%" in right["claim_check"]["passages"][0]["text"]
    assert right["date_check"]["verdict"] == "date_in_source" and right["attribution"]["verdict"] == "named_in_source"
    assert nothing.is_error


# ---------------------------------------------------------------- coverage
def test_topics_stay_empty_until_something_relevant_happens():
    coverage.set_topics("s", ["trust in AI companies", "support for AI regulation"])
    coverage.record("s", "news_search", {"query": "AI poll"}, {"articles": []}, False)
    assert {r["status"] for r in coverage.topic_status("s")} == {"empty"}  # "AI" alone matches nothing
    coverage.record("s", "org_search", {"query": "trust AI companies"}, {"count": 3, "results": []}, False)
    assert [r["status"] for r in coverage.topic_status("s")] == ["searched", "empty"]
    coverage.record("s", "fetch_page", {"url": "https://x.example/a"}, {"title": "Voters support regulation of AI"}, False)
    assert [r["status"] for r in coverage.topic_status("s")] == ["searched", "read"]
    assert coverage.reminder("s") == {}


async def test_coverage_tool_reports_untried_routes():
    async with Client(build_server()) as c:
        r = await call(c, "research_coverage", topics=["jobs", "children"])
        assert r["topics_still_empty"] == ["jobs", "children"]
        assert any("your own web search" in x for x in r["never_tried"])
        r = await call(c, "research_coverage", web_searches=["AI jobs poll 2026"], answered={"children": "https://x.example"})
        assert r["topics_still_empty"] == [] and not any("your own web search" in x for x in r["never_tried"])


# ---------------------------------------------------------------- age
def test_recency():
    today = recency.today()
    assert recency.weight(today.isoformat()) == 1.0
    assert recency.weight("2019") == pytest.approx(0.55)
    assert recency.weight_modified(today.isoformat()) == recency.weight(None) < 1.0
    assert "years old" in recency.age_note("2023-05-01") and recency.age_note(today.isoformat()) is None


# ---------------------------------------------------------------- what the first round of checks missed
SOURCE = ("Net favorability was -12 points in the poll of 1.2 million adults. Two-thirds of Republicans agree, and 6 in 10 "
          "women are worried. Support rose from 38% to 52%. The margin of error is 3.1 points. Only 5% strongly oppose it. "
          "They do not believe the hype. Jane Doe, the center's director, said so on October 8, 2025.")


@pytest.mark.parametrize("quote,verdict", [
    ("Net favorability was 12 points", "altered"),  # the sign
    ("Net favorability was -12 points", "exact"),
    ("They don't believe the hype", "near_verbatim"),  # a contraction isn't a changed negation
    ("They do believe the hype", "altered"),
    ("Two-thirds of Democrats agree", "altered"),  # another group
    ("Only 5% somewhat oppose it", "altered"),  # another degree
])
def test_quotes_with_a_swapped_sign_group_or_degree(quote, verdict):
    assert quotes.match_quote(quote, SOURCE)["verdict"] == verdict


def test_numbers_are_compared_with_their_unit_and_scale():
    def check(claim):
        return {k: v for k, v in quotes.check_numbers(claim, SOURCE).items() if v}

    assert check("1,200,000 adults") == {"found": ["1,200,000"]}
    assert check("$5 billion") == {"missing": ["5 billion"]}  # "5%" is another number
    assert check("a margin of 3 points") == {"rounded": {"3": "3.1"}}
    assert "66%" in check("66% of Republicans")["restated"] and "60%" in check("60% of women")["restated"]
    assert check("up 14 points, from 38% to 52%")["calculated"] == {"14": "52% - 38%"}
    assert check("57% agree") == {"missing": ["57%"]}
    assert check("favorability of 12")["check_sign"] == {"12": "-12"}


def test_names_and_dates_must_really_match():
    assert quotes.check_speaker("Dr. Jane Doe", SOURCE, None)["verdict"] == "named_in_source"
    assert quotes.check_speaker("John Doe", SOURCE, None)["verdict"] == "different_person_in_source"
    assert quotes.check_speaker("Pew Research Center", SOURCE, None)["verdict"] == "not_named_in_source"
    assert quotes.check_date("October 8, 2025", SOURCE, None)["verdict"] == "date_in_source"
    assert quotes.check_date("October 8, 2026", SOURCE, None)["verdict"] == "different_year_in_source"
    assert quotes.check_date("December 8", "Support declined 8 points.", None)["verdict"] == "date_not_in_source"


def test_a_question_beside_its_answers_keeps_the_first_answer():
    page = [(40, 100, "PTYIMPORT. How important is politics to"), (370, 100, "Very important"), (560, 100, "34%"),
            (40, 112, "your personal identity?"), (370, 112, "Somewhat important"), (560, 112, "31"),
            (370, 124, "Not important"), (560, 124, "35"),
            (40, 160, "SEEKNEWS. Which one describes how you get"), (370, 160, "I seek out news"), (560, 160, "59%"),
            (40, 172, "your news?"), (370, 172, "News comes to me"), (560, 172, "41")]
    a, b = pdf.extract_tables(make_pdf([page]), [1])
    assert a["rows"] == [["Very important", "34%"], ["Somewhat important", "31"], ["Not important", "35"]]
    assert a["title"].endswith("your personal identity?")
    assert b["rows"] == [["I seek out news", "59%"], ["News comes to me", "41"]]


POLL_PAGE = """<html><head><title>Most oppose the plan | Site</title></head><body><main><p>In all 61% oppose, 20% support
and 19% aren't sure. <a href="/method">Method</a></p><img src="/img/1-overall.png" width="640" height="400">
<a href="/charts/age-chart_1/"><img src="/img/age-chart_1.png" alt="By age" width="640" height="400"></a>
<img src="/img/gettyimages-1.jpg" alt="Most oppose the plan" width="900" height="500">
<div class="list-item"><div><img src="/img/other.png" alt="Latest poll of voters" width="400" height="200"></div>
<a href="/other-story">Latest poll</a></div></main></body></html>"""


def test_undescribed_charts_are_flagged_and_teasers_are_not():
    doc = read_html(POLL_PAGE, "https://p.example/a")
    charts = [v["url"] for v in doc["visuals"] if v["kind"] == "chart"]
    assert charts == ["https://p.example/img/1-overall.png", "https://p.example/img/age-chart_1.png"]
    assert "(https://p.example/method)" in doc["text"]  # relative links are useless out of the page


def _png() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (2400, 1200), (0, 0, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


async def test_chart_images_and_pdf_pages_come_back_as_pictures():
    data = make_pdf([crosstab_page(), [(50, 80, "Figure 1")]])
    with respx.mock(assert_all_called=False) as m:
        m.get("https://p.example/c.png").mock(return_value=httpx.Response(
            200, content=_png(), headers={"content-type": "image/png"}))
        m.get("https://p.example/t.pdf").mock(return_value=httpx.Response(
            200, content=data, headers={"content-type": "application/pdf"}))
        async with Client(build_server()) as c:
            img = await c.call_tool("fetch_page", {"url": "https://p.example/c.png"})
            page = await c.call_tool("fetch_page", {"url": "https://p.example/t.pdf", "look": True, "pages": "2"})
            quote = await c.call_tool("verify_quote", {"url": "https://p.example/c.png", "quote": "x y z"}, raise_on_error=False)
    assert [b.type for b in img.content] == ["text", "image"] and [b.type for b in page.content] == ["text", "image"]
    assert page.structured_content["showing_pages"] == "2"
    assert quote.is_error and "image" in quote.content[0].text


async def test_silent_walls_and_empty_pages_are_errors():
    with respx.mock() as m:
        m.get("https://waf.example/p").mock(return_value=httpx.Response(202, headers={"x-amzn-waf-action": "challenge"}))
        m.get("https://empty.example/p").mock(return_value=httpx.Response(200, content=b""))
        with pytest.raises(http.BlockedError):
            await read_document("https://waf.example/p")
        with pytest.raises(http.UpstreamError, match="empty page"):
            await read_document("https://empty.example/p")


def test_refused_documents_are_reported_as_tried_and_searches_get_a_nudge():
    page = {"primary_documents": [{"url": "https://x.example/t.pdf", "what": "topline", "weight": 5}]}
    coverage.record("s", "fetch_page", {"url": "https://x.example/a"}, page, False)
    assert coverage.reminder("s")["unread_primary_documents"]
    coverage.record("s", "fetch_page", {"url": "https://x.example/t.pdf"}, None, True)
    assert "unread_primary_documents" not in coverage.reminder("s")  # no point in repeating it
    assert "couldn't be opened" in coverage.unread_documents("s")[0]["tried"]
    for q in ("AI poll", "voters AI survey"):
        coverage.record("s", "org_search", {"query": q}, {"count": 1}, False)
    assert "party and ideology" in coverage.reminder("s")["coverage_tip"]
    coverage.set_topics("s", ["party differences"])
    assert "coverage_tip" not in coverage.reminder("s")
