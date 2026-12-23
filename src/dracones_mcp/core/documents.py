"""Read any URL into one document shape: web pages, PDFs, spreadsheets, forum posts, chart data.

    {url, kind: html|pdf|data|text, title, text, published?, visuals?, leads?, chart_refs?,
     pages?, table_pages?, visual_pages?, unreadable_pages?}

The converted document is cached (compressed), not the raw page. PDFs are also kept as files
(core/pdf.py) so their tables can be read later without another download, and concurrent
reads of one URL share a single download.
"""

from __future__ import annotations

import asyncio
import io
import re
from typing import Any
from urllib.parse import urlparse

from dracones_mcp.core import http, page_parts, pdf, pictures
from dracones_mcp.core.output import read_html

VERSION = "doc8"  # change when the document shape or the extraction changes
HTML_TTL = 1800
FILE_TTL = pdf.TTL_S
MAX_ROWS = 2000  # per spreadsheet sheet

_FORUM_HOSTS = ("lesswrong.com", "alignmentforum.org", "effectivealtruism.org")


async def read_document(url: str) -> dict[str, Any]:
    url = url.strip()
    key = f"{VERSION}:{url.split('#')[0]}"
    if (hit := http.cache.get(key)) is not None:
        return hit

    async def make() -> dict[str, Any]:
        doc = await _read(url.split("#")[0])
        http.cache.set(key, doc, FILE_TTL if doc["kind"] == "pdf" else HTML_TTL)
        return doc

    return await http.single_flight(key, make)


async def pdf_bytes(url: str) -> bytes:
    """The PDF's bytes, from the file cache when it's there."""
    data = await asyncio.to_thread(pdf.load, url)
    if data is not None:
        return data

    async def make() -> bytes:
        raw = await http.fetch_raw(url)
        if not raw.content.startswith(b"%PDF"):
            raise http.UpstreamError(f"{url} isn't a PDF.")
        await asyncio.to_thread(pdf.store, url, raw.content)
        return raw.content

    return await http.single_flight(f"pdf:{url}", make)


async def _read(url: str) -> dict[str, Any]:
    from dracones_mcp.tools import forums  # has the mirrors and the markdown APIs

    asked = url = forums.official_url(url)
    host = urlparse(url).netloc.lower()
    forum = any(host == h or host.endswith("." + h) for h in _FORUM_HOSTS)
    if forum:
        if m := re.search(r"/(?:posts|post|api/post)/([A-Za-z0-9]{17})", url):
            text = await forums.read_post(forums.site_key(host), m.group(1))
            title = text.splitlines()[0].lstrip("# ") if text else ""
            return {"url": url, "kind": "text", "title": title, "text": text, "published": _forum_date(text)}
        if "effectivealtruism.org" in host and (m := re.search(r"/(?:topics|tag)/([\w-]+)", url)):
            text = await forums.ea_tag(m.group(1), 30)
            return {"url": url, "kind": "text", "title": text.splitlines()[0].lstrip("# "), "text": text}
        url = forums.readable_url(url)
    if chart := page_parts.datawrapper_id(url):
        return await _read_chart(url, *chart)
    if m := re.match(r"https://docs\.google\.com/spreadsheets/d/([\w-]{20,})", url):
        gid = re.search(r"[#&?]gid=(\d+)", url)
        url = f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv" + (f"&gid={gid[1]}" if gid else "")

    data = await asyncio.to_thread(pdf.load, url)
    if data is not None:
        return await _read_pdf(url, data)
    raw = await http.fetch_raw(url)
    if raw.content.startswith(b"%PDF"):
        await asyncio.to_thread(pdf.store, url, raw.content)
        return await _read_pdf(url, raw.content)
    if raw.content.startswith(b"PK\x03\x04") and (
            "spreadsheet" in raw.content_type or re.search(r"\.xls[xm]($|\?)", url, re.IGNORECASE)):
        return {"url": raw.url, "kind": "data", "title": _file_name(url), "text": await asyncio.to_thread(_xlsx_text, raw.content)}
    if "svg" in raw.content_type and (labels := page_parts.svg_labels(raw.text)):
        return {"url": raw.url, "kind": "data", "title": _file_name(url), "text": "Text in this chart (SVG): " + labels}
    if raw.content_type.startswith("image/") and "svg" not in raw.content_type:
        raise pictures.ImageFile(raw.url, raw.content)
    if b"\x00" in raw.content[:2000] or raw.content_type.startswith(("image/", "audio/", "video/")):
        raise http.UpstreamError(f"{url} is a binary file ({raw.content_type or 'unknown type'}), which fetch_page can't "
                                 "read. Open it in a browser, or use request_human if it holds numbers you need.")
    text = raw.text
    if "<html" not in text[:3000].lower() and "<body" not in text[:6000].lower():
        kind = "data" if "csv" in raw.content_type or url.lower().split("?")[0].endswith((".csv", ".tsv")) else "text"
        return {"url": raw.url, "kind": kind, "title": _file_name(url) if kind == "data" else "", "text": text}
    if forum:  # its index, topic and user pages: links people can cite, and no single date
        text = text.replace(forums.EA_BOTS, forums.SITES["eaforum"])
        doc = await asyncio.to_thread(read_html, text, url.replace(forums.EA_BOTS, forums.SITES["eaforum"]))
        return {"kind": "html", **doc, "url": asked, "published": None, "chart_refs": []}
    doc = await asyncio.to_thread(read_html, text, raw.url)
    return {"url": raw.url, "kind": "html", **doc, "chart_refs": chart_refs(doc["text"])}


