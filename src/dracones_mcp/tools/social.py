"""`social` toolset: X (via xAI Grok x_search) and TikTok, Instagram, YouTube,
Facebook, Reddit, Threads, Bluesky, LinkedIn and ad libraries (via ScrapeCreators).

Design: ScrapeCreators has around 130 relevant endpoints. Instead of 130 tools
(which would swamp any LLM), we expose one generic caller (`social_fetch`) that also
browses the endpoint catalog when called without an endpoint, and a few high-value normalized tools
(`social_comments`, `creator_snapshot`) that hide per-platform differences.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
import time
from datetime import datetime, timezone
from functools import lru_cache
from importlib import resources
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.config import get_settings
from dracones_mcp.core import http
from dracones_mcp.core.cost import register_cost
from dracones_mcp.core.output import NOISY_KEYS, clip, prune
from dracones_mcp.tools.media import detect_platform

TAGS = {"social"}
RO = {"readOnlyHint": True, "openWorldHint": True}
SC_BASE = "https://api.scrapecreators.com"
SC_USD_PER_CREDIT = 0.002  # rough small-plan list price; only used for the spend guard

# Keys that are pure noise in social payloads (in addition to NOISY_KEYS)
_NOISE_RE = re.compile(
    r"(avatar|cover|thumb|image_versions|profile_pic|pic_url|display_uri|display_url|bit_rate|_addr|cdn|"
    r"sec_uid|tracking|log_pb|geofencing|bold_fields|shield|advance_feature|mutual_|ad_cover|"
    r"platform_sync|cha_list|_url_list|share_info|fan_club|tipjar|music_info|risk_info|interaction_sticker|"
    r"anchor|video_control|status_info|mask|_settings?$|label|badge)",
    re.I,
)


@lru_cache(maxsize=1)
def endpoint_catalog() -> list[dict[str, Any]]:
    raw = (resources.files("dracones_mcp") / "data" / "scrapecreators_endpoints.json").read_text("utf-8")
    return json.loads(raw)


def _endpoint(path: str) -> dict[str, Any] | None:
    return next((e for e in endpoint_catalog() if e["path"] == path), None)


def slim(obj: Any, depth: int = 0, max_depth: int = 6) -> Any:
    """Drop media/tracking noise from social payloads while keeping text, counts, ids, links, cursors."""
    if depth > max_depth:
        return "…"
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in NOISY_KEYS or _NOISE_RE.search(k):
                continue
            sv = slim(v, depth + 1, max_depth)
            # Empty means empty: 0 is data ("0 likes"), and 0 == False in Python.
            if sv is None or sv is False or sv in ("", [], {}):
                continue
            out[k] = sv
        return out
    if isinstance(obj, list):
        return [slim(v, depth + 1, max_depth) for v in obj[:40]] + (
            [f"[… {len(obj) - 40} more]"] if len(obj) > 40 else [])
    if isinstance(obj, str) and len(obj) > 1500:
        return obj[:1500] + "…"
    return obj


async def sc_get(path: str, params: dict[str, Any], ttl: int = 3600) -> Any:
    key = get_settings().scrapecreators_api_key
    if not key:
        raise http.MissingKeyError("SCRAPECREATORS_API_KEY", "ScrapeCreators",
                                   "Get a key at https://scrapecreators.com (100 free credits).")
    params = {k: v for k, v in params.items() if v not in (None, "")}
    data = await http.get_json(f"{SC_BASE}{path}", params=params, headers={"x-api-key": key},
                               cache_ttl=ttl, service="ScrapeCreators", retries=2, timeout=90)
    if isinstance(data, dict) and data.get("success") is False:
        raise http.UpstreamError(f"ScrapeCreators: {data.get('message') or data.get('error') or data}")
    return data


# ---------------------------------------------------------------- comments
COMMENT_ENDPOINTS = {
    "tiktok": ("/v1/tiktok/video/comments", "cursor", "cursor"),
    "instagram": ("/v2/instagram/post/comments", "cursor", "cursor"),
    "youtube": ("/v1/youtube/video/comments", "continuationToken", "continuationToken"),
    "facebook": ("/v1/facebook/post/comments", "cursor", "cursor"),
    "reddit": ("/v1/reddit/post/comments", "cursor", "more.cursor"),
}


def _dig(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _first(obj: dict[str, Any], *paths: str) -> Any:
    for p in paths:
        v = _dig(obj, p)
        if v not in (None, ""):
            return v
    return None


def _iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str) and re.fullmatch(r"\d{10}(\d{3})?", v.strip()):
        v = int(v)
    if isinstance(v, (int, float)) and v > 1e9:
        v = v / 1000 if v > 1e11 else v  # milliseconds
        return datetime.fromtimestamp(v, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    try:  # X: "Wed Oct 10 20:19:24 +0000 2018"
        return datetime.strptime(str(v), "%a %b %d %H:%M:%S %z %Y").astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(v)[:16].replace("T", " ")


def _num(v: Any) -> Any:
    """Counts sometimes arrive as text ("1234")."""
    return int(v) if isinstance(v, str) and v.isdigit() else v


def normalize_comment(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "text": _first(c, "text", "body", "content", "comment_text"),
        "author": _first(c, "user.unique_id", "user.username", "author.name", "author", "user.nickname"),
        "likes": _first(c, "digg_count", "comment_like_count", "reaction_count", "score", "engagement.likes", "likes"),
        "replies": _first(c, "reply_comment_total", "child_comment_count", "reply_count", "engagement.replies"),
        "date": _iso(_first(c, "create_time", "created_at", "publishedTime", "created_utc")),
    }


# ---------------------------------------------------------------- creator snapshot
def _median(xs: list[float]) -> float | None:
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(statistics.median(xs), 1) if xs else None


async def _snapshot(platform: str, handle: str) -> dict[str, Any]:
    h = handle.lstrip("@")
    posts: list[dict[str, Any]] = []
    prof: dict[str, Any] = {}
    popular_only = False
    if platform == "tiktok":
        p = await sc_get("/v1/tiktok/profile", {"handle": h})
        u, s = p.get("user") or {}, p.get("stats") or {}
        prof = {"name": u.get("nickname"), "handle": u.get("uniqueId"), "bio": u.get("signature"),
                "verified": u.get("verified"), "followers": s.get("followerCount"),
                "total_likes": _first(s, "heartCount", "heart"), "posts": s.get("videoCount"),
                "bio_link": (u.get("bioLink") or {}).get("link"),
                "url": f"https://www.tiktok.com/@{u.get('uniqueId') or h}"}
        v = await sc_get("/v3/tiktok/profile/videos", {"handle": h, "trim": "true"})
        for it in (v.get("aweme_list") or [])[:20]:
            st = it.get("statistics") or {}
            posts.append({"date": _iso(it.get("create_time")), "text": (it.get("desc") or "")[:200],
                          "views": st.get("play_count"), "likes": st.get("digg_count"),
                          "comments": st.get("comment_count"), "shares": st.get("share_count"),
                          "url": f"https://www.tiktok.com/@{h}/video/{it.get('aweme_id')}"})
    elif platform == "instagram":
        p = await sc_get("/v1/instagram/profile", {"handle": h, "trim": "true"})
        u = _dig(p, "data.user") or {}
        prof = {"name": u.get("full_name"), "handle": u.get("username"),
                "bio": u.get("biography") or _dig(u, "biography_with_entities.raw_text"),
                "verified": u.get("is_verified"), "followers": _dig(u, "edge_followed_by.count"),
                "posts": _dig(u, "edge_owner_to_timeline_media.count"), "category": u.get("category_name"),
                "url": f"https://www.instagram.com/{h}/"}
        v = await sc_get("/v2/instagram/user/posts", {"handle": h, "trim": "true"})
        for it in (v.get("items") or [])[:20]:
            posts.append({"date": _iso(it.get("taken_at")), "text": ((it.get("caption") or {}).get("text") or "")[:200],
                          "views": _first(it, "play_count", "ig_play_count"), "likes": it.get("like_count"),
                          "comments": it.get("comment_count"),
                          "url": f"https://www.instagram.com/p/{it.get('code')}/" if it.get("code") else None})
    elif platform == "youtube":
        p = await sc_get("/v1/youtube/channel", {"handle": h})
        prof = {"name": p.get("name"), "handle": h, "bio": (p.get("description") or "")[:500],
                "followers": p.get("subscriberCount"), "videos": p.get("videoCountText"),
                "total_views": p.get("viewCountText"), "joined": p.get("joinedDateText"),
                "country": p.get("country"), "url": f"https://www.youtube.com/@{h}"}
        v = await sc_get("/v1/youtube/channel-videos", {"handle": h, "sort": "latest"})
        for it in (v.get("videos") or [])[:20]:
            posts.append({"date": _iso(it.get("publishedTime")), "text": it.get("title"),
                          "views": it.get("viewCountInt"), "url": it.get("url")})
    elif platform == "twitter":
        p = await sc_get("/v1/twitter/profile", {"handle": h})
        lg = p.get("legacy") or {}
        prof = {"name": lg.get("name"), "handle": lg.get("screen_name"), "bio": lg.get("description"),
                "followers": lg.get("followers_count"), "posts": lg.get("statuses_count"),
                "verified": p.get("is_blue_verified"), "url": f"https://x.com/{h}"}
        # This endpoint returns about 100 of the account's most popular posts, in no time order.
        popular_only = True
        v = await sc_get("/v1/twitter/user-tweets", {"handle": h, "trim": "true"})
        for it in v.get("tweets") or []:
            l2 = it.get("legacy") or {}
            posts.append({"date": _iso(l2.get("created_at")), "text": (l2.get("full_text") or "")[:200],
                          "views": _num(_dig(it, "views.count")), "likes": l2.get("favorite_count"),
                          "comments": l2.get("reply_count"), "shares": l2.get("retweet_count"),
                          "url": f"https://x.com/{h}/status/{l2.get('id_str') or it.get('rest_id')}"})
    else:
        raise ToolError("creator_snapshot supports tiktok, instagram, youtube, twitter.")

    followers = prof.get("followers")
    likes = [p_["likes"] for p_ in posts if isinstance(p_.get("likes"), (int, float))]
    comments = [p_["comments"] for p_ in posts if isinstance(p_.get("comments"), (int, float))]
    views = [p_["views"] for p_ in posts if isinstance(p_.get("views"), (int, float))]
    # per-post engagement (likes + comments) for posts that report likes
    med_eng = _median([p_["likes"] + (p_.get("comments") or 0) for p_ in posts
                       if isinstance(p_.get("likes"), (int, float))])
    dates = sorted([p_["date"] for p_ in posts if re.match(r"20\d\d-\d\d-\d\d", p_.get("date") or "")], reverse=True)
    metrics = {
        ("popular_posts_analyzed" if popular_only else "recent_posts_analyzed"): len(posts),
        "median_views": _median(views),
        "median_likes": _median(likes),
        "median_comments": _median(comments),
        "engagement_rate_by_followers_pct": round(100 * med_eng / followers, 2)
        if med_eng is not None and isinstance(followers, (int, float)) and followers else None,
        ("last_post_seen" if popular_only else "last_post"): dates[0] if dates else None,
        "oldest_in_sample": dates[-1] if dates else None,
    }
    if not popular_only:
        return {"platform": platform, "profile": prof, "metrics": metrics, "recent_posts": posts[:12]}
    posts.sort(key=lambda p_: p_.get("date") or "", reverse=True)
    return {"platform": platform, "profile": prof, "metrics": metrics, "popular_posts": posts[:12],
            "note": ("X only gives this account's most popular posts, not its latest. So it may have posted after "
                     "last_post_seen, and the medians and engagement rate are higher than for a typical post. Don't call the "
                     f"account inactive or compare these numbers with other platforms. For recent activity: x_search("
                     f"request='latest posts', only_handles=['{h}'], from_date=…).")}


# ---------------------------------------------------------------- x_search
X_INSTRUCTIONS = """You are a social-listening research assistant. Use X search to answer the request.
Rules:
- Only report posts you actually fetched. For each, give: URL, @handle, date, a verbatim excerpt
  (<= 280 chars), and engagement numbers (likes/reposts/replies/views) if visible.
