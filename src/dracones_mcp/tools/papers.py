"""`research` toolset: scholarly literature across all fields (not just CS).

OpenAlex is the default. It's free, covers social science, psychology,
communication and preprints (PsyArXiv/SocArXiv/SSRN/arXiv), and has citation
graphs and open-access links. Semantic Scholar is a second opinion with
different relevance ranking and TLDRs. Scite and Consensus (citation context,
claim-level synthesis) come in through the proxies when enabled.
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.config import get_settings
from dracones_mcp.core import coverage, http
from dracones_mcp.core.provenance import session_key

TAGS = {"research"}
RO = {"readOnlyHint": True, "openWorldHint": True}

OPENALEX = "https://api.openalex.org"
S2 = "https://api.semanticscholar.org/graph/v1"

FIELDS = {
    "psychology": 32, "social_sciences": 33, "economics": 20, "business_marketing": 14,
    "decision_sciences": 18, "computer_science": 17, "medicine": 27, "health_professions": 36,
    "arts_humanities": 12, "neuroscience": 28, "environmental_science": 23,
}
Field = Literal[
    "psychology", "social_sciences", "economics", "business_marketing", "decision_sciences",
    "computer_science", "medicine", "health_professions", "arts_humanities", "neuroscience",
    "environmental_science",
]

OA_SELECT = (
    "id,doi,display_name,publication_year,publication_date,cited_by_count,authorships,"
    "primary_location,open_access,abstract_inverted_index,type,primary_topic,best_oa_location"
)


def _oa_params(extra: dict[str, Any]) -> dict[str, Any]:
    s = get_settings()
    p = dict(extra)
    if s.openalex_api_key:
        p["api_key"] = s.openalex_api_key
    return p


def _abstract(inv: dict[str, list[int]] | None, max_chars: int = 1500) -> str | None:
    if not inv:
        return None
    pos: list[tuple[int, str]] = [(i, w) for w, idxs in inv.items() for i in idxs]
    pos.sort()
    text = " ".join(w for _, w in pos)
    return text if len(text) <= max_chars else text[:max_chars] + "…"


def _norm_openalex(w: dict[str, Any], abstract_chars: int = 1500) -> dict[str, Any]:
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    oa = w.get("best_oa_location") or {}
    return {
        "id": (w.get("id") or "").replace("https://openalex.org/", ""),
        "title": w.get("display_name"),
        "year": w.get("publication_year"),
        "date": w.get("publication_date"),
        "type": w.get("type"),
        "authors": [a.get("author", {}).get("display_name") for a in (w.get("authorships") or [])][:8],
        "venue": src.get("display_name"),
        "cited_by": w.get("cited_by_count"),
        "doi": w.get("doi"),
        "url": loc.get("landing_page_url") or w.get("doi"),
        "oa_pdf": oa.get("pdf_url") or (w.get("open_access") or {}).get("oa_url"),
        "topic": ((w.get("primary_topic") or {}).get("display_name")),
        "abstract": _abstract(w.get("abstract_inverted_index"), abstract_chars),
    }


async def openalex_search(
    query: str,
    *,
    limit: int = 10,
    from_year: int | None = None,
    to_year: int | None = None,
    field: str | None = None,
    preprints_only: bool = False,
    open_access_only: bool = False,
    sort: str = "relevance",
) -> list[dict[str, Any]]:
    filters = []
    if from_year or to_year:
        filters.append(f"publication_year:{from_year or ''}-{to_year or ''}")
    if field:
        filters.append(f"primary_topic.field.id:{FIELDS[field]}")
    if preprints_only:
        filters.append("type:preprint")
    if open_access_only:
        filters.append("is_oa:true")
    sort_map = {"relevance": "relevance_score:desc", "citations": "cited_by_count:desc",
                "recent": "publication_date:desc"}
    params = _oa_params({
        "search": query, "per-page": min(max(limit, 1), 50), "select": OA_SELECT,
        "sort": sort_map.get(sort, "relevance_score:desc"),
    })
    if filters:
        params["filter"] = ",".join(filters)
    data = await http.get_json(f"{OPENALEX}/works", params=params, cache_ttl=86400, service="OpenAlex")
    return [_norm_openalex(w) for w in data.get("results", [])]


def _openalex_ref(ident: str) -> str:
    ident = ident.strip()
    if ident.startswith("https://openalex.org/"):
        return ident.rsplit("/", 1)[-1]
    if re.match(r"^W\d+$", ident):
        return ident
    m = re.search(r"(10\.\d{4,9}/\S+)", ident)
    if m:
        return f"doi:{m.group(1)}"
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([\d.]+)", ident) or re.match(r"^(\d{4}\.\d{4,5})(v\d+)?$", ident)
    if m:
        return f"doi:10.48550/arXiv.{m.group(1)}"
    raise ToolError(f"Unrecognized paper id {ident!r}. Use a DOI, OpenAlex W-id, or arXiv id.")


async def openalex_get(ident: str) -> dict[str, Any]:
    ref = _openalex_ref(ident)
    try:
        w = await http.get_json(
            f"{OPENALEX}/works/{ref}", params=_oa_params({"select": OA_SELECT}),
            cache_ttl=86400, service="OpenAlex", retries=1,
        )
    except http.UpstreamError as e:
        if "404" in str(e):
            raise ToolError(f"Not found in OpenAlex: {ident}") from e
        raise
    return _norm_openalex(w, abstract_chars=4000)


async def s2_search(query: str, *, limit: int = 10, from_year: int | None = None,
                    to_year: int | None = None) -> list[dict[str, Any]]:
    s = get_settings()
    headers = {"x-api-key": s.semantic_scholar_api_key} if s.semantic_scholar_api_key else None
    params: dict[str, Any] = {
        "query": query, "limit": min(limit, 100),
        "fields": "title,year,authors,venue,citationCount,externalIds,url,tldr,openAccessPdf,abstract,publicationTypes",
    }
    if from_year or to_year:
        params["year"] = f"{from_year or ''}-{to_year or ''}"
    data = await http.get_json(f"{S2}/paper/search", params=params, headers=headers,
                               cache_ttl=86400, service="Semantic Scholar", retries=4)
    out = []
    for p in data.get("data") or []:
        ext = p.get("externalIds") or {}
        abstract = p.get("abstract") or ""
        out.append({
            "id": f"S2:{p.get('paperId')}",
            "title": p.get("title"), "year": p.get("year"),
            "authors": [a.get("name") for a in (p.get("authors") or [])][:8],
            "venue": p.get("venue"), "cited_by": p.get("citationCount"),
            "doi": f"https://doi.org/{ext['DOI']}" if ext.get("DOI") else None,
            "url": p.get("url"),
            "oa_pdf": (p.get("openAccessPdf") or {}).get("url"),
            "tldr": (p.get("tldr") or {}).get("text"),
            "abstract": abstract[:1500] + ("…" if len(abstract) > 1500 else ""),
        })
    return out


SHORT_ABSTRACT = 300


def _cut(text: str | None, n: int) -> str | None:
    if not text or len(text) <= n:
        return text or None
    return text[:n].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def search_row(w: dict[str, Any], abstracts: str) -> dict[str, Any]:
    """A search hit with what's needed to pick it. The rest is one paper() call away."""
    names = [a for a in w.get("authors") or [] if a]
    doi, url = w.get("doi"), w.get("url")
    row = {
        "id": w.get("id"), "title": w.get("title"), "year": w.get("year"),
        "authors": ", ".join(names[:3]) + (" et al." if len(names) > 3 else ""),
        "venue": w.get("venue"), "cited_by": w.get("cited_by"), "doi": doi,
        "url": None if doi else url, "oa_pdf": w.get("oa_pdf"),
        "type": w.get("type") if w.get("type") not in (None, "article") else None,
        "tldr": w.get("tldr"),
        "abstract": {"none": None, "short": None if w.get("tldr") else _cut(w.get("abstract"), SHORT_ABSTRACT),
                     "full": w.get("abstract")}[abstracts],
    }
    return {k: v for k, v in row.items() if v not in (None, "")}


