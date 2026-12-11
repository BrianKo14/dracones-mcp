"""`aisafety` toolset: LessWrong, AI Alignment Forum, EA Forum (all ForumMagnum),
plus recent items from curated AI-safety newsletters/blogs (RSS).

LessWrong and AF expose an agent-friendly markdown API (/api/search, /api/post/<id>,
/api/post/<id>/comments, /api/tag/<slug>, /api/latest…) and a GraphQL endpoint for
date-filtered listings. The EA Forum runs the same software, but at times serves a
bot checkpoint. We report it (BlockedError) and never try to get around it.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

import feedparser
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.core import http
from dracones_mcp.core.output import clip

TAGS = {"aisafety"}
RO = {"readOnlyHint": True, "openWorldHint": True}

Site = Literal["lesswrong", "alignmentforum", "eaforum"]
SITES: dict[str, str] = {
    "lesswrong": "https://www.lesswrong.com",
    "alignmentforum": "https://www.alignmentforum.org",
    "eaforum": "https://forum.effectivealtruism.org",
}


def site_key(site_or_host: str) -> str:
    s = site_or_host.lower()
    if s in SITES:
        return s
    if "alignmentforum" in s:
        return "alignmentforum"
    if "effectivealtruism" in s:
        return "eaforum"
    return "lesswrong"


def site_base(site_or_host: str) -> str:
    return SITES[site_key(site_or_host)]


# lesswrong.com and alignmentforum.org are one database behind two front ends. AF's
# post, comment and search endpoints return every LessWrong item (not only AF posts),
# so when lesswrong.com is down (it has stalled TLS handshakes for hours) we read
# through AF. AF's listings (top/new, tags, curated) only show AF posts, so results
# served that way carry a note saying so.
_MIRROR = {"lesswrong": "alignmentforum"}
_DOWN_FOR = 600.0  # after a failure, go straight to the mirror for this long
_down_until: dict[str, float] = {}


async def _with_mirror(site: str, call: Any) -> tuple[Any, bool]:
    """Run call(site); if the site is unreachable and has a mirror, run call(mirror).
    Returns (result, served_by_mirror)."""
    mirror = _MIRROR.get(site)
    if mirror and _down_until.get(site, 0.0) > time.monotonic():
        return await call(mirror), True
    try:
        return await call(site), False
    except http.UnreachableError:
        if not mirror:
            raise
        _down_until[site] = time.monotonic() + _DOWN_FOR
        return await call(mirror), True


def _mirror_note(full: bool) -> str:
    note = ("lesswrong.com was unreachable, so this came from www.alignmentforum.org, "
            "which shares LessWrong's database. Links point to lesswrong.com for citing; "
            "the same path on www.alignmentforum.org works too.")
    if not full:
        note += (" This listing view only includes Alignment Forum posts, a subset of "
                 "LessWrong. Use forum_search for broader coverage until lesswrong.com is back.")
    return note


def _absolutize(md: str, base: str) -> str:
    """Turn the API's relative links into canonical human URLs (good for citing)."""
    md = re.sub(r"\]\(/api/post/([A-Za-z0-9]{17})\)", rf"]({base}/posts/\1)", md)
    md = re.sub(r"\]\(/api/post/([^)\s]+)\)", rf"]({base}/api/post/\1)", md)
    return re.sub(r"\]\(/(?!/)", f"]({base}/", md)


def _post_ref(post: str) -> str:
    """Accept an id, slug, or full URL; return what /api/post/<ref> expects."""
    m = re.search(r"/posts/([A-Za-z0-9]{17})", post)
    if m:
        return m.group(1)
    m = re.search(r"/api/post/([^/?#\s]+)", post)
    if m:
        return m.group(1)
    return post.strip().strip("/")


async def forum_markdown(site: str, path: str, params: dict[str, Any] | None = None, ttl: int = 900) -> str:
    """GET a markdown API path. `site` may be a site key or a hostname."""
    site = site_key(site)
    retries = 1 if site in _MIRROR else 3  # fail over fast when there's somewhere to go

    async def call(s: str) -> str:
        return await http.get_text(f"{SITES[s]}{path}", params=params, cache_ttl=ttl,
                                   service=f"{s} API", retries=retries)

    text, mirrored = await _with_mirror(site, call)
    text = _absolutize(text, SITES[site])
    if mirrored:
        full = path.startswith(("/api/post/", "/api/search"))
        text += f"\n\n---\n_Note: {_mirror_note(full)}_"
    return text


