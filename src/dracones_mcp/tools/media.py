"""`media` toolset: video search and transcripts (for finding quotes), news
coverage (GDELT, Google News). When a video has no captions, video_transcript
falls back to local Whisper transcription if it's installed (`--extra whisper`).

YouTube transcripts are free (youtube-transcript-api). TikTok, Instagram,
Facebook, X, Reddit, LinkedIn and Rumble transcripts go through ScrapeCreators
(paid, needs SCRAPECREATORS_API_KEY).
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
import tempfile
import time
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs, quote_plus, urlparse

import feedparser
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.core import coverage, http, recency
from dracones_mcp.core.cost import register_cost
from dracones_mcp.core.output import clip, stdout_to_stderr
from dracones_mcp.core.provenance import session_key

TAGS = {"media"}
RO = {"readOnlyHint": True, "openWorldHint": True}

# Platform -> ScrapeCreators transcript endpoint
SC_TRANSCRIPT = {
    "tiktok": "/v1/tiktok/video/transcript",
    "instagram": "/v2/instagram/media/transcript",
    "facebook": "/v1/facebook/post/transcript",
    "twitter": "/v1/twitter/tweet/transcript",
    "reddit": "/v1/reddit/post/transcript",
    "linkedin": "/v1/linkedin/post/transcript",
    "rumble": "/v1/rumble/video/transcript",
}


def detect_platform(url: str) -> str | None:
    host = urlparse(url).netloc.lower()
    for key, plat in (("youtube.com", "youtube"), ("youtu.be", "youtube"), ("tiktok.com", "tiktok"),
                      ("instagram.com", "instagram"), ("facebook.com", "facebook"), ("fb.watch", "facebook"),
                      ("twitter.com", "twitter"), ("x.com", "twitter"), ("reddit.com", "reddit"),
                      ("linkedin.com", "linkedin"), ("rumble.com", "rumble"), ("threads.", "threads"),
                      ("bsky.app", "bluesky"), ("truthsocial.com", "truthsocial")):
        if key in host:
            return plat
    return None


def youtube_id(s: str) -> str | None:
    s = s.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    u = urlparse(s)
    if "youtu.be" in u.netloc:
        return u.path.strip("/")[:11] or None
    if "youtube.com" in u.netloc:
        if u.path == "/watch":
            return (parse_qs(u.query).get("v") or [None])[0]
        m = re.match(r"/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})", u.path)
        if m:
            return m.group(1)
    return None


def _ts(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


async def youtube_segments(video_id: str, languages: list[str] | None = None) -> list[dict[str, Any]]:
    """[{start, duration, text}] for a YouTube video. Cached for a week."""
    langs = languages or ["en", "en-US", "en-GB"]
    key = f"yt-transcript:{video_id}:{','.join(langs)}"
    hit = http.cache.get(key)
    if hit is not None:
        return hit

    def _fetch() -> list[dict[str, Any]]:
        from youtube_transcript_api import YouTubeTranscriptApi

        api = YouTubeTranscriptApi()
        try:
            fetched = api.fetch(video_id, languages=langs)
        except Exception:
            # fall back to any available transcript (incl. auto-generated / other language)
            tl = api.list(video_id)
            tr = next(iter(tl))
            fetched = tr.fetch()
        return [{"start": sn.start, "duration": sn.duration, "text": sn.text} for sn in fetched]

    try:
        segs = await asyncio.to_thread(_fetch)
    except Exception as e:
        raise http.UpstreamError(
            f"No YouTube transcript for {video_id}: {type(e).__name__}: {str(e)[:300]}. "
            "If captions are disabled: with local Whisper installed (`uv sync --extra whisper`), "
            "video_transcript transcribes the audio instead."
        ) from e
    http.cache.set(key, segs, 7 * 86400)
    return segs


def _format_segments(segs: list[dict[str, Any]], video_id: str | None, every_s: float = 30) -> str:
    """Group segments into ~30s paragraphs with [m:ss] markers (compact but citable)."""
    out, buf, block_start = [], [], None
    for s in segs:
        if block_start is None:
            block_start = s["start"]
        buf.append(s["text"].replace("\n", " "))
        if s["start"] - block_start >= every_s:
            out.append(f"[{_ts(block_start)}] {' '.join(buf)}")
            buf, block_start = [], None
    if buf:
        out.append(f"[{_ts(block_start or 0)}] {' '.join(buf)}")
    return "\n".join(out)


def _search_windows(segs: list[dict[str, Any]], query: str, video_id: str | None, window_s: float) -> list[dict[str, Any]]:
    terms = []
    for phrase, word in re.findall(r'"([^"]+)"|(\S+)', query):
        t = (phrase or word).lower().strip()
        if len(t) > 2:
            terms.append(t)
    hits = []
    last_end = -1.0
    for i, s in enumerate(segs):
        # look at this segment plus the next, so phrases split across captions still match
        nxt = segs[i + 1]["text"] if i + 1 < len(segs) else ""
        txt = re.sub(r"\s+", " ", f"{s['text']} {nxt}".lower())
        if any(t in txt for t in terms) and s["start"] > last_end:
            start = max(0.0, s["start"] - window_s / 2)
            end = s["start"] + window_s / 2
            text = " ".join(x["text"].replace("\n", " ") for x in segs if start <= x["start"] <= end)
            hit = {"at": _ts(s["start"]), "text": text}
            if video_id:
                hit["link"] = f"https://www.youtube.com/watch?v={video_id}&t={int(s['start'])}s"
            hits.append(hit)
            last_end = end
    return hits


WHISPER_MODELS = Literal["tiny", "base", "small", "medium"]


def whisper_available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


async def whisper_segments(url: str, model_size: str = "base") -> list[dict[str, Any]]:
    """[{start, duration, text}] from local Whisper (yt-dlp downloads the audio). Slow:
    about real-time/5 on CPU with 'base'. Cached for 30 days."""
    key = f"whisper:{model_size}:{url}"
    hit = http.cache.get(key)
    if hit is not None:
        return hit

    def _run() -> list[dict[str, Any]]:
        import yt_dlp
        from faster_whisper import WhisperModel

        with tempfile.TemporaryDirectory() as tmp, stdout_to_stderr():
            opts = {"format": "bestaudio/best", "outtmpl": f"{tmp}/a.%(ext)s", "quiet": True,
                    "no_warnings": True, "noprogress": True, "logger": _SilentLogger()}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                path = ydl.prepare_filename(info)
            model = WhisperModel(model_size, device="auto", compute_type="int8")
            segments, _ = model.transcribe(path)
            return [{"start": sg.start, "duration": sg.end - sg.start, "text": sg.text.strip()} for sg in segments]

    try:
        segs = await asyncio.to_thread(_run)
    except Exception as e:
        raise http.UpstreamError(f"Local Whisper transcription failed for {url}: {type(e).__name__}: "
                                 f"{str(e)[:300]}") from e
    http.cache.set(key, segs, 30 * 86400)
    return segs


def _transcript_cost(args: dict[str, Any]) -> float:
    plat = detect_platform(str(args.get("url", "")))
    return 0.0 if plat in (None, "youtube") else 0.01


register_cost("video_transcript", _transcript_cost)


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS, annotations=RO)
    async def video_search(
        query: Annotated[str, "e.g. 'Sam Altman interview existential risk'"],
        limit: int = 10,
        sort: Literal["relevance", "date"] = "relevance",
    ) -> dict[str, Any]:
        """Search YouTube (free, via yt-dlp). Returns id, title, channel, duration, views and
        an approximate date (old ones are marked `stale`). Then use video_transcript(url, query=...) to find quotes with
        timestamped links. Interviews and podcasts are where most executive quotes live."""
        prefix = "ytsearchdate" if sort == "date" else "ytsearch"

        def _run() -> dict[str, Any]:
            import yt_dlp

            opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True,
                    "noprogress": True, "logger": _SilentLogger(),
                    "extractor_args": {"youtubetab": {"approximate_date": [""]}}}  # from "2 years ago"
            with stdout_to_stderr(), yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(f"{prefix}{min(limit, 50)}:{query}", download=False) or {}

        info = await asyncio.to_thread(_run)
        vids = []
        for e in info.get("entries") or []:
            vids.append({
                "id": e.get("id"), "title": e.get("title"),
                "url": e.get("url") or f"https://www.youtube.com/watch?v={e.get('id')}",
                "channel": e.get("channel") or e.get("uploader"),
                "duration": _ts(e["duration"]) if e.get("duration") else None,
                "views": e.get("view_count"), "date_approx": (day := _day(e.get("timestamp"))),
                **({"stale": old} if (old := recency.age_text(day)) else {}),
                "description": (e.get("description") or "")[:200] or None,
            })
        return {"query": query, "count": len(vids), "videos": vids, **coverage.reminder(session_key())}

    @mcp.tool(tags=TAGS, annotations=RO)
    async def video_transcript(
        url: Annotated[
            str,
            "YouTube URL/id, a TikTok/Instagram/Facebook/X/Reddit/LinkedIn/Rumble URL, or (with local "
            "Whisper) any audio/video URL yt-dlp can download, e.g. a podcast episode",
        ],
        query: Annotated[
            str | None,
            "Only return passages around these words (use \"quotes\" for phrases). Best for finding quotes in long videos",
        ] = None,
        window_s: Annotated[float, "Seconds of context around each match"] = 60,
        languages: list[str] | None = None,
        max_chars: int = 20_000,
        offset: int = 0,
        whisper_model: Annotated[
            WHISPER_MODELS, "Only used for the local Whisper fallback (no captions); bigger is slower and better"
        ] = "base",
    ) -> dict[str, Any]:
        """Transcript of a video with timestamps. With `query`, returns only the
        matching passages, each with a timestamped link (YouTube). Always run
        verify_quote before presenting text as a verbatim quote. YouTube is free.
        Other platforms use ScrapeCreators (paid). When there are no captions, and for
        podcasts and other audio, it transcribes locally with Whisper if installed
        (free, but slow: minutes for a long episode)."""
        plat = detect_platform(url) or ("youtube" if youtube_id(url) else None)
        whisper = whisper_available()

        def render(segs: list[dict[str, Any]], vid: str | None, video: str, note: str | None = None) -> dict[str, Any]:
            out: dict[str, Any] = {"video": video}
            if query:
                hits = _search_windows(segs, query, vid, window_s)
                out.update(matches=len(hits), passages=hits[:30])
            else:
                text = _format_segments(segs, vid)
                out.update(total_chars=len(text), transcript=clip(text[offset:], max_chars),
                           has_more=offset + max_chars < len(text))
            if note:
                out["note"] = note
            return out

        async def from_whisper(vid: str | None, video: str) -> dict[str, Any]:
            segs = await whisper_segments(url if not vid else video, whisper_model)
            return render(segs, vid, video, note=(
                "No captions: transcribed locally with Whisper. Machine transcription can mishear names "
                "and numbers; check against the audio before quoting."))

        if plat == "youtube":
            vid = youtube_id(url)
            if not vid:
                raise ToolError("Couldn't parse the YouTube video id.")
            video = f"https://www.youtube.com/watch?v={vid}"
            try:
                segs = await youtube_segments(vid, languages)
            except http.UpstreamError:
                if not whisper:
                    raise
                return await from_whisper(vid, video)
            return render(segs, vid, video)

        if plat in SC_TRANSCRIPT:
            from dracones_mcp.tools.social import sc_get

            data = await sc_get(SC_TRANSCRIPT[plat], {"url": url, "language": (languages or [None])[0]})
            text = data.get("transcript") if isinstance(data, dict) else None
            if isinstance(text, list):
                text = "\n".join(str(t.get("text", t)) if isinstance(t, dict) else str(t) for t in text)
            text = _strip_vtt(text or "")
            if not text:
                if whisper:
                    return await from_whisper(None, url)
                return {"video": url, "transcript": None,
                        "note": "No captions available. ScrapeCreators can AI-transcribe for extra credits: "
                                "call social_fetch with the transcript endpoint and use_ai_as_fallback='true'. "
                                "Or install local Whisper (`uv sync --extra whisper`) for a free fallback."}
            if query:
                terms = [t.lower() for t in query.replace('"', " ").split() if len(t) > 2]
                sents = re.split(r"(?<=[.!?])\s+", text)
                matches = [s for s in sents if any(t in s.lower() for t in terms)]
                return {"video": url, "matches": len(matches), "passages": matches[:30]}
            return {"video": url, "total_chars": len(text), "transcript": clip(text[offset:], max_chars)}
        if whisper:
            return await from_whisper(None, url)
        raise ToolError(f"Unsupported platform for transcripts: {url}. Other audio/video (podcasts…) needs "
                        "local Whisper: `uv sync --extra whisper`.")

    @mcp.tool(tags=TAGS, annotations=RO)
    async def news_search(
        query: Annotated[
            str,
            'Words, "exact phrases", OR, -exclude, domain:nytimes.com (or site:). GDELT only: sourcecountry:US, '
            "sourcelang:spanish (English unless you set one of these)",
        ],
        days: Annotated[int, "Look-back window in days (GDELT covers roughly the last 3 months)"] = 7,
        mode: Annotated[
            Literal["articles", "volume_timeline", "tone_timeline"],
            "articles = list of stories; volume_timeline = coverage per day; tone_timeline = average tone per day",
        ] = "articles",
        source: Literal["gdelt", "googlenews"] = "gdelt",
        sort: Literal["relevance", "date"] = "relevance",
        limit: int = 10,
    ) -> dict[str, Any]:
        """News coverage of a topic or event. GDELT (default) monitors global online
        news and also returns coverage-volume and tone timelines, which help answer
        'how big was this story and when did it peak'. Gives headlines and article URLs: read
        them with fetch_page. Google News is the backup and is better on recency, but it has no
        usable article links, so each headline comes with a ready-made `web_search` query: run it
        with your own web search to get the URL. This isn't all news: also search the web yourself."""
        reminder = coverage.reminder(session_key())
        if source == "googlenews":
            return {**await _google_news(query, days, limit), **reminder}
        query = to_gdelt(query)
        if not re.search(r"\bsource(?:lang|country):", query):
            query += " sourcelang:english"

        gmode = {"articles": "ArtList", "volume_timeline": "TimelineVolRaw", "tone_timeline": "TimelineTone"}[mode]
        params = {"query": query, "mode": gmode, "format": "json", "timespan": f"{days}d",
                  "maxrecords": min(limit, 250), "sort": "HybridRel" if sort == "relevance" else "DateDesc"}
        try:
            raw = await http.get_text("https://api.gdeltproject.org/api/v2/doc/doc", params=params,
                                      cache_ttl=900, service="GDELT", timeout=45, retries=1,
                                      min_interval=6.0, retry_wait=8, cooldown=GDELT_COOLDOWN,
                                      limited_marker="Please limit requests", max_wait=GDELT_MAX_WAIT)
            import json

            data = json.loads(raw)
        except http.UnreachableError as e:
            limited = isinstance(e, http.RateLimitedError)
            busy = isinstance(e, http.BusyError)
            why = ("GDELT is rate-limiting this IP" if limited else
                   "GDELT is busy with other searches from this computer" if busy else
                   f"GDELT is unreachable ({str(e)[:150]})")
            if mode == "articles":
                out = await _google_news(query, days, limit)
                out["note"] = f"{why}; fell back to Google News. " + out.get("note", "")
                return {**out, **reminder}
            if limited:
                raise http.UpstreamError(
                    f"{why}. It allows about 1 request per 5 s per IP, counted across every "
                    "program on this machine, and keeps refusing for a while after a burst. "
                    f"Retry in about {max(1, round(e.retry_in / 60))} min. Until then the server "
                    "won't call GDELT, so retrying sooner just repeats this message. "
                    "Timelines are only available from GDELT. For a rough stand-in meanwhile, count "
                    'dated headlines from news_search(source="googlenews") (capped at ~100 items).'
                ) from None
            raise http.UpstreamError(
                f"{why}. " + ("Call again in a few seconds. " if busy else
                              "This is a network or server problem, not a rate limit. Retry later. ")
                + "Timelines are only available from GDELT."
            ) from None
        except ValueError:
            raise http.UpstreamError(f"GDELT: {raw.strip()[:300]}") from None
        if mode == "articles":
            arts = [{"title": a.get("title"), "url": a.get("url"), "domain": a.get("domain"),
                     "date": _gdelt_date(a.get("seendate")), "country": a.get("sourcecountry"),
                     "language": a.get("language")} for a in data.get("articles") or []]
            return {"source": "gdelt", "count": len(arts), "articles": arts, **reminder}
        series = []
        for s in data.get("timeline") or []:
            series.append({"series": s.get("series"),
                           "points": [{"date": _gdelt_date(p.get("date")), "value": p.get("value")}
                                      for p in s.get("data") or []]})
        return {"source": "gdelt", "mode": mode, "timeline": series}


