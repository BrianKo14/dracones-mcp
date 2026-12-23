"""`core` toolset: knowledge map, guides, page fetching, verification, human
handoff, spend control. Always enabled."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from functools import lru_cache
from importlib import resources
from typing import Annotated, Any, Literal

import yaml
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.base import ToolResult
from fastmcp.utilities.types import Image
from mcp_types import TextContent
from pydantic import BaseModel, BeforeValidator, Field
from rapidfuzz import fuzz

from dracones_mcp.config import get_settings
from dracones_mcp.core import coverage, http, page_parts, pdf, pictures, quotes, recency
from dracones_mcp.core.cost import register_cost
from dracones_mcp.core.documents import pdf_bytes, read_document
from dracones_mcp.core.human import Pending, ask_human
from dracones_mcp.core.output import clip
from dracones_mcp.core.provenance import recent_urls, session_key
from dracones_mcp.core.quotes import match_quote
from dracones_mcp.core.quotes import norm as _norm

TAGS = {"core"}
RO = {"readOnlyHint": True, "openWorldHint": True}


# ---------------------------------------------------------------- data loading
@lru_cache(maxsize=1)
def load_sources() -> list[dict[str, Any]]:
    text = (resources.files("dracones_mcp") / "data" / "sources.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text) or []


def list_guides() -> dict[str, str]:
    """name -> first heading line."""
    out: dict[str, str] = {}
    for f in sorted((resources.files("dracones_mcp") / "data" / "guides").iterdir(), key=lambda p: p.name):
        if f.name.endswith(".md"):
            first = f.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
            out[f.name[:-3]] = first
    return out


def normalize_guide_name(name: Any) -> Any:
    """'Finding studies' / 'finding_studies' / 'finding-studies.md' -> 'finding-studies'."""
    if not isinstance(name, str):
        return name
    name = name.strip().lower().removesuffix(".md")
    return re.sub(r"[\s_]+", "-", name)


# Guide names as an enum, so clients see the valid values in the tool schema.
# Loose spellings are normalized before the enum check.
GuideName = Annotated[Literal[tuple(list_guides())], BeforeValidator(normalize_guide_name)]


def read_guide(name: str) -> str:
    name = normalize_guide_name(name)
    f = resources.files("dracones_mcp") / "data" / "guides" / f"{name}.md"
    if not f.is_file():
        raise ToolError(f"No guide named {name!r}. Available: {', '.join(list_guides())}")
    return f.read_text(encoding="utf-8")


def search_sources(topic: str, kind: str | None = None, limit: int = 15) -> list[dict[str, Any]]:
    words = [w for w in re.split(r"[\s,/]+", topic.lower()) if len(w) > 1]
    scored = []
    for s in load_sources():
        if kind and s.get("kind") != kind:
            continue
        hay_topics = " ".join(s.get("topics", [])).lower()
        hay = " ".join([s.get("name", ""), s.get("notes", ""), s.get("id", ""), hay_topics]).lower()
        score = 0.0
        for w in words:
            if w in hay_topics:
                score += 3
            elif w in hay:
                score += 1
        if not words:
            score = 1
        if score > 0:
            scored.append((score, s))
    scored.sort(key=lambda t: -t[0])
    return [s for _, s in scored[:limit]]


# ---------------------------------------------------------------- page fetching
async def fetch_readable(url: str) -> tuple[str, str]:
    """(title, text) for a URL, for callers that don't need the rest of the document."""
    doc = await read_document(url)
    return doc["title"], doc["text"]


_PAGE_RE = re.compile(r"\[page (\d+)\]")


def find_in_text(text: str, find: str, max_matches: int = 12, window: int = 250) -> list[dict[str, Any]]:
    """Where `find` occurs in a long text: page number (for PDFs extracted with
    [page N] markers), char offset (to read around it with fetch_page offset) and a snippet.
    Case-insensitive. Several terms separated by '|' are alternatives."""
    terms = [t.strip() for t in find.split("|") if t.strip()]
    if not terms:
        return []
    # Words may be split by line breaks in PDF text, so any whitespace run matches a space.
    pattern = re.compile("|".join(r"\s+".join(map(re.escape, t.split())) for t in terms), re.IGNORECASE)
    pages = [(m.start(), int(m.group(1))) for m in _PAGE_RE.finditer(text)]
    out: list[dict[str, Any]] = []
    last_end, last_page = -1, None
    for m in pattern.finditer(text):
        page = None
        for pos, n in pages:
            if pos <= m.start():
                page = n
            else:
                break
        if m.start() < last_end and page == last_page:  # same passage as the previous hit
            continue
        a, b = max(0, m.start() - window), min(len(text), m.end() + window)
        out.append({"page": page, "char_offset": m.start(), "match": m.group(0),
                    "snippet": re.sub(r"\s+", " ", text[a:b]).strip()})
        last_end, last_page = b, page
        if len(out) >= max_matches:
            break
    return out