async def _read_pdf(url: str, data: bytes) -> dict[str, Any]:
    d = await asyncio.to_thread(pdf.extract, data)
    pages = d.pop("pages")
    text = "\n\n".join(f"[page {i + 1}]\n{t}" for i, t in enumerate(pages))
    return {"url": url, "kind": "pdf", "title": d["title"], "text": text, "published": d["date"] or None,
            "pages": len(pages), "chart_refs": chart_refs(text),
            **{k: v for k, v in d.items() if k not in ("title", "date") and v}}


async def _read_chart(url: str, chart: str, version: str | None) -> dict[str, Any]:
    """A Datawrapper chart: its published data as a table, instead of an empty page."""
    base = f"https://datawrapper.dwcdn.net/{chart}"
    if version is None:
        page = (await http.fetch_raw(f"{base}/")).text
        version = m.group(1) if (m := re.search(rf"/{chart}/(\d+)/", page)) else "1"
    page, data = await asyncio.gather(http.fetch_raw(f"{base}/{version}/"), http.fetch_raw(f"{base}/{version}/dataset.csv"))
    title = await asyncio.to_thread(lambda: read_html(page.text, base)["title"])
    return {"url": url, "kind": "data", "title": title, "text": data.text}


def _xlsx_text(data: bytes) -> str:
    """Every sheet as tab-separated rows. Blank cells stay blank, so columns line up."""
    import openpyxl

    try:
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - damaged or password-protected files
        raise http.UpstreamError(f"Couldn't read the spreadsheet: {type(e).__name__}: {str(e)[:150]}") from e
    out = []
    for sheet in book.worksheets:
        rows = []
        for n, row in enumerate(sheet.iter_rows(values_only=True)):
            if n >= MAX_ROWS:
                rows.append(f"[… more rows; only the first {MAX_ROWS} are shown]")
                break
            cells = ["" if c is None else re.sub(r"\s+", " ", str(c)) for c in row]
            if any(cells):
                rows.append("\t".join(cells).rstrip("\t"))
        if rows:
            out.append(f"## Sheet: {sheet.title}\n" + "\n".join(rows))
    return "\n\n".join(out)


def _file_name(url: str) -> str:
    return urlparse(url).path.rsplit("/", 1)[-1]


def _forum_date(text: str) -> str | None:
    m = re.search(r"\b(20\d\d-\d\d-\d\d)", text[:1500])
    return m.group(1) if m else None


def chart_refs(text: str) -> list[str]:
    """Mentions such as "see chart 37": the numbers are in a picture the text doesn't have."""
    seen: dict[str, None] = {}
    for m in page_parts.CHART_REF_RE.finditer(text):
        seen.setdefault(re.sub(r"\s+", " ", m.group(0)).lower())
    return list(seen)[:20]