async def _google_news(query: str, days: int, limit: int) -> dict[str, Any]:
    q = quote_plus(f"{to_google(query)} when:{days}d")
    raw = await http.get_text(
        f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en",
        cache_ttl=900, service="Google News",
    )
    feed = feedparser.parse(raw)
    return {"source": "googlenews", "count": min(limit, len(feed.entries)),
            "articles": [_google_news_item(e) for e in feed.entries[:limit]],
            "note": ("Google News gives no usable article links (its redirects open a consent page). To read "
                     "an article, run its `web_search` text with your own web search and fetch_page the URL "
                     "you find. If that finds nothing, drop the quotes and the site: part. Don't cite a headline you "
                     "haven't opened.")}


def _google_news_item(e: Any) -> dict[str, Any]:
    """Headline, outlet and the outlet's site, without the unusable redirect link."""
    src = e.get("source") or {}
    outlet = src.get("title")
    title = e.get("title") or ""
    if outlet and title.endswith(f" - {outlet}"):  # Google appends " - Outlet" to every headline
        title = title[: -len(outlet) - 3]
    site = urlparse(src.get("href") or "").netloc.removeprefix("www.") or None
    published = e.get("published_parsed")
    date = time.strftime("%Y-%m-%d %H:%M", published) if published else e.get("published")
    words = title.replace('"', "").strip()
    return {"title": title, "outlet": outlet, "site": site, "date": date,
            "web_search": f'"{words}"' + (f" site:{site}" if site else f" {outlet}" if outlet else "")}