# ---------------------------------------------------------------- what a page left out
MAX_LISTED = 12


def _page_ranges(pages: list[int]) -> str:
    """[2,3,4,7] -> '2-4,7', the format fetch_page(pages=...) takes."""
    out: list[list[int]] = []
    for p in pages:
        if out and p == out[-1][1] + 1:
            out[-1][1] = p
        else:
            out.append([p, p])
    return ",".join(f"{a}-{b}" if b > a else str(a) for a, b in out)


def describe_gaps(doc: dict[str, Any], url: str) -> dict[str, Any]:
    """What the text doesn't show: charts, tables better read as rows, and the documents
    the page only links to. Says how to get each one."""
    out: dict[str, Any] = {}
    visuals = doc.get("visuals") or []
    charts = [v for v in visuals if v["kind"] != "image"]
    images = [v for v in visuals if v["kind"] == "image"]
    refs = doc.get("chart_refs") or []
    if charts:
        out["charts_not_shown"] = [{k: v[k] for k in ("n", "kind", "label", "url") if v.get(k)}
                                   for v in charts[:MAX_LISTED]]
        if len(charts) > MAX_LISTED:
            out["more_charts"] = len(charts) - MAX_LISTED
    if images:
        out["images_not_shown"] = [{"label": v["label"], "url": v["url"]} for v in images[:5]]
    if charts or refs or doc.get("visual_pages"):
        tips = []
        if charts:
            tips.append(f"{len(charts)} chart(s) or embeds are not in the text; their numbers may appear nowhere else.")
        if refs:
            tips.append(f"The text points to pictures for its numbers ({', '.join(refs[:5])}).")
        if doc.get("visual_pages"):
            shown = _page_ranges(doc["visual_pages"][:40])
            tips.append(f"PDF page(s) {shown} are mostly charts or images: look=true with pages='N' shows them to you.")
        if any(page_parts.datawrapper_id(v["url"]) for v in charts):
            tips.append("fetch_page on a datawrapper.dwcdn.net url returns that chart's data.")
        if any(v["kind"] == "chart" and not page_parts.datawrapper_id(v["url"]) for v in charts):
            tips.append("fetch_page on a chart image's url shows you the picture, so you can read its printed numbers.")
        if any(v["kind"] == "embed" for v in charts):
            tips.append("Interactive embeds need a browser (or request_human).")
        tips.append("Only use numbers printed on a chart. Never estimate one from a bar or a line.")
        out["visuals_note"] = " ".join(tips)
    if doc.get("table_pages"):
        first = doc["table_pages"][:5]
        out["table_pages"] = _page_ranges(doc["table_pages"])
        out["tables_tip"] = (f"These pages hold tables. For rows with blank cells kept in place: "
                             f"fetch_page(url={url!r}, tables=true, pages='{_page_ranges(first)}')")
    if doc.get("unreadable_pages"):
        out["unreadable_pages"] = _page_ranges(doc["unreadable_pages"])
    if doc.get("leads"):
        out["primary_documents"] = doc["leads"]
    return out


def show_pictures(info: dict[str, Any], shots: list[tuple[bytes, str]]) -> ToolResult:
    """A result with pictures the model can see."""
    text = json.dumps(info, ensure_ascii=False)
    return ToolResult(content=[TextContent(type="text", text=text),
                               *[Image(data=data, format=fmt).to_image_content() for data, fmt in shots]],
                      structured_content=info)


_READ_PICTURE = ("Read only the numbers and labels printed on it, never estimate from bar lengths. verify_quote can't check "
                 "a picture, so say in the answer that the number was read from a chart, and link it.")


def next_step(docs: list[dict[str, Any]]) -> str | None:
    """Insist on the source behind a summary while it's unread."""
    strong = [d for d in docs if d["weight"] >= coverage.STRONG]
    if not strong:
        return None
    names = "; ".join(f"{d['what']}: {d['url']}" for d in strong[:3])
    return (f"REQUIRED before citing numbers from this page: open its primary document ({names}) with fetch_page. "
            "It has the exact question wording, sample, dates and subgroup tables that this page only summarizes.")


# ---------------------------------------------------------------- citation checks
_NOT_THE_WORK = ("dataset", "peer-review", "erratum", "paratext", "supplementary-materials")


def _clean_doi(s: str) -> str | None:
    m = re.search(r"10\.\d{4,9}/\S+", s.strip())
    return m.group(0).rstrip(".,;)]}>\"'").lower() if m else None


