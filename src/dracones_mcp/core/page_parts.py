"""What a web page holds besides its text: charts and images, links to the primary
documents behind it, and its publication date. Used by output.read_html."""

from __future__ import annotations

import html as html_lib
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

MAX_CHARTS = 40
MAX_LEADS = 10

# ---------------------------------------------------------------- visuals
_CHART_HOSTS = ("datawrapper.dwcdn.net", "flo.uri.sh", "flourish.studio", "infogram.com", "tableau.com", "tableausoftware",
                "powerbi.com", "plotly.com", "plot.ly", "observablehq.com", "ourworldindata.org", "everviz.com",
                "highcharts.com", "chartblocks", "piktochart.com", "visme.co", "venngage.com", "looker", "geckoboard")
_VIDEO_HOSTS = ("youtube.com", "youtube-nocookie.com", "youtu.be", "vimeo.com", "wistia", "brightcove", "jwplayer")
_JUNK_FRAME = re.compile(r"googletagmanager|doubleclick|/ns\.html|recaptcha|facebook\.com/(?:tr|plugins)|"
                         r"platform\.twitter|adservice|consent|newsletter|subscribe|signup|hsforms|mailchimp", re.I)
_CHART_WORDS = re.compile(r"\b(charts?|graphs?|figures?|plots?|polls?|surveys?|crosstabs?|toplines?|infographics?|"
                          r"trends?|percent(?:age)?|share of|respondents|voters|adults|majorit(?:y|ies)|americans|"
                          r"line graph|bars?|histogram|diagram)\b|\d\s?%", re.I)
_DECOR = re.compile(r"logo|icon|avatar|headshot|portrait|author|byline|sprite|pixel|badge|emoji|gravatar|"
                    r"spacer|placeholder|banner|advert|social|share-|button|arrow", re.I)
_TEASER_BOX = re.compile(r"teaser|list[-_]item|related|recirc|promo|(?:^|[\s_-])card(?:$|\s)", re.I)
_PHOTO = re.compile(r"getty|shutterstock|istock|unsplash|pexels|adobe-?stock|photo|hero|\.jpe?g", re.I)
_SPACE = re.compile(r"\s+")