async def forum_graphql(site: str, query: str, ttl: int = 900) -> dict[str, Any]:
    """POST a GraphQL query. If it was served by a mirror, the result has `_mirror_note`."""
    site = site_key(site)
    retries = 1 if site in _MIRROR else 3

    async def call(s: str) -> Any:
        return await http.request("POST", f"{SITES[s]}/graphql", json_body={"query": query},
                                  cache_ttl=ttl, service=f"{s} GraphQL", retries=retries)

    data, mirrored = await _with_mirror(site, call)
    if data.get("errors"):
        raise http.UpstreamError(f"{site} GraphQL error: {data['errors'][0].get('message')}")
    out = data.get("data") or {}
    if mirrored:
        out["_mirror_note"] = _mirror_note(full=False)
    return out


# ---------------------------------------------------------------- RSS feeds
async def _fetch_feed(entry: dict[str, Any], since: datetime, query: str | None) -> list[dict[str, Any]]:
    try:
        raw = await http.get_text(entry["rss"], cache_ttl=1800, service=entry["id"], retries=1)
    except ToolError as e:
        return [{"source": entry["id"], "error": str(e)[:200]}]
    feed = feedparser.parse(raw)
    out = []
    q = [w.lower() for w in (query or "").split() if len(w) > 2]
    for it in feed.entries:
        ts = it.get("published_parsed") or it.get("updated_parsed")
        dt = datetime(*ts[:6], tzinfo=timezone.utc) if ts else None
        if dt and dt < since:
            continue
        summary = re.sub(r"<[^>]+>", " ", it.get("summary", "") or "")
        summary = re.sub(r"\s+", " ", summary).strip()
        hay = f"{it.get('title', '')} {summary}".lower()
        if q and not any(w in hay for w in q):
            continue
        out.append({
            "source": entry["name"],
            "title": it.get("title"),
            "url": it.get("link"),
            "published": dt.isoformat() if dt else None,
            "summary": summary[:400],
        })
    return out


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS, annotations=RO)
    async def forum_search(
        query: str,
        site: Annotated[
            Site | Literal["both"],
            "'both' searches LessWrong and the EA Forum in parallel. AF posts also appear on LessWrong",
        ] = "lesswrong",
        type: Annotated[
            Literal["posts", "comments", "tags", "users", "sequences"] | None,
            "Restrict to one result type; omit for all types",
        ] = "posts",
        limit: Annotated[int, "Results per type (max 20)"] = 10,
        page: Annotated[int, "Zero-based page"] = 0,
    ) -> str:
        """Keyword search on LessWrong, the AI Alignment Forum, or the EA Forum.
        The EA Forum is a separate site and database (forum.effectivealtruism.org), so
        LessWrong results never include it: use site="eaforum" or "both". Results show
        title, author, karma and date, with links. Karma is a rough quality signal.
        Use forum_post to read a result. Use forum_list to get recent or top posts by
        date range."""
        params = {"search": query, "limit": min(max(limit, 1), 20), "page": page}
        if type:
            params["type"] = type
        if site != "both":
            return clip(await forum_markdown(site, "/api/search", params), 12_000)

        async def one(s: str) -> str:
            try:
                return clip(await forum_markdown(s, "/api/search", params), 7_000)
            except ToolError as e:  # e.g. the EA Forum bot checkpoint: keep the other site's results
                return f"(search failed: {e})"

        lw, ea = await asyncio.gather(one("lesswrong"), one("eaforum"))
        return f"# LessWrong (incl. Alignment Forum)\n\n{lw}\n\n# EA Forum\n\n{ea}"

    @mcp.tool(tags=TAGS, annotations=RO)
    async def forum_post(
        post: Annotated[str, "Post URL, 17-char id, or slug"],
        site: Annotated[Site | None, "Inferred from the URL if omitted"] = None,
        include_comments: bool = False,
        comment_sort: Literal["top", "new", "old"] = "top",
        comment_limit: int = 20,
        max_chars: int = 20_000,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read a forum post as markdown (metadata, tags, body), optionally with its
        top comments. Comments are often where the sharpest critiques and
        counter-arguments are."""
        site = site or ("alignmentforum" if "alignmentforum" in post else
                        "eaforum" if "effectivealtruism" in post else "lesswrong")
        ref = _post_ref(post)
        body = await forum_markdown(site, f"/api/post/{ref}", {"compact": 1}, ttl=3600)
        out: dict[str, Any] = {
            "site": site,
            "total_chars": len(body),
            "content": clip(body[offset:], max_chars),
            "has_more": offset + max_chars < len(body),
        }
        if include_comments:
            comments = await forum_markdown(
                site, f"/api/post/{ref}/comments", {"sort": comment_sort, "limit": comment_limit}, ttl=1800
            )
            out["comments"] = clip(comments, 15_000)
        return out

    @mcp.tool(tags=TAGS, annotations=RO)
    async def forum_list(
        site: Site = "lesswrong",
        view: Annotated[
            Literal["top", "new", "curated", "tag"],
            "top/new over a date range, curated picks, or posts under a tag",
        ] = "top",
        after: Annotated[str | None, "YYYY-MM-DD (top/new only)"] = None,
        before: Annotated[str | None, "YYYY-MM-DD (top/new only)"] = None,
        tag: Annotated[str | None, "Tag slug for view='tag', e.g. 'ai-persuasion', 'ai-governance'"] = None,
        min_karma: int | None = None,
        limit: int = 20,
    ) -> Any:
        """List forum posts: most upvoted or newest in a date window (for 'what did
        the community discuss this month'), curated posts, or posts under a tag."""
        if view == "tag":
            if not tag:
                raise ToolError("view='tag' needs tag (slug).")
            return clip(await forum_markdown(site, f"/api/tag/{tag}", ttl=3600), 15_000)
        if view == "curated":
            return clip(await forum_markdown(site, "/api/curated", {"limit": limit}), 12_000)
        terms = [f'view: "{ "top" if view == "top" else "new"}"', f"limit: {min(limit, 100)}"]
        if after:
            terms.append(f'after: "{after}"')
        if before:
            terms.append(f'before: "{before}"')
        if min_karma is not None:
            terms.append(f"karmaThreshold: {int(min_karma)}")
        q = (
            "{ posts(input:{terms:{" + ", ".join(terms) + "}}){ results { _id title pageUrl baseScore "
            "postedAt commentCount user { displayName } tags { name } } } }"
        )
        data = await forum_graphql(site, q)
        rows = (data.get("posts") or {}).get("results") or []
        note = {"note": data["_mirror_note"]} if "_mirror_note" in data else {}
        return {"site": site, **note, "count": len(rows), "posts": [
            {"title": r["title"], "url": r.get("pageUrl"), "karma": r.get("baseScore"),
             "date": (r.get("postedAt") or "")[:10], "comments": r.get("commentCount"),
             "author": (r.get("user") or {}).get("displayName"),
             "tags": [t["name"] for t in (r.get("tags") or [])][:6]}
            for r in rows
        ]}

    @mcp.tool(tags=TAGS, annotations=RO)
    async def feeds_recent(
        sources: Annotated[
            list[str] | None,
            "Source ids from find_sources (those with rss). Omit for all curated AI-safety/AI-policy feeds",
        ] = None,
        days: int = 14,
        query: Annotated[str | None, "Only keep items whose title/summary contains any of these words"] = None,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Latest posts from curated AI-safety/AI-policy newsletters and blogs
        (AI Safety Newsletter, Transformer, Import AI, Zvi, Obsolete, Epoch, ControlAI,
        Techmeme…). Good for 'what happened recently' and finding fresh framings."""
        from dracones_mcp.tools.core_tools import load_sources

        feeds = [s for s in load_sources() if s.get("rss")]
        if sources:
            wanted = {s.lower() for s in sources}
            feeds = [f for f in feeds if f["id"] in wanted]
            if not feeds:
                raise ToolError("None of those ids has an RSS feed. Use find_sources to see ids.")
        since = datetime.now(timezone.utc) - timedelta(days=days)
        results = await asyncio.gather(*[_fetch_feed(f, since, query) for f in feeds])
        items = [i for r in results for i in r if "error" not in i]
        errors = [i for r in results for i in r if "error" in i]
        items.sort(key=lambda x: x.get("published") or "", reverse=True)
        return {"count": len(items), "items": items[:limit], "feed_errors": errors}