- Group findings by theme. Note who drove the conversation (accounts with large reach).
- If evidence is thin, say so. Never invent posts, numbers or handles.
End with a one-paragraph summary."""


X_TTL = 6 * 3600  # a repeated question the same day gets the same answer, at once and free
X_TTL_PAST = 7 * 86400  # the window is closed: the posts won't change much


def _x_body(args: dict[str, Any]) -> dict[str, Any]:
    """The request to xAI. Normalized, so the same question in other clothes hits the cache."""
    tool: dict[str, Any] = {"type": "x_search"}
    for k in ("from_date", "to_date"):
        if args.get(k):
            tool[k] = args[k]
    handles = lambda k: sorted({h.strip().lstrip("@").lower() for h in args.get(k) or [] if h.strip()})[:20]  # noqa: E731
    if handles("only_handles"):
        tool["allowed_x_handles"] = handles("only_handles")
    elif handles("exclude_handles"):
        tool["excluded_x_handles"] = handles("exclude_handles")
    for k in ("enable_image_understanding", "enable_video_understanding"):
        if args.get(k):
            tool[k] = True
    return {"model": get_settings().xai_model, "instructions": X_INSTRUCTIONS,
            "input": [{"role": "user", "content": re.sub(r"\s+", " ", str(args.get("request") or "")).strip()}],
            "tools": [tool]}


def _x_key(body: dict[str, Any]) -> str:
    body = {**body, "input": body["input"][0]["content"].lower().rstrip(".?! ")}
    return "xsearch1:" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _x_cost(args: dict[str, Any]) -> float:
    if not args.get("fresh") and http.cache.get(_x_key(_x_body(args))) is not None:
        return 0.0
    # tokens (~$0.02-0.05) + $5 per 1k posts fetched (~10-30 posts typical)
    return 0.12 if args.get("enable_video_understanding") else 0.08


register_cost("x_search", _x_cost)
register_cost("social_fetch", lambda a: 0.0 if not a.get("endpoint") else
              SC_USD_PER_CREDIT * (15 if "instagram" in str(a["endpoint"]) else 1))
register_cost("social_comments", lambda a: SC_USD_PER_CREDIT * 15 * max(1, int(a.get("max_comments", 100)) // 20))
register_cost("creator_snapshot", SC_USD_PER_CREDIT * 2 * 15)


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS, annotations=RO)
    async def x_search(
        request: Annotated[str, "What to find on X, e.g. 'most-engaged posts about the RAISE Act this week and who drove them'"],
        from_date: Annotated[str | None, "YYYY-MM-DD (inclusive)"] = None,
        to_date: Annotated[str | None, "YYYY-MM-DD (exclusive)"] = None,
        only_handles: Annotated[list[str] | None, "Only posts from these handles (max 20, no @)"] = None,
        exclude_handles: Annotated[list[str] | None, "Ignore these handles (max 20)"] = None,
        enable_image_understanding: bool = False,
        enable_video_understanding: bool = False,
        fresh: Annotated[bool, "Search again even if this question was answered in the last hours"] = False,
    ) -> dict[str, Any]:
        """Search X/Twitter with xAI's Grok (keyword, semantic, user and thread search).
        Returns Grok's findings plus the post URLs it cited. The findings are
        model-written, so check key posts with social_fetch('/v1/twitter/tweet', ...)
        before quoting numbers. Slow (1-3 minutes): ask for everything you need in one request
        rather than several. Repeating a question within 6 hours is instant and free (`cached`).
        Paid: about $0.05–0.15 per call."""
        s = get_settings()
        if not s.xai_api_key:
            raise http.MissingKeyError("XAI_API_KEY", "xAI (Grok x_search)", "Get one at https://console.x.ai.")
        body = _x_body({
            "request": request, "from_date": from_date, "to_date": to_date, "only_handles": only_handles,
            "exclude_handles": exclude_handles, "enable_image_understanding": enable_image_understanding,
            "enable_video_understanding": enable_video_understanding})
        key = _x_key(body)
        hit = None if fresh else http.cache.get(key)
        if hit is not None:
            mins = round((time.time() - hit["at"]) / 60)
            return {**hit["result"], "cached": f"{mins} min old answer to the same question; fresh=true searches again"}

        async def ask() -> dict[str, Any]:
            data = await http.request(
                "POST", "https://api.x.ai/v1/responses", json_body=body, service="xAI", timeout=240, retries=1,
                headers={"Authorization": f"Bearer {s.xai_api_key}"}, retry_timeouts=False,
            )
            result = _x_result(data)
            if result["findings_model_generated"]:  # an empty answer isn't worth remembering
                past = to_date and to_date <= time.strftime("%Y-%m-%d", time.gmtime())
                http.cache.set(key, {"at": time.time(), "result": result}, X_TTL_PAST if past else X_TTL)
            return result

        return await http.single_flight(key, ask)

    def _x_result(data: dict[str, Any]) -> dict[str, Any]:
        text_parts, citations = [], []
        for item in data.get("output") or []:
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for c in content:
                if isinstance(c, dict) and c.get("type") in ("output_text", "text"):
                    text_parts.append(c.get("text", ""))
                    for a in c.get("annotations") or []:
                        if a.get("url"):
                            citations.append({"url": a["url"], "title": a.get("title")})
        for u in data.get("citations") or []:
            url = u if isinstance(u, str) else u.get("url")
            if url and all(c["url"] != url for c in citations):
                citations.append({"url": url})
        usage = data.get("usage") or {}
        return {
            "findings_model_generated": "\n".join(text_parts).strip(),
            "cited_posts": citations[:100],
            "usage": {k: usage.get(k) for k in ("input_tokens", "output_tokens", "server_side_tool_usage_details")
                      if usage.get(k) is not None},
            "model": data.get("model", get_settings().xai_model),
        }

    def _catalog(platform: str | None, search: str | None) -> dict[str, Any]:
        cat = endpoint_catalog()
        if not platform and not search:
            counts: dict[str, int] = {}
            for e in cat:
                counts[e["platform"]] = counts.get(e["platform"], 0) + 1
            return {"platforms": counts,
                    "tip": "Call social_fetch(platform=...) to see that platform's endpoints and params."}
        rows = [e for e in cat if (not platform or e["platform"] == platform.lower())]
        if search:
            words = search.lower().split()
            rows = [e for e in rows if all(w in (e["path"] + e["summary"] + e["desc"]).lower() for w in words)]
        return {"count": len(rows), "endpoints": [
            {"endpoint": e["path"], "what": e["summary"], "desc": e["desc"],
             "params": [p["name"] + ("*" if p["required"] else "") +
                        (f" ({'/'.join(map(str, p['enum']))})" if p.get("enum") else "") for p in e["params"]]}
            for e in rows],
            "next": "social_fetch(endpoint=..., params={...}); * marks required params."}

    @mcp.tool(tags=TAGS, annotations=RO)
    async def social_fetch(
        endpoint: Annotated[
            str | None,
            "Endpoint path, e.g. '/v1/tiktok/search/keyword'. Omit to browse the free catalog instead",
        ] = None,
        params: Annotated[dict[str, Any] | None, "Query params, e.g. {'query': 'AI safety', 'date_posted': 'this-week'}"] = None,
        platform: Annotated[
            str | None,
            "Catalog only: tiktok, instagram, youtube, facebook, twitter, reddit, threads, bluesky, linkedin, "
            "truthsocial, rumble, telegram, snapchat, google (ads/search), account",
        ] = None,
        search: Annotated[str | None, "Catalog only: words in the endpoint name/description, e.g. 'comments', 'ad'"] = None,
        max_chars: int = 15_000,
        raw: Annotated[bool, "Return the unfiltered payload (large!)"] = False,
    ) -> Any:
        """Social data from ScrapeCreators: TikTok/IG/YouTube/FB/X/Reddit/Threads/Bluesky/
        LinkedIn search, posts, profiles, hashtags, trending feeds, comments, transcripts,
        audience demographics, creator emails, and ad libraries (Meta, Google, LinkedIn,
        TikTok, Reddit).
        - Without `endpoint`: browse the catalog (free). No args lists platforms; then
          platform=... and/or search=... lists endpoints with their params.
        - With `endpoint` + `params`: call it (paid, about $0.002–0.03 per call).
          Media/tracking noise is stripped. Pass the returned cursor back for the next page."""
        if endpoint is None:
            return _catalog(platform, search)
        params = params or {}
        ep = _endpoint(endpoint)
        if ep is None:
            raise ToolError(f"Unknown endpoint {endpoint!r}. Call social_fetch(platform=...) to list valid ones.")
        missing = [p["name"] for p in ep["params"] if p["required"] and p["name"] not in params]
        if missing:
            raise ToolError(f"Missing required params for {endpoint}: {missing}")
        known = {p["name"] for p in ep["params"]}
        unknown = [k for k in params if k not in known]
        if unknown:
            raise ToolError(f"Unknown params {unknown} for {endpoint}. Valid: {sorted(known)}")
        q = dict(params)
        if "trim" in known and "trim" not in q and not raw:
            q["trim"] = "true"
        data = await sc_get(endpoint, q)
        out = data if raw else slim(data)
        if isinstance(out, dict):
            for k in ("credits_remaining",):
                out.pop(k, None)
        return clip(json.dumps(out, ensure_ascii=False, default=str), max_chars)

    @mcp.tool(tags=TAGS, annotations=RO)
    async def social_comments(
        url: Annotated[str, "Post/video URL on TikTok, Instagram, YouTube, Facebook or Reddit"],
        max_comments: Annotated[int, "Stop after this many (pages are ~20 each)"] = 100,
        min_likes: int = 0,
    ) -> dict[str, Any]:
        """All comments on a post, normalized across platforms to
        {text, author, likes, replies, date} and sorted by likes. Feed them to
        survey_label for sentiment/theme coding at scale. Paid: ScrapeCreators credits
        per page. For X threads use x_search."""
        plat = detect_platform(url)
        if plat not in COMMENT_ENDPOINTS:
            raise ToolError(f"Comments supported for {list(COMMENT_ENDPOINTS)}; got {plat or url}.")
        path, cursor_param, cursor_path = COMMENT_ENDPOINTS[plat]
        comments: list[dict[str, Any]] = []
        cursor: Any = None
        pages = 0
        while len(comments) < max_comments and pages < 50:
            params: dict[str, Any] = {"url": url}
            if cursor:
                params[cursor_param] = cursor
            data = await sc_get(path, params, ttl=1800)
            batch = data.get("comments") or []
            comments.extend(normalize_comment(c) for c in batch)
            pages += 1
            cursor = _dig(data, cursor_path)
            more = data.get("has_more", data.get("has_next_page", _dig(data, "more.has_more")))
            if not batch or not cursor or more is False:
                break
        comments = [c for c in comments if c.get("text") and (c.get("likes") or 0) >= min_likes][:max_comments]
        comments.sort(key=lambda c: -(c.get("likes") or 0) if isinstance(c.get("likes"), (int, float)) else 0)
        return {"url": url, "platform": plat, "count": len(comments), "pages_fetched": pages,
                "comments": comments}

    @mcp.tool(tags=TAGS, annotations=RO)
    async def creator_snapshot(
        platform: Literal["tiktok", "instagram", "youtube", "twitter"],
        handle: str,
    ) -> dict[str, Any]:
        """Verify a creator: real follower count, bio/links, recent posts with
        views/likes/comments, median engagement, engagement rate and last-post date
        (is the account active?). Use it to vet influencer candidates. For audience
        demographics see social_fetch('/v1/tiktok/user/audience'); for contact emails
        see '/v1/find-creator-emails'."""
        return prune(await _snapshot(platform, handle), max_list=20)