def _compact(w: dict[str, Any], short: bool = False) -> dict[str, Any]:
    """What the agent needs to cite a work, without the abstract (saves its context)."""
    keys = ("title", "year", "doi") if short else ("title", "authors", "year", "venue", "doi", "url", "type")
    out = {k: w.get(k) for k in keys if w.get(k)}
    if "authors" in out:
        out["authors"] = out["authors"][:3] + (["et al."] if len(out["authors"]) > 3 else [])
    if not short and w.get("oa_pdf"):
        out["open_access_pdf"] = True
    return out


def _surname_in(first_author: str, authors: list[str]) -> bool:
    sur = _norm(first_author).split()[-1] if _norm(first_author) else ""
    return bool(sur) and any(sur in _norm(a or "") for a in authors[:3])


async def _resolve_doi(doi: str) -> dict[str, Any] | None:
    """The work behind a DOI (OpenAlex, then Crossref), or None if neither knows it."""
    from dracones_mcp.tools.papers import openalex_get

    try:
        return await openalex_get(doi)
    except (ToolError, http.UpstreamError):
        pass
    try:
        cr = await http.get_json(f"https://api.crossref.org/works/{doi}", cache_ttl=86400,
                                 service="Crossref", retries=1)
    except http.UpstreamError as e:
        if "404" in str(e):
            return None
        raise ToolError(f"Couldn't check the DOI: OpenAlex and Crossref unreachable ({e}).") from e
    item = cr.get("message") or {}
    if not item:
        return None
    abstract = re.sub(r"<[^>]+>", " ", item.get("abstract") or "")  # JATS XML
    return {
        "title": (item.get("title") or [""])[0],
        "authors": [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in item.get("author", [])][:8],
        "year": (item.get("issued", {}).get("date-parts") or [[None]])[0][0],
        "venue": (item.get("container-title") or [None])[0],
        "doi": f"https://doi.org/{doi}", "url": item.get("URL"), "type": item.get("type"),
        "abstract": re.sub(r"\s+", " ", abstract).strip() or None,
    }


def _compare(work: dict[str, Any], title: str | None, first_author: str | None,
             year: int | None) -> dict[str, Any]:
    """Does the work a DOI resolves to match the claimed title / author / year?"""
    issues = []
    score = 100.0
    if title:
        score = float(fuzz.token_set_ratio(_norm(title), _norm(work.get("title") or "")))
        if score < 75:
            return {"verdict": "doi_title_mismatch", "score": round(score, 1), "work": _compact(work),
                    "reason": "The DOI is real but belongs to a different paper than the cited title."}
        if score < 90:
            issues.append("title differs somewhat")
    if first_author and work.get("authors") and not _surname_in(first_author, work["authors"]):
        issues.append("first author not among the paper's first three authors")
    if year and work.get("year") and abs(int(work["year"]) - int(year)) > 1:
        issues.append(f"year is {work['year']}, not {year}")
    out: dict[str, Any] = {"verdict": "likely_match_check_details" if issues else "verified",
                           "work": _compact(work)}
    if issues:
        out["reason"] = "; ".join(issues)
    return out


async def _title_match(title: str, first_author: str | None,
                       year: int | None) -> tuple[dict[str, Any] | None, float, list[dict[str, Any]]]:
    from dracones_mcp.tools.papers import openalex_search

    cands = await openalex_search(title, limit=8)
    best, best_score = None, 0.0
    for c in cands:
        s = fuzz.token_set_ratio(_norm(title), _norm(c.get("title") or ""))
        if first_author and c.get("authors") and not _surname_in(first_author, c["authors"]):
            s -= 15
        if year and c.get("year") and abs(int(c["year"]) - int(year)) > 1:
            s -= 15
        if c.get("type") in _NOT_THE_WORK:
            s -= 8  # prefer the work itself over its replication data / reviews
        if s > best_score:
            best, best_score = c, s
    return best, best_score, cands


async def _check_claim(work: dict[str, Any], claim: str, full_text: bool) -> dict[str, Any]:
    """Ask the small checker model whether the work supports the claim. Reads the
    abstract, plus a few full-text excerpts when asked (or when there's no abstract)."""
    from dracones_mcp.core import checker

    if not checker.backends():
        return {"verdict": "skipped", "reason": "No checker model: run under Claude Code, or set "
                "ANTHROPIC_API_KEY (DRACONES_CHECKER). Read the paper yourself."}
    abstract = work.get("abstract") or ""
    pdf = work.get("oa_pdf")
    excerpts, read = "", "abstract"
    if pdf and (full_text or not abstract):
        try:
            _, body = await fetch_readable(pdf)
            excerpts = checker.select_passages(body, claim)
            read = "abstract + full-text excerpts" if abstract else "full-text excerpts"
        except Exception as e:  # noqa: BLE001 - fall back to the abstract
            if not abstract:
                return {"verdict": "no_text", "reason": f"No abstract, and the PDF failed: {str(e)[:150]}"}
    if not abstract and not excerpts:
        return {"verdict": "no_text", "reason": "No abstract or open-access text. Read the paper, or request_human."}
    text = "\n\n".join(t for t in (abstract and f"Abstract: {abstract}", excerpts and f"Excerpts: {excerpts}") if t)

    out = await _judge(claim, text, read, work.get("doi") or work.get("title") or "")
    if out["verdict"] == "not_addressed" and read == "abstract":
        out["hint"] = ("Abstract only: retry with full_text=true." if pdf
                       else "Abstract only and no open-access PDF: the body may still support it.")
    return out


