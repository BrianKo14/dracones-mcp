"""`aisafety` toolset: search *inside* AI-safety orgs and pollsters (`org_search`).

Most of these sites have no API. Each registry entry in `data/sources.yaml` can carry a
`search:` list saying how to search it. One adapter per method:

- wordpress: the WordPress REST search endpoint (`/wp-json/wp/v2/search`). FLI, Rethink
  Priorities, AI Impacts, Pew, AP-NORC. FLI's custom types (open letters, safety index,
  documents) come back as `type`.
- substack:  `/api/v1/archive?search=` on Substack publications (ControlAI, CAIS newsletter, Epoch).
- sitemap:   score the page URLs (slug words) of the site's sitemap against the query.
- listing:   score the links (anchor text + URL) on an index page, e.g. a "polls" page.
- rss:       keyword-filter the site's feed.
- none:      no way in found. Only web-search hints are returned.

Sitemap and listing fetches respect robots.txt. Bot walls raise BlockedError (reported
per source, never bypassed).
"""

from __future__ import annotations

import asyncio
import html
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.core import http

TAGS = {"aisafety"}
RO = {"readOnlyHint": True, "openWorldHint": True}

METHODS = {"wordpress", "substack", "sitemap", "listing", "rss", "none"}
# For methods that match on titles/URLs only (sitemap, listing, rss): a result must cover at
# least this share of the weighted query, so pages matching only a common word drop out.
MIN_SCORE = 0.5
ROBOTS_AGENT = "dracones-mcp"

_STOP = {
    "the", "a", "an", "of", "on", "in", "and", "or", "to", "for", "about", "with", "by", "is",
    "are", "at", "from", "what", "how", "do", "does", "vs", "www", "com", "org", "html", "aspx",
    "php", "en", "us",
}
_GENERIC_TITLES = {"methodology", "appendix", "acknowledgments", "acknowledgements", "topline",
                   "detailed tables", "survey questions", "references"}


