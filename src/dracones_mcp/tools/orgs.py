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

Time: every source has its own limit (`timeout:` in sources.yaml, DEFAULT_TIMEOUT_S
otherwise) and all run in parallel, so one slow site can't hold up the rest. A route that
runs out of time is reported and keeps loading in the background, so its answer is in the
cache for the next call.

Age: results are ranked by match x recency (core/recency.py), and old ones carry `stale`.
"""

from __future__ import annotations

import asyncio
import html
import math
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.core import coverage, http, recency
from dracones_mcp.core.page_parts import find_date
from dracones_mcp.core.provenance import session_key

TAGS = {"aisafety"}
RO = {"readOnlyHint": True, "openWorldHint": True}

METHODS = {"wordpress", "substack", "sitemap", "listing", "rss", "none"}
# For methods that match on titles/URLs only (sitemap, listing, rss): a result must cover at
# least this share of the weighted query, so pages matching only a common word drop out.
MIN_SCORE = 0.5
ROBOTS_AGENT = "dracones-mcp"
DEFAULT_TIMEOUT_S = 10.0
MAX_TIMEOUT_S = 15.0  # no source may hold up the answer longer than this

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


_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH_NAME = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
               r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")


def date_from_url(url: str) -> str | None:
    """/2026/10/08/, /2023/5/10/, /2026/10/, or a slug that says it: "…-december-4-7-2026", "…-nov-2026"."""
    m = re.search(r"/(20\d\d)/(\d{1,2})(?:/(\d{1,2}))?/", url)
    if m and 1 <= int(m[2]) <= 12:
        day = f"-{int(m[3]):02d}" if m[3] and 1 <= int(m[3]) <= 31 else ""
        return f"{m[1]}-{int(m[2]):02d}{day}"
    slug = re.sub(r"[-_/.]+", " ", urlparse(url).path.lower())
    m = re.search(rf"\b{_MONTH_NAME}(?: (\d{{1,2}}))?(?: {_MONTH_NAME})?(?: (\d{{1,2}}))? (20\d\d)\b", slug)
    if not m:
        return None
    last, day = m[3] or m[1], m[4] or m[2]  # "nov 28 dec 1 2026": the day fieldwork ended
    return f"{m[5]}-{_MONTHS.index(last[:3]) + 1:02d}" + (f"-{int(day):02d}" if day and 1 <= int(day) <= 31 else "")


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
    """{text, url, date} for every content link on an index page, nav/footer dropped. The date
    is the one printed next to the link, if there is one."""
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
        if (len(tokens(text)) <= 2 or text.lower().startswith("download")) and slug_text(url):  # "Source", "Download this data", "PDF"
            text = f"{slug_text(url)} ({text})"
        seen.add(url)
        out.append({"text": text[:200], "url": url, "date": _date_beside(a) or ""})
    return out


def _date_beside(a: Any) -> str | None:
    """The date of the list entry a link belongs to: looks outward until the block holds
    links to other pages, whose dates wouldn't be this link's."""
    href = a.attributes.get("href")
    node = a
    for _ in range(4):
        if any(o.attributes.get("href") != href for o in node.css("a[href]")):
            return None
        if (t := node.css_first("time[datetime]")) and (d := find_date(t.attributes.get("datetime") or "")):
            return d
        if d := find_date(node.text(separator=" ")[:600]):
            return d
        node = node.parent
        if node is None or node.tag in ("body", "main", "html"):
            return None
    return None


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
        url = rewrite_host(d.get("url") or "", cfg.get("host_rewrite"))
        title = html.unescape(d.get("title") or "")
        if title.strip().lower() in _GENERIC_TITLES:  # Pew's report sub-pages
            title = f"{slug_text(url)} ({title})"
        items.append({"title": title, "url": url, "date": date_from_url(url), "type": d.get("subtype"),
                      "_self": rewrite_host(((d.get("_links") or {}).get("self") or [{}])[0].get("href") or "",
                                            cfg.get("host_rewrite"))})
    await _add_wordpress_dates(items, _domain(base))
    # WordPress already matched the query (in the body too). Pew's ranking is noise, so
    # 'strict' sites keep only title/slug matches.
    ranked = rank(items, qtok, keep_unmatched=not cfg.get("strict"), base=0.0 if cfg.get("strict") else 0.2)
    for it in ranked:  # a report's methodology/appendix page ranks below the report itself
        if it["title"].endswith(tuple(f"({g.title()})" for g in _GENERIC_TITLES)):
            it["score"] = round(it["score"] * 0.6, 3)
    ranked.sort(key=lambda x: (x["score"], x.get("date") or ""), reverse=True)
    return ranked


async def _add_wordpress_dates(items: list[dict[str, Any]], domain: str) -> None:
    """The search endpoint gives no dates. Ask each collection for the ids it returned."""
    by_coll: dict[str, dict[str, dict[str, Any]]] = {}
    for it in items:
        m = re.fullmatch(r"(https?://.+/wp-json/wp/v2/[\w-]+)/(\d+)", it.pop("_self", ""))
        if m and not it["date"]:
            by_coll.setdefault(m[1], {})[m[2]] = it

    async def one(coll: str, rows: dict[str, dict[str, Any]]) -> None:
        try:
            data = await http.get_json(coll, params={"include": ",".join(rows), "_fields": "id,date", "per_page": 50},
                                       cache_ttl=86400, service=f"{domain} WordPress dates", retries=0, timeout=6)
        except ToolError:
            return  # dates are a bonus
        for d in data if isinstance(data, list) else []:
            if (it := rows.get(str(d.get("id")))) and d.get("date"):
                it["date"] = d["date"][:10]

    await asyncio.gather(*[one(c, r) for c, r in by_coll.items()])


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
        kept = [c for c in children if flt in c]
        if children and not kept:  # the site renamed its sitemaps: say so instead of finding nothing
            raise http.UpstreamError(f"no sitemap named {flt!r} in {url} any more; update sources.yaml")
        children = kept
    children = children[: cfg.get("max_children", 8)]
    if children:
        subs = await asyncio.gather(*[_polite_get(c, 86400, f"{_domain(c)} sitemap") for c in children],
                                    return_exceptions=True)
        for s in subs:
            if isinstance(s, str):
                pages.extend(parse_sitemap(s)[0])
    for p in pages:
        p["url"] = rewrite_host(p["url"], cfg.get("host_rewrite"))
    # Some sites stamp every page with the day the sitemap was rebuilt. That's not a date.
    days = Counter(p["lastmod"] for p in pages if p["lastmod"])
    if days and len(pages) >= 5:
        day, n = days.most_common(1)[0]
        if n > 0.4 * len(pages):
            for p in pages:
                p["lastmod"] = "" if p["lastmod"] == day else p["lastmod"]
    if cfg.get("path"):  # keep only pages under this path, e.g. "/data/polling"
        pages = [p for p in pages if cfg["path"] in urlparse(p["url"]).path]
    return pages


async def search_sitemap(cfg: dict[str, Any], query: str, qtok: list[str], limit: int) -> list[dict[str, Any]]:
    pages = await _sitemap_pages(cfg)
    slugs = [slug_text(p["url"]) for p in pages]
    items = []
    for p, s in zip(pages, slugs):
        if not s:  # the home page: nothing to match on
            continue
        real = date_from_url(p["url"]) or find_date(s)
        items.append({"title": s, "url": p["url"], "date": real or p["lastmod"] or None,
                      "type": "pdf" if p["url"].lower().endswith(".pdf") else "page",
                      **({"date_is": "last modified"} if p["lastmod"] and not real else {})})
    return rank(items, qtok, keep_unmatched=False, min_score=MIN_SCORE)


async def search_listing(cfg: dict[str, Any], query: str, qtok: list[str], limit: int) -> list[dict[str, Any]]:
    url = cfg["url"]
    page = await _polite_get(url, 21600, f"{_domain(url)} listing")
    links = extract_links(page, url)
    items = [{"title": l["text"], "url": l["url"], "date": date_from_url(l["url"]) or l["date"] or None,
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


# Routes that ran out of time. Kept referenced so they finish and fill the cache.
_background: set[asyncio.Task[Any]] = set()


def time_limit(entry: dict[str, Any]) -> float:
    return min(float(entry.get("timeout") or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S)


async def _within(limit: float, tasks: list[asyncio.Task[Any]]) -> list[Any]:
    """Each task's result, its exception, or None if it's still running after `limit` seconds."""
    await asyncio.wait(tasks, timeout=limit)
    out: list[Any] = []
    for t in tasks:
        if not t.done():
            _background.add(t)
            t.add_done_callback(lambda f: (_background.discard(f), f.cancelled() or f.exception()))
            out.append(None)
        else:
            out.append(t.exception() or t.result())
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


def loosen(qtok: list[str]) -> str | None:
    """A wider query for a site with no match: these sites search titles, and a poll release
    about AI regulation is often just called "…on AI". Only for AI questions, our subject."""
    about_ai = any(t == "ai" or t.startswith("superintelligen") for t in qtok)
    return "artificial intelligence" if about_ai and qtok != ["ai"] else None


async def _search_one(entry: dict[str, Any], query: str, qtok: list[str], limit: int,
                      since: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    started = asyncio.get_running_loop().time()
    rows, status = await _search_with(entry, query, qtok, limit, since, time_limit(entry))
    wider = loosen(qtok)
    left = time_limit(entry) - (asyncio.get_running_loop().time() - started)
    if rows or not wider or left < 1 or not status["methods"] or "timed_out" in status or "errors" in status:
        return rows, status
    rows, again = await _search_with(entry, wider, tokens(wider), min(limit, 3), since, left)
    for r in rows:
        r.update(_match=0.0, score=round(r["score"] * 0.5, 3), loose_match=True)
    if rows:
        status["related"] = len(rows)
    return rows, status


async def _search_with(entry: dict[str, Any], query: str, qtok: list[str], limit: int, since: str | None,
                       allowed: float) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    specs = [s for s in search_specs(entry) if s.get("method") in ADAPTERS]
    status: dict[str, Any] = {"methods": [s["method"] for s in specs]}
    if not specs:
        status["note"] = "no search route for this site; use the web-search hints"
        return [], status
    results = await _within(allowed, [asyncio.ensure_future(ADAPTERS[s["method"]](s, query, qtok, limit))
                                      for s in specs])
    items: dict[str, dict[str, Any]] = {}
    errors = []
    for spec, res in zip(specs, results):
        if res is None:
            status["timed_out"] = f"{spec['method']} not finished after {allowed:g} s; still loading in the background"
            continue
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
        rows = [r for r in rows if not r.get("date") or r["date"] >= since[: len(r["date"])]]
    for r in rows:
        r["_match"] = r["score"]
        by_age = recency.weight_modified if r.get("date_is") else recency.weight
        r["score"] = round(r["score"] * by_age(r.get("date")), 3)
        if old := recency.age_text(r.get("date")):
            r["stale"] = old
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
    head = sorted((g[0] for g in groups if g[0].get("_match", g[0]["score"]) >= MIN_SCORE), key=key, reverse=True)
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
        """Search inside about 35 known AI-safety orgs and pollsters. Pollsters: Pew, Gallup, YouGov,
        AP-NORC, Ipsos (incl. ABC/Post and Reuters), Quinnipiac, Marist, Morning Consult, Echelon,
        Navigator, Emerson, Siena, Marquette, Harris, KFF, PRRI, Cygnal, Public First, More in
        Common, Data for Progress, AI Policy Institute, Searchlight and Epoch. Orgs: FLI (open letters, AI Safety Index), CAIS, ControlAI, PauseAI,
        Rethink Priorities, AI Impacts, GovAI, Stanford AI Index.
        THIS IS NOT A WEB SEARCH: it can't see other sites, so also run your own web search (see
        `run_these_too`). Answers within 15 s; slow sites are listed under `unfinished`. Newer
        results rank higher and old ones are marked `stale`. Read hits with fetch_page. For
        LessWrong / EA Forum use forum_search."""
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
        for r in results:
            r.pop("_match", None)
        with_hits = [i for i, st in per_source.items() if st.get("count")]
        unfinished = [i for i, st in per_source.items() if "timed_out" in st]
        failed = {i: st["errors"] for i, st in per_source.items() if st.get("errors")}
        no_route = [i for i, st in per_source.items() if not st.get("methods")]

        doms = [d for e in pool for d in web_search_domains(e)[:1]]
        missed = [_domain(e["url"]) for e in pool if e["id"] in {*unfinished, *failed, *no_route}]
        out: dict[str, Any] = {
            "scope_warning": (
                f"Searched only {len(pool)} known site{'s' if len(pool) != 1 else ''}, mostly by page title. "
                "This is not the web: other pollsters, news polls, universities and anything published elsewhere are "
                "missing. Don't answer from this alone: run the searches in run_these_too as well."),
            "query": query,
            "count": len(results),
            "results": results,
            "run_these_too": {
                "your_web_search": [query, f"{query} poll {recency.today().year}", f"{query} crosstabs OR toplines filetype:pdf",
                                    *[f"site:{d} {query}" for d in (missed or doms)[:4]]],
                "news": f"news_search(query='{query}')",
                "forums": f"forum_search(query='{query}', site='both')",
            },
            "sources_with_hits": with_hits,
            "sources_without_hits": [i for i, st in per_source.items() if st.get("count") == 0 and not st.get("related")
                                     and i not in unfinished and i not in failed],
        }
        if related := [i for i, st in per_source.items() if st.get("related")]:
            out["only_related_hits"] = related
            out["related_note"] = ("Nothing there matched your words, so their results are on AI in general "
                                   "(`loose_match`). A release often covers a topic its title doesn't name: open the ones "
                                   "with a full topline.")
        if unfinished:
            out["unfinished"] = {i: per_source[i]["timed_out"] for i in unfinished}
            out["unfinished_tip"] = f"Results are partial. Call again in ~20 s with sources={unfinished} to get the rest."
        if failed:
            out["failed"] = failed
        if no_route:
            out["not_searchable"] = no_route
        if len(results) < max(3, math.ceil(limit / 4)):
            out["note"] = "Few results. Rephrase (the sites use their own words) and use run_these_too."
        if any("date_is" in r for r in results):
            out["date_note"] = ("date_is 'last modified' isn't the publication date: the page can be years older. "
                                "fetch_page gives the real one as `published`.")
        if unknown:
            out["unknown_or_unsearchable_ids"] = sorted(unknown)
        out.update(coverage.reminder(session_key()))
        return out