async def _judge(claim: str, text: str, read: str, source_id: str) -> dict[str, Any]:
    """One checker verdict on a claim, with its quoted evidence verified against the text. Cached."""
    from dracones_mcp.core import checker

    digest = hashlib.sha256(json.dumps([get_settings().checker_model, source_id, claim, read, text]).encode())
    key = "claimcheck2:" + digest.hexdigest()
    cached = http.cache.get(key)
    if cached is not None:
        return {**cached, "cached": True}
    try:
        res = await checker.judge(claim, text, read)
    except checker.CheckerError as e:
        return {"verdict": "error", "reason": str(e)[:300]}
    out: dict[str, Any] = {"verdict": res["verdict"], "evidence": res["evidence"], "reason": res["reason"],
                           "read": read, "checker": res["checker"], "tokens": res["tokens"]}
    if res["verdict"] != "not_addressed":
        m = match_quote(res["evidence"], text) if res["evidence"] else {"verdict": "not_found"}
        if m["verdict"] not in ("exact", "near_verbatim"):
            out["verdict"] = "uncertain"
            out["reason"] = f"Checker said {res['verdict']!r} but its quoted evidence isn't in the text."
    http.cache.set(key, out, 30 * 86400)
    return out


async def check_statement(claim: str, text: str, source_id: str) -> dict[str, Any]:
    """Does a source support a statement? Every number must be in it; then the checker model
    reads the passages closest to the claim (or the agent does, if there is no checker)."""
    from dracones_mcp.core import checker

    nums = quotes.check_numbers(claim, text)
    near = quotes.passages(text, claim)
    pages = quotes.locate([(m.start(), int(m.group(1))) for m in _PAGE_RE.finditer(text)])
    out: dict[str, Any] = {"numbers_found": nums["found"], "numbers_not_in_source": nums["missing"],
                           **{name: nums[k] for name, k in (("rounded_from", "rounded"), ("said_in_words", "restated"),
                                                            ("calculated_from", "calculated"),
                                                            ("source_has_other_sign", "check_sign")) if nums[k]},
                           "passages": [{**({"page": pages(p["char_offset"])} if pages(p["char_offset"]) else {}), **p}
                                        for p in near]}
    if not near:
        return {"verdict": "not_addressed", "reason": "Nothing in the source resembles this claim.", **out}
    if checker.backends():
        judged = await _judge(claim, "\n…\n".join(p["text"] for p in near), "passages closest to the claim", source_id)
        out.update({k: v for k, v in judged.items() if k in ("evidence", "reason", "checker")})
        verdict = judged["verdict"]
    else:
        verdict = "read_the_passages"
        out["reason"] = "No checker model here: compare the claim with the passages yourself."
    if nums["missing"]:
        verdict = "number_not_in_source"
        out["reason"] = (f"{', '.join(nums['missing'])} doesn't appear in the source text with this unit. If you calculated it, say so; "
                         "if it's in a chart, check the chart; otherwise it's wrong.")
    elif nums["found"] and verdict == "read_the_passages":
        out["reason"] += " The numbers do appear in the source, but maybe about something else."
    return {"verdict": verdict, **out}


# What each search tool is for, to show which ones a session never tried.
_SEARCH_ROUTES = [
    ("org_search", "aisafety", "AI-safety orgs and pollsters"),
    ("news_search", "media", "news coverage"),
    ("papers_search", "research", "academic studies"),
    ("forum_search", "aisafety", "LessWrong and EA Forum"),
    ("video_search", "media", "interviews, hearings, talks"),
    ("x_search", "social", "posts on X (paid)"),
    ("social_fetch", "social", "TikTok, Instagram, Reddit… (paid)"),
    ("feeds_recent", "aisafety", "latest newsletters and blogs"),
]


def _verify_cost(args: dict[str, Any]) -> float:
    """Haiku via the API: ~1-2.5k tokens in, ~100 out. Free on the CLI (subscription)."""
    if not args.get("claim"):
        return 0.0
    from dracones_mcp.core import checker

    b = checker.backends()
    return 0.0005 if b and b[0] == "api" else 0.0


register_cost("verify_citation", _verify_cost)
register_cost("verify_quote", _verify_cost)


