"""`core` toolset: knowledge map, guides, page fetching, verification, human
handoff, spend control. Always enabled."""

from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
from functools import lru_cache
from importlib import resources
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

import yaml
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, BeforeValidator, Field
from rapidfuzz import fuzz

from dracones_mcp.config import get_settings
from dracones_mcp.core import http
from dracones_mcp.core.cost import register_cost, state_for
from dracones_mcp.core.human import Pending, ask_human
from dracones_mcp.core.output import clip, html_to_markdown
from dracones_mcp.core.provenance import recent_urls, session_key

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
    """(title, markdown text) for a URL. Uses forum markdown APIs where available."""
    host = urlparse(url).netloc.lower()
    m = re.search(r"/posts/([A-Za-z0-9]{17})", url)
    if m and any(h in host for h in ("lesswrong.com", "alignmentforum.org", "effectivealtruism.org")):
        from dracones_mcp.tools.forums import forum_markdown  # falls back to a mirror if the site is down

        text = await forum_markdown(host, f"/api/post/{m.group(1)}", ttl=3600)
        title = text.splitlines()[0].lstrip("# ") if text else ""
        return title, text

    resp_text = await http.request("GET", url, expect="text", cache_ttl=1800, service=host)
    if url.lower().endswith(".pdf") or resp_text.startswith("%PDF"):
        return await _fetch_pdf(url)
    if "<html" not in resp_text[:2000].lower() and "<body" not in resp_text[:5000].lower():
        return "", resp_text  # already plain text / markdown / json
    return html_to_markdown(resp_text, base_url=url)


async def _fetch_pdf(url: str) -> tuple[str, str]:
    import logging

    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # malformed-but-readable PDFs warn a lot

    resp = await http.client().get(url)
    if resp.status_code >= 400:
        raise http.UpstreamError(f"PDF download failed: HTTP {resp.status_code}")
    reader = PdfReader(io.BytesIO(resp.content))
    # NFKC turns ligatures ("ﬁ" -> "fi") back into letters, so searching "benefits" works.
    pages = [unicodedata.normalize("NFKC", p.extract_text() or "") for p in reader.pages]
    title = (reader.metadata.title if reader.metadata else "") or ""
    return title, "\n\n".join(f"[page {i + 1}]\n{t}" for i, t in enumerate(pages))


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