# ---------------------------------------------------------------- text scoring
def _stem(w: str) -> str:
    for suf in ("ing", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


def tokens(text: str) -> list[str]:
    """Lowercase word stems, with 'artificial intelligence' folded into 'ai' and
    'super intelligence' / 'super-intelligent' into 'superintelligence'."""
    t = html.unescape(text or "").lower()
    t = re.sub(r"artificial[\s_-]+intelligence", " ai ", t)
    t = re.sub(r"super[\s_-]+intelligen(ce|t)", r"superintelligen\1", t)
    words = re.split(r"[^a-z0-9]+", t)
    return [_stem(w) for w in words if w and w not in _STOP and not w.isdigit() and (len(w) > 1)]


def score(query_tokens: list[str], text: str, weights: dict[str, float] | None = None) -> float:
    """Weighted share of query words found in text (0..1). Without weights, every word counts the same."""
    if not query_tokens:
        return 0.0
    have = set(tokens(text))
    w = weights or {}
    total = sum(w.get(q, 1.0) for q in query_tokens)
    return sum(w.get(q, 1.0) for q in query_tokens if q in have) / total


def idf_weights(query_tokens: list[str], texts: list[str]) -> dict[str, float]:
    """Rarer words count more: on YouGov 'poll' is in thousands of URLs, 'superintelligence'
    in almost none, so a page matching only 'poll' must not rank like a real hit.
    Needs a corpus of at least 20 items, otherwise all words count the same."""
    n = len(texts)
    if n < 20:
        return {}
    df = dict.fromkeys(query_tokens, 0)
    for t in texts:
        have = set(tokens(t))
        for q in query_tokens:
            if q in have:
                df[q] += 1
    return {q: math.log((n + 1) / (df[q] + 1)) + 1 for q in query_tokens}


def slug_text(url: str) -> str:
    """Words from the meaningful part of a URL path, e.g.
    /poll/648953/americans-express-real-concerns-artificial-intelligence.aspx ->
    'americans express real concerns artificial intelligence'."""
    path = urlparse(url).path
    path = re.sub(r"\.(aspx|html?|php|pdf)$", "", path, flags=re.IGNORECASE)
    segs = [re.sub(r"^\d{5,}-(?=[a-z])", "", s) for s in path.split("/")  # YouGov-style "56084-title"
            if s and not re.fullmatch(r"[a-z]{2}(-[a-z]{2})?|\d+", s)]
    if not segs:
        return ""
    # The last segment is the page's own slug. Add its parent when it's too short to say
    # much on its own, e.g. /data/polling/2026-10.
    last = segs[-1]
    if len(re.findall(r"[a-z]{3,}", last.lower())) < 2 and len(segs) > 1:
        last = f"{segs[-2]} {last}"
    return re.sub(r"[-_]+", " ", last).strip()


def date_from_url(url: str) -> str | None:
    m = re.search(r"/(20\d\d)/(\d\d)/(\d\d)/", url) or re.search(r"/(20\d\d)/(\d\d)/", url)
    if not m:
        return None
    parts = m.groups()
    return "-".join(parts) if len(parts) == 3 else f"{parts[0]}-{parts[1]}"


def _domain(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


# ---------------------------------------------------------------- parsing
_BLOCK_RE = re.compile(r"<(url|sitemap)\b[^>]*>(.*?)</\1>", re.DOTALL | re.IGNORECASE)
_LOC_RE = re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", re.IGNORECASE)
_LASTMOD_RE = re.compile(r"<lastmod>\s*([^<\s]+)", re.IGNORECASE)


def parse_sitemap(xml: str) -> tuple[list[dict[str, str]], list[str]]:
    """Return (pages [{url, lastmod}], child sitemap URLs). Regex-based on purpose:
    real sitemaps use inconsistent namespaces (even https://www.sitemaps.org)."""
    pages: list[dict[str, str]] = []
    children: list[str] = []
    for kind, body in _BLOCK_RE.findall(xml):
        loc = _LOC_RE.search(body)
        if not loc:
            continue
        url = html.unescape(loc.group(1))
        if kind.lower() == "sitemap":
            children.append(url)
        else:
            lm = _LASTMOD_RE.search(body)
            pages.append({"url": url, "lastmod": lm.group(1)[:10] if lm else ""})
    return pages, children


def rewrite_host(url: str, host_rewrite: dict[str, str] | None) -> str:
    for bad, good in (host_rewrite or {}).items():
        url = url.replace(bad, good)
    return url


def extract_links(page_html: str, base_url: str) -> list[dict[str, str]]:
    """(text, url) for every content link on an index page, nav/footer dropped."""
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(page_html)
    for sel in ("script", "style", "nav", "footer", "header", "noscript", "svg"):
        for node in tree.css(sel):
            node.decompose()
    out, seen = [], set()
    page = base_url.split("#")[0].rstrip("/")
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        url = urljoin(base_url, href).split("#")[0]
        if url.rstrip("/") == page or url in seen:
            continue
        text = " ".join(a.text(separator=" ", strip=True).split())
        if len(text) < 3:
            continue
        if len(tokens(text)) <= 2 and slug_text(url):  # "Source", "Download this data", "PDF"
            text = f"{slug_text(url)} ({text})"
        seen.add(url)
        out.append({"text": text[:200], "url": url})
    return out


def _haystack(it: dict[str, Any]) -> str:
    return f"{it.get('title', '')} {it.get('snippet', '')} {slug_text(it['url'])}"


def rank(items: list[dict[str, Any]], qtok: list[str], *, keep_unmatched: bool, base: float = 0.0,
         min_score: float = 0.0) -> list[dict[str, Any]]:
    """Score items on title + snippet + URL slug (rare words weigh more), drop weak
    matches (unless keep_unmatched, for results a search API already matched), sort."""
    texts = [_haystack(it) for it in items]
    weights = idf_weights(qtok, texts)
    out = []
    for it, text in zip(items, texts):
        s = score(qtok, text, weights)
        if not keep_unmatched and (s == 0 or s < min_score):
            continue
        it["score"] = round(base + s, 3)
        out.append(it)
    out.sort(key=lambda x: (x["score"], x.get("date") or ""), reverse=True)  # newest first among ties
    return out


# ---------------------------------------------------------------- robots.txt
async def robots_allows(url: str) -> bool:
    robots_url = f"{_origin(url)}/robots.txt"
    try:
        text = await http.get_text(robots_url, cache_ttl=86400, retries=0, service=f"{_domain(url)} robots")
    except ToolError:
        return True  # no robots.txt (or unreachable): allowed
    rp = RobotFileParser()
    rp.parse(text.splitlines())
    return rp.can_fetch(ROBOTS_AGENT, url)


class RobotsDisallowed(ToolError):
    pass


async def _polite_get(url: str, ttl: int, service: str) -> str:
    if not await robots_allows(url):
        raise RobotsDisallowed(f"robots.txt disallows {url}; not fetched. Use a web search or request_human.")
    return await http.get_text(url, cache_ttl=ttl, service=service, retries=1)


# ---------------------------------------------------------------- adapters
async def search_wordpress(cfg: dict[str, Any], query: str, qtok: list[str], limit: int) -> list[dict[str, Any]]:
    base = cfg["base"].rstrip("/")
    params: dict[str, Any] = {"search": query, "per_page": cfg.get("per_page", 30 if cfg.get("strict") else 15)}
    if cfg.get("subtypes"):
        params["subtype"] = ",".join(cfg["subtypes"])
    data = await http.get_json(f"{base}/wp-json/wp/v2/search", params=params, cache_ttl=3600,
                               service=f"{_domain(base)} WordPress search", retries=1)
    items = []
    for d in data if isinstance(data, list) else []:
        url = d.get("url") or ""
        title = html.unescape(d.get("title") or "")
        if title.strip().lower() in _GENERIC_TITLES:  # Pew's report sub-pages
            title = f"{slug_text(url)} ({title})"
        items.append({"title": title, "url": url, "date": date_from_url(url), "type": d.get("subtype")})
    # WordPress already matched the query (in the body too). Pew's ranking is noise, so
    # 'strict' sites keep only title/slug matches.
    ranked = rank(items, qtok, keep_unmatched=not cfg.get("strict"), base=0.0 if cfg.get("strict") else 0.2)
    for it in ranked:  # a report's methodology/appendix page ranks below the report itself
        if it["title"].endswith(tuple(f"({g.title()})" for g in _GENERIC_TITLES)):
            it["score"] = round(it["score"] * 0.6, 3)
    ranked.sort(key=lambda x: (x["score"], x.get("date") or ""), reverse=True)
    return ranked


async def search_substack(cfg: dict[str, Any], query: str, qtok: list[str], limit: int) -> list[dict[str, Any]]:
    base = cfg["base"].rstrip("/")
    data = await http.get_json(f"{base}/api/v1/archive", params={"search": query, "limit": min(limit, 20),
                                                                 "sort": "new"},
                               cache_ttl=3600, service=f"{_domain(base)} Substack search", retries=1)
    posts = data.get("posts", []) if isinstance(data, dict) else data if isinstance(data, list) else []
    items = [{
        "title": p.get("title"),
        "url": p.get("canonical_url") or f"{base}/p/{p.get('slug')}",
        "date": (p.get("post_date") or "")[:10] or None,
        "type": p.get("type") or "post",
        "snippet": (p.get("subtitle") or p.get("description") or "")[:240],
    } for p in posts]
    return rank(items, qtok, keep_unmatched=True, base=0.2)


async def _sitemap_pages(cfg: dict[str, Any]) -> list[dict[str, str]]:
    url = cfg["url"]
    xml = await _polite_get(url, 86400, f"{_domain(url)} sitemap")
    pages, children = parse_sitemap(xml)
    flt = cfg.get("filter")
    if flt:
        children = [c for c in children if flt in c]
    children = children[: cfg.get("max_children", 8)]
    if children:
        subs = await asyncio.gather(*[_polite_get(c, 86400, f"{_domain(c)} sitemap") for c in children],
                                    return_exceptions=True)
        for s in subs:
            if isinstance(s, str):
                pages.extend(parse_sitemap(s)[0])
    for p in pages:
        p["url"] = rewrite_host(p["url"], cfg.get("host_rewrite"))
    if cfg.get("path"):  # keep only pages under this path, e.g. "/data/polling"
        pages = [p for p in pages if cfg["path"] in urlparse(p["url"]).path]
    return pages


async def search_sitemap(cfg: dict[str, Any], query: str, qtok: list[str], limit: int) -> list[dict[str, Any]]:
    pages = await _sitemap_pages(cfg)
    slugs = [slug_text(p["url"]) for p in pages]
    items = [{"title": s, "url": p["url"], "date": p["lastmod"] or date_from_url(p["url"]),
              "type": "pdf" if p["url"].lower().endswith(".pdf") else "page"}
             for p, s in zip(pages, slugs) if s]  # no slug = the home page: nothing to match on
    return rank(items, qtok, keep_unmatched=False, min_score=MIN_SCORE)


async def search_listing(cfg: dict[str, Any], query: str, qtok: list[str], limit: int) -> list[dict[str, Any]]:
    url = cfg["url"]
    page = await _polite_get(url, 21600, f"{_domain(url)} listing")
    links = extract_links(page, url)
    items = [{"title": l["text"], "url": l["url"], "date": date_from_url(l["url"]),
              "type": "pdf" if l["url"].lower().split("?")[0].endswith(".pdf") else "link"} for l in links]
    return rank(items, qtok, keep_unmatched=False, min_score=MIN_SCORE)


async def search_rss(cfg: dict[str, Any], query: str, qtok: list[str], limit: int) -> list[dict[str, Any]]:
    from dracones_mcp.tools.forums import _fetch_feed

    since = datetime.now(UTC) - timedelta(days=cfg.get("days", 3650))
    rows = await _fetch_feed({"id": cfg["url"], "name": cfg["url"], "rss": cfg["url"]}, since, None)
    if rows and "error" in rows[0]:
        raise http.UpstreamError(rows[0]["error"])
    items = [{"title": r["title"], "url": r["url"], "date": (r.get("published") or "")[:10] or None,
              "type": "post", "snippet": (r.get("summary") or "")[:240]} for r in rows]
    return rank(items, qtok, keep_unmatched=False, min_score=MIN_SCORE)


ADAPTERS = {
    "wordpress": search_wordpress,
    "substack": search_substack,
    "sitemap": search_sitemap,
    "listing": search_listing,
    "rss": search_rss,
}


# ---------------------------------------------------------------- registry
def searchable_sources() -> list[dict[str, Any]]:
    from dracones_mcp.tools.core_tools import load_sources

    return [s for s in load_sources() if s.get("search")]


def search_specs(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize an entry's `search:` block to a list of {method, ...} with defaults."""
    raw = entry.get("search") or []
    specs = raw if isinstance(raw, list) else [raw]
    out = []
    for s in specs:
        s = dict(s)
        m = s.get("method")
        if m == "wordpress" or m == "substack":
            s.setdefault("base", _origin(entry["url"]))
        elif m == "sitemap":
            s.setdefault("url", f"{_origin(entry['url'])}/sitemap.xml")
        elif m == "listing":
            s.setdefault("url", entry["url"])
        out.append(s)
    return out


def web_search_domains(entry: dict[str, Any]) -> list[str]:
    doms = [_domain(entry["url"])]
    for s in search_specs(entry):
        for k in ("base", "url"):
            if s.get(k):
                d = _domain(s[k])
                if d not in doms:
                    doms.append(d)
    return doms[:3]


async def _search_one(entry: dict[str, Any], query: str, qtok: list[str], limit: int,
                      since: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    specs = [s for s in search_specs(entry) if s.get("method") in ADAPTERS]
    status: dict[str, Any] = {"methods": [s["method"] for s in specs]}
    if not specs:
        status["note"] = "no search route for this site; use the web-search hints"
        return [], status
    results = await asyncio.gather(*[ADAPTERS[s["method"]](s, query, qtok, limit) for s in specs],
                                   return_exceptions=True)
    items: dict[str, dict[str, Any]] = {}
    errors = []
    for spec, res in zip(specs, results):
        if isinstance(res, BaseException):
            errors.append(f"{spec['method']}: {str(res)[:240]}")
            continue
        for it in res:
            key = it["url"].rstrip("/")
            it["source"] = entry["id"]
            it["method"] = spec["method"]
            prev = items.get(key)
            if prev is None or it["score"] > prev["score"]:
                if prev and not it.get("date"):
                    it["date"] = prev.get("date")
                items[key] = it
    rows = list(items.values())
    if since:
        rows = [r for r in rows if not r.get("date") or r["date"] >= since]
    rows.sort(key=lambda x: (x["score"], x.get("date") or ""), reverse=True)
    rows = rows[:limit]
    status["count"] = len(rows)
    if errors:
        status["errors"] = errors
    return rows, status


def _interleave(groups: list[list[dict[str, Any]]], limit: int) -> list[dict[str, Any]]:
    """Best results overall, but no single big site (Gallup, YouGov) crowds out the rest:
    take each source's best first, then fill by score."""
    key = lambda x: (x["score"], x.get("date") or "")
    groups = [g for g in groups if g]
    head = sorted((g[0] for g in groups if g[0]["score"] >= MIN_SCORE), key=key, reverse=True)
    picked = {id(x) for x in head}
    rest = sorted((it for g in groups for it in g if id(it) not in picked), key=key, reverse=True)
    return (head + rest)[:limit]


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS, annotations=RO)
    async def org_search(
        query: Annotated[str, "Keywords, e.g. 'superintelligence poll', 'AI safety index', 'expert survey'"],
        sources: Annotated[
            list[str] | None,
            "Source ids from find_sources, e.g. ['fli', 'aipi', 'pew-ai']. Omit to search every searchable source "
            "(narrowed by kind)",
        ] = None,
        kind: Annotated[
            Literal["polling", "org", "research", "newsletter"] | None,
            "Only search sources of this kind (polling = pollsters and poll trackers)",
        ] = None,
        since: Annotated[str | None, "YYYY-MM-DD. Drop dated results older than this (undated ones are kept)"] = None,
        limit: Annotated[int, "Max results overall (and per source)"] = 20,
    ) -> dict[str, Any]:
        """Search inside AI-safety orgs and pollsters that have no search API of their own:
        AI Policy Institute, Pew, Gallup, YouGov, Ipsos, AP-NORC, Epoch AI polling, Future of
        Life Institute (incl. open letters and the AI Safety Index), Center for AI Safety,
        ControlAI, PauseAI (polls list, quotes), Rethink Priorities, AI Impacts, GovAI, Stanford
        AI Index. Returns page/PDF links ranked by match. Read them with fetch_page (use
        find=... for long PDF toplines). For LessWrong / EA Forum use forum_search.
        Coverage is limited to these sites: follow `search_elsewhere` when results are thin."""
        qtok = tokens(query)
        if not qtok:
            raise ToolError("Give a few keywords.")
        limit = max(1, min(limit, 50))
        pool = searchable_sources()
        if sources:
            wanted = {s.lower() for s in sources}
            pool = [s for s in pool if s["id"] in wanted]
            unknown = wanted - {s["id"] for s in pool}
            if not pool:
                raise ToolError(f"No searchable sources among {sorted(wanted)}. "
                                f"Searchable ids: {', '.join(s['id'] for s in searchable_sources())}")
        else:
            unknown = set()
        if kind:
            pool = [s for s in pool if s.get("kind") == kind]
            if not pool:
                raise ToolError(f"No searchable sources of kind {kind!r}.")
        if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
            raise ToolError("since must be YYYY-MM-DD.")

        outs = await asyncio.gather(*[_search_one(e, query, qtok, limit, since) for e in pool])
        per_source = {e["id"]: st for e, (_, st) in zip(pool, outs)}
        results = _interleave([rows for rows, _ in outs], limit)

        doms = [d for e in pool for d in web_search_domains(e)]
        site_q = [f"site:{d} {query}" for d in doms[:6]]
        thin = len(results) < max(3, math.ceil(limit / 4))
        hints = {
            "web_search": site_q,
            "news": f"news_search(source='googlenews', query='{query} site:{doms[0]}')" if doms else None,
            "forums": f"forum_search(query='{query}', site='both')  # LessWrong + EA Forum write-ups",
            "beyond_registry": (
                "This registry only covers known AI-safety orgs and pollsters. Also try your own web search "
                "(e.g. Morning Consult, Quinnipiac, Marist, Navigator, Data for Progress, Echelon, "
                "Reuters/Ipsos, NBC, Axios/Harris, and UK/EU pollsters) and say where you looked."
            ),
        }
        out: dict[str, Any] = {
            "query": query,
            "count": len(results),
            "results": results,
            "per_source": per_source,
            "search_elsewhere": hints,
            "tip": "Read hits with fetch_page(url); for PDFs add find='<keyword>' to jump to the right page. "
                   "Sitemap 'date' is the page's last-modified date, not always its publication date.",
        }
        if thin:
            out["note"] = "Few results. Rephrase (the sites use their own words) and use search_elsewhere."
        if unknown:
            out["unknown_or_unsearchable_ids"] = sorted(unknown)
        return out