def _same_paper_key(w: dict[str, Any]) -> str:
    if w.get("doi"):
        return w["doi"].lower().removeprefix("https://doi.org/")
    return re.sub(r"\W+", " ", (w.get("title") or "").lower()).strip()


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS, annotations=RO)
    async def papers_search(
        query: Annotated[str, "Plain-language or keyword query, e.g. 'durability of persuasion effects survey experiment'"],
        source: Literal["openalex", "semanticscholar", "both"] = "openalex",
        from_year: int | None = None,
        to_year: int | None = None,
        field: Annotated[Field | None, "Restrict to a discipline (OpenAlex only)"] = None,
        preprints_only: Annotated[bool, "Only preprints (PsyArXiv, SocArXiv, SSRN, arXiv…) for recent work"] = False,
        open_access_only: bool = False,
        sort: Literal["relevance", "citations", "recent"] = "relevance",
        limit: int = 10,
        abstracts: Annotated[
            Literal["short", "full", "none"],
            "short = the first ~300 characters (enough to choose). To read an abstract, call paper(<doi>) on that one",
        ] = "short",
    ) -> dict[str, Any]:
        """Search scholarly papers in every field (social science, psychology,
        communication, public health, marketing, CS). Returns title, authors, year,
        venue, citation count, DOI, open-access PDF and the start of the abstract. Then call
        paper(<doi>) on the relevant ones for the full abstract: don't describe a study from the
        shortened one. For methods critique, read the paper itself (fetch_page on oa_pdf)."""
        tasks = []
        if source in ("openalex", "both"):
            tasks.append(openalex_search(query, limit=limit, from_year=from_year, to_year=to_year,
                                         field=field, preprints_only=preprints_only,
                                         open_access_only=open_access_only, sort=sort))
        if source in ("semanticscholar", "both"):
            tasks.append(s2_search(query, limit=limit, from_year=from_year, to_year=to_year))
        results = await asyncio.gather(*tasks, return_exceptions=True)
        out: dict[str, Any] = {}
        names = [n for n in ("openalex", "semanticscholar") if source in (n, "both")]
        if all(isinstance(r, Exception) for r in results):
            raise ToolError("; ".join(str(r) for r in results))
        seen: dict[str, dict[str, Any]] = {}
        for name, r in zip(names, results, strict=True):
            if isinstance(r, Exception):
                out[name] = {"error": str(r)}
                continue
            rows = []
            for w in r:
                key = _same_paper_key(w)
                if key in seen:  # the other index had it: keep one, with this one's TLDR
                    if w.get("tldr"):
                        seen[key].setdefault("tldr", w["tldr"])
                        if abstracts == "short":  # one summary is enough to choose
                            seen[key].pop("abstract", None)
                    continue
                seen[key] = search_row(w, abstracts)
                rows.append(seen[key])
            out[name] = rows
        if abstracts == "short":
            out["tip"] = "Abstracts are cut. Call paper(<doi>) for the full one of each paper you'll use."
        out.update(coverage.reminder(session_key()))
        return out

    @mcp.tool(tags=TAGS, annotations=RO)
    async def paper(
        paper: Annotated[str, "DOI, doi.org URL, OpenAlex W-id, or arXiv id/URL"],
        citations: Annotated[
            Literal["citing", "references"] | None,
            "Omit for the paper itself. citing = later papers that cite it (follow-ups, replications, "
            "critiques); references = what it cites (the foundations)",
        ] = None,
        sort: Annotated[Literal["citations", "recent"], "Order of the citations list"] = "citations",
        limit: Annotated[int, "Max papers in the citations list"] = 15,
    ) -> dict[str, Any]:
        """One paper: full metadata and abstract, with an open-access PDF link when
        available (read it with fetch_page). With `citations`, walks the citation graph
        instead: 'citing' finds replications, critiques and newer work, 'references'
        the foundations. For whether citing papers support or dispute a claim, use
        the Scite service when it's enabled."""
        base = await openalex_get(paper)
        if citations is None:
            return base
        wid = base["id"]
        flt = f"cites:{wid}" if citations == "citing" else f"cited_by:{wid}"
        params = _oa_params({
            "filter": flt, "per-page": min(limit, 50), "select": OA_SELECT,
            "sort": "cited_by_count:desc" if sort == "citations" else "publication_date:desc",
        })
        data = await http.get_json(f"{OPENALEX}/works", params=params, cache_ttl=86400, service="OpenAlex")
        works = [_norm_openalex(w, abstract_chars=400) for w in data.get("results", [])]
        return {"paper": {k: base[k] for k in ("id", "title", "year", "cited_by")},
                "citations": citations, "total": data.get("meta", {}).get("count"), "works": works}