# ---------------------------------------------------------------- elicitation models
class HumanReply(BaseModel):
    response: str = Field(description="What you did or found, or the info requested (paste text/links here).")


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS, annotations={"readOnlyHint": True})
    def find_sources(
        topic: Annotated[str, "Keywords, e.g. 'public opinion polling AI', 'persuasion decay', 'tiktok trends'"],
        kind: Annotated[
            Literal["forum", "newsletter", "org", "polling", "research", "preprint", "legislation",
                    "incidents", "quotes", "news", "marketing", "social", "dataset", "panel", "methods"] | None,
            "Optional filter by source kind",
        ] = None,
        limit: int = 15,
    ) -> dict[str, Any]:
        """Where to look. Searches Dracones' curated map of AI-safety, public-opinion,
        persuasion-research, legislation, news and marketing sources. Each source comes
        with the tool to use and caveats (bias, paywall, reliability). Call this first
        when you're unsure where evidence for a topic lives."""
        hits = search_sources(topic, kind, limit)
        return {"count": len(hits), "sources": hits,
                "tip": "Entries with rss can be read with feeds_recent; others with fetch_page or the named tool."}

    @mcp.tool(tags=TAGS, annotations={"readOnlyHint": True})
    def get_guide(
        name: Annotated[GuideName | None, "Guide name; omit to list all guides"] = None,
    ) -> str:
        """Dracones playbooks: which tools to chain for each task type (finding studies,
        finding quotes, public opinion/polls, media coverage, influencers, ideation,
        predicting reactions, sentiment, survey writing, human handoff) and the pitfalls to avoid. Read the
        relevant guide before starting a multi-step task."""
        if not name:
            g = list_guides()
            return "Available guides:\n" + "\n".join(f"- {k}: {v}" for k, v in g.items())
        return read_guide(name)

    @mcp.tool(tags=TAGS, annotations=RO)
    async def fetch_page(
        url: str,
        max_chars: int = 15_000,
        offset: Annotated[int, "Start reading at this character (for long pages)"] = 0,
        find: Annotated[
            str | None,
            "Instead of the content, return where this text occurs (page, char_offset, snippet). "
            "Use 'a|b' for alternatives. Good for long PDF toplines and reports",
        ] = None,
        pages: Annotated[str | None, "PDF only: read just these pages, e.g. '3-5,8'"] = None,
        tables: Annotated[
            bool, "PDF only: return the tables as rows and columns (blank cells stay blank). Use it for poll "
            "toplines and crosstabs, with pages=...",
        ] = False,
        look: Annotated[
            bool, f"PDF only: show the pages as pictures, for charts (with pages=..., up to {pictures.MAX_PAGES})",
        ] = False,
    ) -> dict[str, Any] | ToolResult:
        """Read a web page, PDF, spreadsheet (xlsx/csv, Google Sheets) or Datawrapper chart as
        text, or look at a chart image. Also reports what the text leaves out: charts (open their
        url here to see them), PDF pages with tables, and the primary documents the page links to
        (toplines, crosstabs, full reports): open those before citing the page's numbers. With
        find=..., returns only the matching passages (with PDF page numbers), then read around one
        with offset. EA Forum and LessWrong pages work. Reports bot walls or login walls instead
        of bypassing them."""
        try:
            doc = await read_document(url)
        except pictures.ImageFile as e:
            shot = await asyncio.to_thread(pictures.from_image, e.content, url)
            return show_pictures({"url": url, "kind": "image", "note": _READ_PICTURE}, [shot])
        text = doc["text"]
        is_pdf = doc["kind"] == "pdf"
        out: dict[str, Any] = {"url": url, "title": doc["title"], "total_chars": len(text)}
        if doc.get("published"):
            out["published"] = doc["published"]
            if note := recency.age_note(doc["published"]):
                out["age_note"] = note
        if is_pdf:
            out["pages"] = doc["pages"]

        if (pages or tables or look) and not is_pdf:
            raise ToolError("pages=, tables= and look= only work on PDFs. This is "
                            + ("a web page: its tables are already in the text, and each chart in charts_not_shown has "
                               "its own url to open." if doc["kind"] == "html" else "not one."))
        try:
            asked = pdf.parse_pages(pages, doc["pages"]) if pages else []
        except ValueError as e:
            raise ToolError(str(e)) from None
        if pages and not asked:
            raise ToolError(f"No such pages: the PDF has {doc['pages']}.")
        if look:
            wanted = asked or doc.get("visual_pages") or []
            if not wanted:
                raise ToolError("Say which pages to show, with pages='4'.")
            shots = await asyncio.to_thread(pictures.from_pdf, await pdf_bytes(doc["url"]), wanted[: pictures.MAX_PAGES])
            out.update({"showing_pages": _page_ranges([n for n, _, _ in shots]), "note": _READ_PICTURE})
            if rest := wanted[pictures.MAX_PAGES:]:
                out["more_pages"] = _page_ranges(rest)
            return show_pictures(out, [(data, fmt) for _, data, fmt in shots])
        if tables:
            wanted = asked or doc.get("table_pages") or []
            if not wanted:
                raise ToolError("No pages with tables were detected. Name them with pages='3-5'.")
            batch, rest = wanted[: pdf.MAX_TABLE_PAGES], wanted[pdf.MAX_TABLE_PAGES:]
            found = await asyncio.to_thread(pdf.extract_tables, await pdf_bytes(doc["url"]), batch)
            kept, size = [], 0
            for t in found:
                size += len(json.dumps(t, ensure_ascii=False))
                if kept and size > max_chars:
                    rest = sorted({x["page"] for x in found[len(kept):]} | set(rest))
                    break
                kept.append(t)
            out["tables"] = kept
            out["note"] = ("Rebuilt from the page layout. \"\" = blank in the PDF. A \"%\" often appears only in a "
                           "column's first row. For a number you'll quote, check its row and column header.")
            if rest:
                out["more_table_pages"] = _page_ranges(rest)
            if missing := [p for p in batch if p not in {t["page"] for t in found}]:
                out["no_table_found_on"] = _page_ranges(missing)
            return out

        if pages:
            marks = [(m.start(), int(m.group(1))) for m in _PAGE_RE.finditer(text)]
            ends = [p for p, _ in marks[1:]] + [len(text)]
            text = "\n\n".join(text[a:b].strip() for (a, n), b in zip(marks, ends) if n in set(asked))
            out["showing_pages"] = _page_ranges(asked)
        if offset == 0:
            out.update(describe_gaps(doc, url))
            unread = [d for d in out.get("primary_documents", []) if not coverage.is_open(session_key(), d["url"])]
            if step := next_step(unread):
                out["next_step"] = step
        if find:
            matches = find_in_text(text, find)
            out["find"] = find
            out["matches"] = matches
            out["tip"] = ("Call again with offset=<char_offset - 500> to read around a match."
                          if matches else "No matches. Try a shorter term, a synonym, or 'a|b' alternatives."
                          + (" It may be inside a chart." if out.get("visuals_note") else ""))
            return out
        if doc["kind"] == "html" and len(text) < 300 and not out.get("charts_not_shown"):
            out["note"] = ("Almost no text: the page probably builds its content with JavaScript. Use a browser, or find "
                           "the content elsewhere.")
        out.update({
            "offset": offset,
            "content": clip(text[offset:], max_chars),
            "has_more": offset + max_chars < len(text),
        })
        return out

    @mcp.tool(tags=TAGS, annotations=RO)
    async def verify_quote(
        quote: Annotated[str | None, "The exact quote you intend to use"] = None,
        url: Annotated[str | None, "Source page/PDF/video URL (YouTube URLs are checked against the transcript)"] = None,
        text: Annotated[str | None, "Alternatively, the source text itself"] = None,
        claim: Annotated[
            str | None,
            "A statement to check against the source, e.g. '61% of voters support the accord'. Every number in it "
            "must appear in the source",
        ] = None,
        speaker: Annotated[str | None, "Who you will credit it to: checks the source names them near the quote"] = None,
        date: Annotated[str | None, "The date you will give, e.g. '2026-10-08' or 'October 2026'"] = None,
    ) -> dict[str, Any]:
        """Check what you're about to write against its source: a quote, a claim with numbers,
        who said it, and when. Use it on every quote and every key number, date and attribution.
        Copy `matched_text`: it's the source's exact wording.
        Quote verdicts: exact; near_verbatim (small word differences, listed); altered (a number,
        negation, group or key word differs, see `problems`: don't use it); paraphrase_or_partial;
        not_found. Read any `warning`. claim_check verdicts: supports, partially, contradicts,
        not_addressed, number_not_in_source, read_the_passages."""
        if not (url or text):
            raise ToolError("Provide url or text.")
        if not (quote or claim or speaker or date):
            raise ToolError("Give a quote, claim, speaker or date to check.")
        published, starts, vid = None, None, None
        if text is None:
            from dracones_mcp.tools.media import youtube_id, youtube_segments

            vid = youtube_id(url or "")
            if vid:
                segs = await youtube_segments(vid)
                marks, pos = [], 0
                for seg in segs:
                    marks.append((pos, seg["start"]))
                    pos += len(seg["text"]) + 1
                text, starts = " ".join(seg["text"] for seg in segs), quotes.locate(marks)
            else:
                doc = await read_document(url)  # type: ignore[arg-type]
                text, published = doc["text"], doc.get("published")
        out: dict[str, Any] = {"source": url or "(provided text)"}
        at = None
        if quote:
            res = match_quote(quote, text)
            out.update(res)
            at = res.get("char_offset") if res["verdict"] not in ("not_found", "no_text") else None
            if page := quotes.locate([(m.start(), int(m.group(1))) for m in _PAGE_RE.finditer(text)])(at):
                out["page"] = page
            if starts is not None:
                out["timestamp_link"] = (f"https://www.youtube.com/watch?v={vid}&t={int(starts(at) or 0)}s"
                                         if at is not None else None)
        if speaker:
            out["attribution"] = quotes.check_speaker(speaker, text, at)
            if vid and out["attribution"]["verdict"] != "named_near_quote":
                out["attribution"]["note"] = ("Transcripts don't mark who is speaking. Check the video at the "
                                              "timestamp before crediting anyone.")
        if date:
            out["date_check"] = quotes.check_date(date, text, published)
        if claim:
            out["claim_check"] = await check_statement(claim, text, url or hashlib.sha256(text.encode()).hexdigest())
        return out

    @mcp.tool(tags=TAGS, annotations=RO)
    async def verify_citation(
        title: str | None = None,
        doi: str | None = None,
        first_author: str | None = None,
        year: int | None = None,
        claim: Annotated[
            str | None,
            "The statement you cite this paper for. A small model then checks the paper supports it.",
        ] = None,
        full_text: Annotated[
            bool, "With claim: also read the open-access full text (a few excerpts), not just the abstract",
        ] = False,
    ) -> dict[str, Any]:
        """Check that a cited paper exists, that its DOI, title, author and year agree
        (OpenAlex + Crossref), and optionally that it supports `claim`. Use it on every
        paper you cite. Give a DOI and/or a title, plus first author / year if known.
        Verdicts: verified, likely_match_check_details, doi_title_mismatch (the DOI is
        real but belongs to another paper), not_found_possibly_fabricated.
        claim_check verdicts: supports, partially, contradicts, not_addressed,
        uncertain (the checker's quote wasn't in the text), skipped, no_text, error."""
        from dracones_mcp.tools.papers import openalex_get

        if not doi and not title:
            raise ToolError("Provide doi or title.")
        out: dict[str, Any]
        work: dict[str, Any] | None = None
        if doi:
            ref = _clean_doi(doi)
            if not ref:
                return {"verdict": "not_found_possibly_fabricated", "reason": f"{doi!r} isn't a DOI (10.xxxx/...)."}
            work = await _resolve_doi(ref)
            if work is None:
                out = {"verdict": "not_found_possibly_fabricated",
                       "reason": f"DOI {ref} isn't registered (OpenAlex and Crossref don't know it)."}
                if title:  # maybe the paper is real and only the DOI is wrong
                    best, score, _ = await _title_match(title, first_author, year)
                    if best and score >= 90:
                        out["title_matches"] = _compact(best)
                        out["reason"] += " But the title matches the paper below: the DOI looks wrong."
                return out
            out = _compare(work, title, first_author, year)
            if out["verdict"] == "doi_title_mismatch":
                best, score, _ = await _title_match(title, first_author, year)  # type: ignore[arg-type]
                if best and score >= 90:
                    out["title_matches"] = _compact(best)
        else:
            best, score, cands = await _title_match(title, first_author, year)  # type: ignore[arg-type]
            verdict = ("verified" if score >= 90 else "likely_match_check_details" if score >= 75
                       else "not_found_possibly_fabricated")
            out = {"verdict": verdict, "score": round(score, 1), "work": _compact(best) if best else None}
            if verdict != "verified":
                out["other_candidates"] = [_compact(c, short=True) for c in cands if c is not best][:2]
            if best and verdict != "not_found_possibly_fabricated" and claim:
                try:  # full record: search results cut abstracts at 1500 chars
                    work = await openalex_get(best["id"])
                except ToolError:
                    work = best

        if claim:
            if work is None or out["verdict"] in ("not_found_possibly_fabricated", "doi_title_mismatch"):
                out["claim_check"] = {"verdict": "skipped", "reason": "Fix the citation first."}
            else:
                out["claim_check"] = await _check_claim(work, claim, full_text)
        return out

    @mcp.tool(tags=TAGS, annotations={"readOnlyHint": True})
    def sources_retrieved(limit: int = 100, ctx: Context | None = None) -> dict[str, Any]:
        """URLs that tools opened or returned as results in this session (from the
        provenance log), grouped by tool. Links that only appeared inside a page's text
        are not included: fetch a page before citing it. Use before answering to make
        sure every source you cite was really retrieved."""
        by_tool, total = recent_urls(session_key(ctx), limit)
        out: dict[str, Any] = {"count": sum(len(v) for v in by_tool.values()), "by_tool": by_tool}
        if unread := coverage.unread_documents(session_key(ctx)):
            out["unread_primary_documents"] = unread
        if total > out["count"]:
            out["note"] = f"Showing the {out['count']} most recent of {total} URLs; raise limit for more."
        return out

    @mcp.tool(tags=TAGS, annotations={"readOnlyHint": True})
    def research_coverage(
        topics: Annotated[
            list[str] | None,
            "The parts a complete answer needs (about 5-10), e.g. ['support for AI regulation', 'trust in AI "
            "companies', 'party differences']. Adds to the checklist",
        ] = None,
        answered: Annotated[
            dict[str, str] | None, "Topics you've finished, with the source: {'party differences': 'https://…'}",
        ] = None,
        web_searches: Annotated[
            list[str] | None, "Queries you ran with your own web search (this server can't see them)",
        ] = None,
        start_over: Annotated[bool, "Clear the topic list first (new question)"] = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Your checklist for a research question. Call it with `topics` when you start, and again
        before answering: it shows which topics are still empty, what was searched, which routes
        were never tried (including your own web search), and primary documents (toplines,
        crosstabs) that pages linked to and you haven't opened. Also use it to tell the user what
        was and wasn't searched."""
        sess = session_key(ctx)
        coverage.set_topics(sess, topics or [], replace=start_over)
        st = coverage.state(sess)
        for t, src in (answered or {}).items():
            coverage.set_topics(sess, [t])
            st.done[next((x for x in st.topics if x.lower() == t.strip().lower()), t)] = src
        st.web_searches.extend(q for q in web_searches or [] if q not in st.web_searches)
        rows = coverage.topic_status(sess)
        empty = [r["topic"] for r in rows if r["status"] == "empty"]
        unread = coverage.unread_documents(sess)
        enabled = get_settings().enabled_toolsets
        never = [f"{t}: {what}" for t, ts, what in _SEARCH_ROUTES if ts in enabled and not st.calls.get(t)]
        if not st.web_searches:
            never.insert(0, "your own web search: the whole web, which none of these tools cover")
        steps = []
        if not st.topics:
            asked = " ".join(q["query"] for q in st.searches[-4:])
            steps.append("Set topics=[…]: what must a complete answer cover? Starting points to adapt: "
                         + "; ".join(coverage.starter_topics(asked)) + ".")
        if empty:
            steps.append(f"Search the empty topics: {', '.join(empty)}.")
        if unread:
            steps.append("Open the unread primary documents with fetch_page. For any marked `tried`, look for another "
                         "copy with your own web search, and say so in the answer if you never got to read it.")
        if not st.web_searches:
            steps.append("If you have a web search tool, use it now and report it in web_searches.")
        steps.append("In the answer, say where you looked, what you didn't try, and which topics came up empty. Give every "
                     "relevant finding with its numbers, wording, date, sample and link: these are working documents, so "
                     "complete beats short.")
        return {
            "topics": rows, "topics_still_empty": empty,
            "searched": [{k: v for k, v in q.items() if not k.startswith("_")} for q in st.searches[-30:]],
            "own_web_searches": st.web_searches[-20:],
            "never_tried": never, "unread_primary_documents": unread, "next_steps": steps,
        }

    @mcp.tool(tags=TAGS)
    async def request_human(
        kind: Annotated[
            Literal["hard_to_access", "login_needed", "captcha_or_bot_wall", "forbidden_site", "paywall",
                    "judgement_call", "physical_action", "other"],
            "Why a human is needed",
        ],
        instructions: Annotated[str, "Exactly what the human should do and what to send back"],
        url: str | None = None,
        human_response: Annotated[
            str | None,
            "Only for clients without elicitation: the user's reply that you collected in chat",
        ] = None,
        ctx: Context | None = None,
    ) -> Any:
        """Hand a step to a human: logging in, solving a CAPTCHA, opening a site the
        agent must not access, paywalled content, a judgement call, or anything offline.
        Shows a form in clients that support MCP elicitation. Otherwise returns
        instructions to ask the user in chat. Never guess what the human would say."""
        if human_response is not None:
            return {"status": "answered", "via": "chat", "response": human_response}
        msg = f"[{kind}] {instructions}" + (f"\nURL: {url}" if url else "")
        ans = await ask_human(
            ctx, key="dracones_request_human", message=msg, response_model=HumanReply,
            fallback_resume="Show the user these instructions, wait for their reply, then call "
            "request_human again with the same kind/instructions and human_response='<their reply>'.",
        )
        if isinstance(ans, Pending):
            return ans.result
        if not ans.accepted:
            return {"status": ans.action, "message": "The human declined or dismissed the request. "
                    "Don't retry the same thing. Adapt the plan or ask the user."}
        return {"status": "answered", "via": ans.via, "response": (ans.content or {}).get("response")}