def _clean(s: str | None, n: int = 200) -> str:
    s = _SPACE.sub(" ", html_lib.unescape(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _host(url: str) -> str:
    return urlparse(url).netloc.lower()


def _int(v: str | None) -> int | None:
    m = re.match(r"\s*(\d+)", v or "")
    return int(m.group(1)) if m else None


def expand_script_charts(tree: Any) -> None:
    """Some embeds are a script plus an empty div. Turn them into iframes so mark_visuals
    sees them (called before scripts are dropped)."""
    seen = {m for f in tree.css("iframe[src]") for m in re.findall(r"datawrapper\.dwcdn\.net/(\w{5})", f.attributes.get("src") or "")}
    for s in tree.css("script"):
        src = s.attributes.get("src") or s.attributes.get("data-src") or ""
        m = re.search(r"datawrapper\.dwcdn\.net/(\w{5})(/\d+)?/embed", src)
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            s.replace_with(_iframe(tree, f"https://datawrapper.dwcdn.net/{m.group(1)}{m.group(2) or ''}/"))
    for d in tree.css("div.flourish-embed[data-src]"):
        d.replace_with(_iframe(tree, f"https://flo.uri.sh/{(d.attributes.get('data-src') or '').strip('/')}/embed"))
    for d in tree.css("div.infogram-embed[data-id]"):
        d.replace_with(_iframe(tree, f"https://infogram.com/{d.attributes.get('data-id')}"))


def _iframe(tree: Any, src: str) -> Any:
    node = tree.create_node("iframe")
    node.attrs["src"] = src
    return node


def _caption(node: Any) -> str:
    """The figure caption around a node, if any."""
    p = node.parent
    for _ in range(4):
        if p is None:
            return ""
        if p.tag == "figure":
            cap = p.css_first("figcaption")
            return _clean(cap.text(separator=" ")) if cap else ""
        p = p.parent
    return ""


def _is_teaser(node: Any, base_url: str) -> bool:
    """A picture that links to another page belongs to that page ("Latest polls"), not to this one.
    Charts often link too, but to their own full-size image or detail page (Pew)."""
    if re.search(r"\b(charts?|graphs?|histogram|table) (?:showing|of|that|with)\b", node.attributes.get("alt") or "", re.I):
        return False
    stem = re.sub(r"\W|_", "", unquote(urlparse(node.attributes.get("src") or "").path.rsplit("/", 1)[-1]).rsplit(".", 1)[0]).lower()

    def elsewhere(a: Any) -> bool:
        url = urljoin(base_url, a.attributes.get("href") or "").split("#")[0]
        last = re.sub(r"\W|_", "", urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]).lower()
        if len(stem) > 5 and (stem in last or (len(last) > 5 and last in stem)):
            return False  # named after the picture: its own page
        return (url.startswith("http") and url.rstrip("/") != base_url.split("#")[0].rstrip("/")
                and not re.search(r"\.(png|jpe?g|webp|gif|svg|avif|pdf|csv|xlsx?)$", urlparse(url).path, re.I)
                and not any(h in _host(url) for h in _CHART_HOSTS))

    p = node.parent
    for _ in range(4):
        if p is None or p.tag in ("article", "main", "body"):
            return False
        if p.tag == "a":
            return elsewhere(p)
        if _TEASER_BOX.search(p.attributes.get("class") or ""):  # the headline next to the picture has the link
            if any(elsewhere(a) for a in p.css("a[href]")):
                return True
        p = p.parent
    return False


def _in_figure(node: Any) -> bool:
    p = node.parent
    for _ in range(4):
        if p is None:
            return False
        if p.tag == "figure":
            return True
        p = p.parent
    return False


def _describe(node: Any, base_url: str, title: str = "", numbers: bool = False) -> dict[str, Any] | None:
    """{kind: chart|image|video|embed, label, url, text?} for a visual node, or None if it's decoration."""
    a = node.attributes
    label = _clean(a.get("title") or a.get("aria-label") or a.get("alt") or "") or ""
    cap = _caption(node)
    if cap and cap.lower() not in label.lower():
        label = _clean(f"{label} — {cap}" if label else cap, 260)

    if node.tag == "iframe":
        src = a.get("src") or a.get("data-src") or a.get("data-lazy-src") or ""
        url = urljoin(base_url, src) if src else ""
        if not url.startswith("http") or _JUNK_FRAME.search(url) or (_int(a.get("width")) or 99) < 20:
            return None
        if _DOC_EXT.search(urlparse(url).path):
            return None  # an embedded PDF: primary_documents lists it
        host = _host(url)
        kind = ("chart" if any(h in host for h in _CHART_HOSTS) else
                "video" if any(h in host for h in _VIDEO_HOSTS) else "embed")
        return {"kind": kind, "label": label, "url": url}

    if node.tag == "canvas":
        return {"kind": "chart", "label": label, "url": base_url}

    if node.tag == "svg":
        texts = [_clean(t.text(), 60) for t in node.css("text")]
        texts = [t for t in texts if t]
        if len(texts) < 3 and not (a.get("role") == "img" and _CHART_WORDS.search(label)):
            return None  # icons and logos
        return {"kind": "chart", "label": label, "url": base_url, "text": _clean(" | ".join(texts), 600)}

    # img
    src = a.get("src") or ""
    if not src or src.startswith("data:"):
        src = a.get("data-src") or a.get("data-lazy-src") or a.get("data-original") or ""
    if not src and a.get("srcset"):
        src = (a.get("srcset") or "").split()[0]
    if not src or src.startswith("data:"):
        return None
    w, h = _int(a.get("width")), _int(a.get("height"))
    if (w is not None and w < 200) or (h is not None and h < 120):
        return None
    if "datawrapper.dwcdn.net" in src:
        return None  # the no-script copy of a chart that is already listed
    name = unquote(urlparse(src).path.rsplit("/", 1)[-1])
    if not label and len(re.findall(r"[A-Za-z]{3,}", name)) >= 5:  # "Most-Americans-Are-Not-Hearing-Much…jpg"
        label = _clean(re.sub(r"[-_]+", " ", name.rsplit(".", 1)[0]))
    if _is_teaser(node, base_url):
        return None
    # Alt text that only repeats the headline ("Americans oppose…") describes the article, not the picture.
    headline = bool(label and title) and label.lower() in title.lower()
    chart = bool((_CHART_WORDS.search(label) and not headline) or re.search(r"chart|graph|figure|(?<![a-z])fig[-_ ]?\d|poll|survey|topline|crosstab",
                                                         name, re.I))
    if not chart and (_DECOR.search(" ".join((a.get("class") or "", name, a.get("alt") or "")))
                      or name.lower().endswith((".svg", ".gif", ".ico"))):
        return None
    # A poll write-up whose charts are PNGs without a description (Ipsos, IFS): they hold the numbers.
    if not chart and numbers and (not label or headline) and not _PHOTO.search(f"{name} {src}"):
        return {"kind": "chart", "label": "no description; probably a chart", "url": urljoin(base_url, src)}
    return {"kind": "chart" if chart else "image", "label": label, "url": urljoin(base_url, src)}


def mark_visuals(main: Any, base_url: str, title: str = "") -> list[dict[str, Any]]:
    """Replace charts, videos and embeds in the page body with a marker that survives the
    markdown conversion, and list them. Plain photos are only listed."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    n = 0
    numbers = len(re.findall(r"\d\s?%|\bpercent\b", main.text(separator=" "))) >= 3
    for node in main.css("iframe, svg, canvas, img"):
        v = _describe(node, base_url, title, numbers)
        if v is None:
            continue
        key = v["url"] if node.tag in ("iframe", "img") else f"{node.tag}:{v.get('text')}:{v['label']}:{n}"
        if key in seen:
            continue
        seen.add(key)
        if v["kind"] == "image":
            # No description, sitting in the article body: it may well be a chart.
            if not v["label"]:
                v["label"] = "no description; may be a chart" if _in_figure(node) else "no description"
            out.append(v)
            continue
        n += 1
        if n > MAX_CHARTS:
            break
        v = {"n": n, **v}
        out.append(v)
        text = f"[{v['kind'].upper()} {n} not shown" + (f": {v['label']}" if v["label"] else "")
        text += (f"; its labels: {v['text']}" if v.get("text") else "") + "]"
        node.replace_with(f" {text} ")
    return out


def svg_labels(svg: str) -> str:
    """The words and numbers drawn in an SVG chart."""
    texts = [_clean(re.sub(r"<[^>]+>", " ", t), 120) for t in re.findall(r"<text\b[^>]*>(.*?)</text>", svg, re.S | re.I)]
    return _clean(" | ".join(t for t in texts if t), 5000)


def scripted_charts(raw_html: str, known: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Datawrapper charts that only exist in the page's script data (YouGov does this):
    we know their title and address but not where they sit in the text."""
    have = {i[0] for v in known if (i := datawrapper_id(v["url"]))}
    out = []
    for m in re.finditer(r"datawrapper\.dwcdn\.net\\?/(\w{5})\\?/(\d+)", raw_html):
        if m.group(1) in have or len(out) >= MAX_CHARTS:
            continue
        have.add(m.group(1))
        t = re.search(r'iframe title=\\*"(.{3,300}?)\\*"', raw_html[m.start(): m.start() + 700])
        out.append({"kind": "chart", "label": _clean(t.group(1) if t else ""),
                    "url": f"https://datawrapper.dwcdn.net/{m.group(1)}/{m.group(2)}/"})
    return out


CHART_REF_RE = re.compile(r"\b(?:see|in|from)\s+(?:the\s+)?(?:chart|figure|graph|exhibit)\s+\d+", re.IGNORECASE)


# ---------------------------------------------------------------- primary documents
# What the link says (or its file name) -> how much we want it read. Toplines and
# crosstabs carry the wording and the numbers; the page is somebody's summary of them.
_LEAD_WORDS: list[tuple[str, str, int]] = [
    (r"cross[\s_-]?tab|detailed tables|data tables|full tables|by (?:party|age|gender|subgroup)|demos?(?![a-z])", "crosstabs", 5),
    (r"top[\s_-]?lines?|full (?:survey |poll )?results|complete results|poll results|marginals", "toplines", 5),
    (r"questionnaire|survey (?:instrument|questions)|question wording|exact wording", "questionnaire", 4),
    (r"full (?:report|survey|poll|study|paper|analysis|dataset)|(?:download|read|view)(?: the)?(?: full| complete)?"
     r" (?:report|survey|poll|study|paper|data|pdf|results)|microdata|raw data|dataset", "full report/data", 4),
    (r"methodolog|sample (?:design|and)|trends?(?=[\W_].*pdf)", "methodology", 2),
]
_DOC_EXT = re.compile(r"\.(pdf|xlsx?|csv|tsv|sav|dta|zip|docx?)(?:$|[?#])", re.I)
STRONG = 4  # leads worth insisting on


def primary_documents(tree: Any, base_url: str) -> list[dict[str, Any]]:
    """Links to the documents behind this page, best first: [{label, url, what, weight}]."""
    out: dict[str, dict[str, Any]] = {}
    for f in tree.css("iframe[src], embed[src], object[data]"):  # a PDF shown inside the page
        url = urljoin(base_url, f.attributes.get("src") or f.attributes.get("data") or "").split("#")[0]
        if _DOC_EXT.search(urlparse(url).path):
            out[url] = {"label": "document embedded in the page", "url": url, "what": "full report/data", "weight": 5}
    here = base_url.split("#")[0].rstrip("/")
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        url = urljoin(base_url, href).split("#")[0]
        if not url.startswith("http") or url.rstrip("/") == here:
            continue
        ext = _DOC_EXT.search(urlparse(url).path)
        text = _clean(a.text(separator=" "), 140)
        name = re.sub(r"[-_+%]+", " ", unquote(urlparse(url).path.rsplit("/", 1)[-1]))
        hay = f"{text} {name}" if ext else text
        what, weight = "", 0
        for pat, w, k in _LEAD_WORDS:
            if k > weight and re.search(pat, hay, re.I):
                what, weight = w, k
        if ext and not weight:
            what, weight = f"{ext.group(1).lower()} document", 3
        # Without a file extension, long link texts are headlines ("Poll results show…"), not downloads.
        if not weight or (not ext and (weight < STRONG or len(text) > 70)):
            continue
        if ext:
            weight += 1
        region = _region(a)
        if region == "chrome" or (region == "side" and weight < STRONG):
            continue  # site-wide promos
        if url not in out or weight > out[url]["weight"]:
            out[url] = {"label": text or name, "url": url, "what": what, "weight": weight}
    rows = sorted(out.values(), key=lambda d: -d["weight"])
    if any(r["weight"] > STRONG for r in rows):  # unrelated PDFs only matter when there's nothing better
        rows = [r for r in rows if r["weight"] >= STRONG]
    return rows[:MAX_LEADS]


def _region(node: Any) -> str:
    p = node.parent
    while p is not None:
        if p.tag in ("nav", "footer"):
            return "chrome"
        if p.tag in ("article", "main"):
            return "body"
        if p.tag in ("aside", "header", "form"):
            return "side"
        p = p.parent
    return "body"


# ---------------------------------------------------------------- publication date
_DATE_META = ("article:published_time", "og:published_time", "datepublished", "date", "pubdate", "publish-date",
              "parsely-pub-date", "sailthru.date", "dc.date", "dc.date.issued", "dcterms.date",
              "citation_publication_date", "citation_date", "publication_date")
_ISO_RE = re.compile(r"(20\d\d|19\d\d)[-/](\d{1,2})(?:[-/](\d{1,2}))?")


_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_LONG_DATE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? (\d{1,2}),? (20\d\d)\b")


def _iso(s: str | None) -> str | None:
    m = _ISO_RE.search(s or "")
    if not m or not 1 <= int(m.group(2)) <= 12:
        return None
    return f"{m.group(1)}-{int(m.group(2)):02d}" + (f"-{int(m.group(3)):02d}" if m.group(3) else "")


def find_date(s: str) -> str | None:
    """The first date in a short text: ISO or "September 30, 2026"."""
    s = _SPACE.sub(" ", s)
    if m := re.search(r"\b20\d\d-\d\d-\d\d", s):
        return m.group(0)
    if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(20\d\d)", s.strip()):  # <time datetime="9/30/2026">
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    if m := _LONG_DATE.search(s):
        return f"{m.group(3)}-{_MONTHS.index(m.group(1)[:3].lower()) + 1:02d}-{int(m.group(2)):02d}"
    return None


def published_date(tree: Any, base_url: str) -> str | None:
    """YYYY-MM-DD (or YYYY-MM) the page says it was published, never the last-modified date."""
    metas: dict[str, str] = {}
    for m in tree.css("meta[content]"):
        k = (m.attributes.get("property") or m.attributes.get("name") or m.attributes.get("itemprop") or "").lower()
        if k in _DATE_META:
            metas.setdefault(k, m.attributes.get("content") or "")
    for k in _DATE_META:
        if d := _iso(metas.get(k)):
            return d
    for s in tree.css('script[type="application/ld+json"]'):
        # A pattern and not json.loads: broken JSON-LD is common.
        if (m := re.search(r'"datePublished"\s*:\s*"([^"]+)"', s.text() or "")) and (d := _iso(m.group(1))):
            return d
    if (m := re.search(r"/(20\d\d)/(\d\d)/(\d\d)/", base_url)) or (m := re.search(r"/(20\d\d)/(\d\d)/", base_url)):
        return "-".join(m.groups())
    for sel in ("article time[datetime]", "main time[datetime]"):
        days = [d for t in tree.css(sel) if (d := _iso(t.attributes.get("datetime")))]
        if days:  # many different dates: a list of posts, which has no date of its own
            return days[0] if len(set(days)) <= 3 else None
    # Last resort: a date printed right under the headline.
    if h1 := tree.css_first("h1"):
        body = (tree.css_first("article") or tree.css_first("main") or tree.body).text(separator=" ")
        head = _clean(h1.text(separator=" "), 400)
        text = _SPACE.sub(" ", body)
        i = text.find(head)
        if i >= 0 and (d := find_date(text[i + len(head): i + len(head) + 400])):
            return d
    return None


# ---------------------------------------------------------------- Datawrapper
def datawrapper_id(url: str) -> tuple[str, str | None] | None:
    """(chart id, version) for a Datawrapper chart URL."""
    m = re.match(r"https?://datawrapper\.dwcdn\.net/(\w{5})(?:/(\d+))?(?:/(?:index\.html|embed\.js)?)?(?:$|\?)", url)
    return (m.group(1), m.group(2)) if m else None