# ---------------------------------------------------------------- quote matching
def _norm(s: str) -> str:
    s = s.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[^\w\s']", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def match_quote(quote: str, text: str) -> dict[str, Any]:
    nq, nt = _norm(quote), _norm(text)
    if not nq or not nt:
        return {"score": 0.0, "verdict": "no_text"}
    if nq in nt:
        start = nt.index(nq)
        score, end = 100.0, start + len(nq)
    else:
        al = fuzz.partial_ratio_alignment(nq, nt, score_cutoff=0)
        if al is None:
            return {"score": 0.0, "verdict": "not_found"}
        score, start, end = al.score, al.dest_start, al.dest_end
    verdict = (
        "exact" if score >= 97 else
        "near_verbatim" if score >= 88 else
        "paraphrase_or_partial" if score >= 70 else
        "not_found"
    )
    ctx_start, ctx_end = max(0, start - 300), min(len(nt), end + 300)
    return {
        "score": round(score, 1),
        "verdict": verdict,
        "matched_text": nt[start:end],
        "context": nt[ctx_start:ctx_end],
        "char_offset": start,
        "_norm_len": len(nt),
    }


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

    model = get_settings().checker_model
    key = "claimcheck:" + hashlib.sha256(json.dumps([model, work.get("doi") or work.get("title"),
                                                     _norm(claim), read]).encode()).hexdigest()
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
    elif read == "abstract":
        out["hint"] = ("Abstract only: retry with full_text=true." if pdf
                       else "Abstract only and no open-access PDF: the body may still support it.")
    http.cache.set(key, out, 30 * 86400)
    return out


def _verify_cost(args: dict[str, Any]) -> float:
    """Haiku via the API: ~1-2.5k tokens in, ~100 out. Free on the CLI (subscription)."""
    if not args.get("claim"):
        return 0.0
    from dracones_mcp.core import checker

    b = checker.backends()
    return 0.0005 if b and b[0] == "api" else 0.0


register_cost("verify_citation", _verify_cost)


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
    ) -> dict[str, Any]:
        """Fetch a web page or PDF as readable markdown/text. LessWrong/AF/EA Forum post
        URLs are read through their markdown API. With find=..., returns only the matching
        passages (with PDF page numbers), then read around one with offset. Reports bot
        walls or login walls instead of bypassing them. Use request_human or the browser for those."""
        title, text = await fetch_readable(url)
        total = len(text)
        out: dict[str, Any] = {"url": url, "title": title, "total_chars": total}
        is_pdf = text.startswith("[page 1]")
        if is_pdf:
            out["pages"] = len(_PAGE_RE.findall(text))
            out["note"] = ("Text extracted from a PDF: tables and charts can come out scrambled. "
                           "Check numbers against the page before quoting them.")
        if find:
            matches = find_in_text(text, find)
            out["find"] = find
            out["matches"] = matches
            out["tip"] = ("Call again with offset=<char_offset - 500> to read around a match."
                          if matches else "No matches. Try a shorter term, a synonym, or 'a|b' alternatives.")
            return out
        out.update({
            "offset": offset,
            "content": clip(text[offset:], max_chars),
            "has_more": offset + max_chars < total,
        })
        return out

    @mcp.tool(tags=TAGS, annotations=RO)
    async def verify_quote(
        quote: Annotated[str, "The exact quote you intend to use"],
        url: Annotated[str | None, "Source page/PDF/video URL (YouTube URLs are checked against the transcript)"] = None,
        text: Annotated[str | None, "Alternatively, the source text itself"] = None,
    ) -> dict[str, Any]:
        """Check that a quote really appears in its source (fuzzy match, robust to
        punctuation/case). Returns score, verdict (exact / near_verbatim /
        paraphrase_or_partial / not_found), surrounding context, and for YouTube a
        timestamped link. Run this on every quote before presenting it as verbatim."""
        if not (url or text):
            raise ToolError("Provide url or text.")
        timestamp_link = None
        if text is None:
            from dracones_mcp.tools.media import youtube_id, youtube_segments

            vid = youtube_id(url or "")
            if vid:
                segs = await youtube_segments(vid)
                # Map positions in the normalized transcript back to segment start times.
                parts, offsets, pos = [], [], 0
                for s in segs:
                    offsets.append((pos, s["start"]))
                    n = _norm(s["text"])
                    parts.append(n)
                    pos += len(n) + (1 if n else 0)
                text = " ".join(p for p in parts if p)
                res = match_quote(quote, text)
                if res.get("char_offset") is not None:
                    start = 0.0
                    for off, st in offsets:
                        if off <= res["char_offset"]:
                            start = st
                        else:
                            break
                    timestamp_link = f"https://www.youtube.com/watch?v={vid}&t={int(start)}s"
                res.pop("_norm_len", None)
                return {"source": url, **res, "timestamp_link": timestamp_link}
            _, text = await fetch_readable(url)  # type: ignore[arg-type]
        res = match_quote(quote, text)
        res.pop("_norm_len", None)
        return {"source": url or "(provided text)", **res}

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
        if total > out["count"]:
            out["note"] = f"Showing the {out['count']} most recent of {total} URLs; raise limit for more."
        return out

    @mcp.tool(tags=TAGS)
    async def request_human(
        kind: Annotated[
            Literal["login_needed", "captcha_or_bot_wall", "forbidden_site", "paywall",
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

    @mcp.tool(tags=TAGS)
    def spend_control(
        action: Literal["status", "approve"] = "status",
        tool_name: str | None = None,
        scope: Literal["once", "session"] = "once",
        extra_budget_usd: float = 0.0,
        user_confirmed: Annotated[bool, "Must be true: only approve after the user explicitly agreed"] = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """See estimated spend on paid tools this session, or record a user's approval
        (only needed in clients without elicitation, when a paid tool returned
        HUMAN_ACTION_REQUIRED). Never approve without the user's explicit consent."""
        st = state_for(session_key(ctx))
        if action == "approve":
            if not user_confirmed or not tool_name:
                raise ToolError("Ask the user first; then call with tool_name and user_confirmed=true.")
            (st.approved_session if scope == "session" else st.approved_once).add(tool_name)
            st.extra_budget += max(0.0, extra_budget_usd)
        return {
            "spent_usd_est": round(st.spent, 4),
            "budget_usd": round(st.budget, 2),
            "approved_for_session": sorted(st.approved_session),
            "approved_once": sorted(st.approved_once),
            "recent_calls": st.log[-20:],
        }