# After a 429, how long every server process on this machine stops calling GDELT.
# Each call during a penalty seems to extend it, so we fail fast instead of retrying.
GDELT_COOLDOWN = 120.0
GDELT_MAX_WAIT = 30.0  # seconds in our own queue before falling back to Google News


def to_google(q: str) -> str:
    """GDELT query -> Google News query: domain: becomes site:, GDELT-only operators go."""
    q = re.sub(r"\bdomain(?:is)?:", "site:", q)
    q = re.sub(r"-?\b(sourcecountry|sourcelang|theme|tone|toneabs|near\d*|repeat\d*):?(?:\"[^\"]*\"|[\w:<>=.-]+)(?=[\s)]|$)",
               lambda m: "" if re.match(r"-?\w+[:<>]", m.group(0)) else m.group(0), q)
    return re.sub(r"\s+", " ", re.sub(r"\(\s*(?:OR\s*)*\)", "", q)).strip()


def to_gdelt(q: str) -> str:
    """Google-style site: is GDELT's domain:. It takes no www. or path."""
    return re.sub(r"\bsite:(?:https?://)?(?:www\.)?([\w.-]+)[^\s)]*", r"domain:\1", q)


def _day(ts: Any) -> str | None:
    return time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts else None


def _gdelt_date(s: str | None) -> str | None:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return s


def _strip_vtt(text: str) -> str:
    if "WEBVTT" not in text[:20]:
        return text.strip()
    lines = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln == "WEBVTT" or "-->" in ln or ln.isdigit():
            continue
        if not lines or lines[-1] != ln:
            lines.append(ln)
    return " ".join(lines)


class _SilentLogger:
    def debug(self, msg: str) -> None: ...
    def info(self, msg: str) -> None: ...
    def warning(self, msg: str) -> None: ...
    def error(self, msg: str) -> None: ...
