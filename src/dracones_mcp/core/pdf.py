"""PDFs: a file cache for the bytes, text extraction, and tables as clean rows.

Poll toplines and crosstabs are mostly PDF tables. Plain text extraction runs a table's
cells together, so one blank cell shifts every number after it. `extract_tables` rebuilds
rows and columns from where the words sit on the page, and leaves blank cells blank.

The bytes live as files under <data dir>/pdfs (see store/load), never in the sqlite cache.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import statistics
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from dracones_mcp.config import get_settings

TTL_S = 7 * 86400
MAX_TOTAL_BYTES = 300_000_000
MAX_FILE_BYTES = 60_000_000  # bigger files are read once and only their text is kept
MAX_TABLE_PAGES = 15

for _name in ("pypdf", "pdfminer", "pdfplumber"):
    logging.getLogger(_name).setLevel(logging.ERROR)  # malformed-but-readable PDFs warn a lot


# ---------------------------------------------------------------- file cache
def _dir() -> Path:
    d = get_settings().data_dir / "pdfs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(url: str) -> Path:
    return _dir() / f"{hashlib.sha256(url.encode()).hexdigest()[:40]}.pdf"


def load(url: str) -> bytes | None:
    p = _path(url)
    try:
        if time.time() - p.stat().st_mtime > TTL_S:
            return None
        return p.read_bytes()
    except OSError:
        return None


def store(url: str, data: bytes) -> None:
    if len(data) > MAX_FILE_BYTES:
        return
    p = _path(url)
    tmp = p.with_suffix(f".{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(p)  # atomic: other server processes never see half a file
        prune_files()
    except OSError:
        tmp.unlink(missing_ok=True)


def prune_files(max_total: int | None = None) -> None:
    """Drop expired PDFs, then the oldest ones until the folder fits the size cap."""
    max_total = MAX_TOTAL_BYTES if max_total is None else max_total
    files = []
    for p in _dir().glob("*.pdf"):
        try:
            st = p.stat()
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, p))
    files.sort()
    total = sum(f[1] for f in files)
    for mtime, size, p in files:
        if total <= max_total and time.time() - mtime <= TTL_S:
            break
        p.unlink(missing_ok=True)
        total -= size


# ---------------------------------------------------------------- text
_NUM = r"[<>≈~+\-−–]?\s?\$?\d[\d,]*(?:\.\d+)?\s?%?"
_NUM_RE = re.compile(rf"(?<![\w.]){_NUM}(?!\w)")
_CHART_REF_RE = re.compile(r"\b(?:see\s+)?(?:chart|figure|graph|exhibit)\s+\d+", re.IGNORECASE)


def _page_text(reader: Any, data: bytes, i: int) -> str:
    try:
        return reader.pages[i].extract_text() or ""
    except Exception:  # noqa: BLE001 - e.g. pypdf's per-stream token limit; pdfium has none
        import pypdfium2

        doc = pypdfium2.PdfDocument(data)
        try:
            return doc[i].get_textpage().get_text_range() or ""
        finally:
            doc.close()


def _has_big_image(page: Any) -> bool:
    try:
        xobjects = (page.get("/Resources") or {}).get("/XObject") or {}
        for ref in xobjects.values():
            o = ref.get_object()
            if o.get("/Subtype") == "/Image" and int(o.get("/Width", 0)) >= 300 and int(o.get("/Height", 0)) >= 200:
                return True
    except Exception:  # noqa: BLE001 - a hint only
        pass
    return False


def looks_tabular(text: str) -> bool:
    words = text.split()
    if len(words) < 20:
        return False
    nums = sum(1 for w in words if re.fullmatch(r"[(<>+\-–]*\$?\d[\d,.]*%?\)?", w))
    return nums >= 8 and nums / len(words) >= 0.12


# Zero-width spaces and soft hyphens inside words ("Inde\u200bpendent") break search and quotes.
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))


def extract(data: bytes) -> dict[str, Any]:
    """{title, date, pages: [text], table_pages, visual_pages}. Page numbers are 1-based.
    CPU-bound: call it through asyncio.to_thread."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages, table_pages, visual_pages, unreadable = [], [], [], []
    for i in range(len(reader.pages)):
        try:
            raw = _page_text(reader, data, i)
        except Exception:  # noqa: BLE001 - one broken page mustn't lose the document
            raw = ""
            unreadable.append(i + 1)
        # NFKC turns ligatures ("ﬁ" -> "fi") back into letters, so searching "benefits" works.
        text = unicodedata.normalize("NFKC", raw).translate(_INVISIBLE)
        pages.append(text)
        if looks_tabular(text):
            table_pages.append(i + 1)
        elif _CHART_REF_RE.search(text) or (_has_big_image(reader.pages[i])):
            visual_pages.append(i + 1)
    title = date = ""
    try:
        title = (reader.metadata.title if reader.metadata else "") or ""
        d = reader.metadata.creation_date if reader.metadata else None
        date = d.strftime("%Y-%m-%d") if d else ""
    except Exception:  # noqa: BLE001 - malformed metadata
        pass
    out: dict[str, Any] = {"title": title, "date": date, "pages": pages, "table_pages": table_pages,
                           "visual_pages": visual_pages}
    if unreadable:
        out["unreadable_pages"] = unreadable
    return out


# ---------------------------------------------------------------- tables
_CELL_RE = re.compile(r"[<>≈~+\-−–(]?\s?\$?\d[\d,]*(?:\.\d+)?\s?%?\)?[*†‡^a-zA-Z]?|[*\-−–—]+|n/?a|\(?n\s?=\s?[\d,]+\)?",
                      re.IGNORECASE)


def _is_value(t: str) -> bool:
    return bool(_CELL_RE.fullmatch(t.strip()))


def _drop_leaders(chars: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[tuple[float, float, float]]]:
    """Remove dotted leaders ("Strongly approve ........ 23%"): they glue cells together.
    Also returns where they ran (x0, x1, y), since "AGE........" marks the columns it covers."""
    out: list[dict[str, Any]] = []
    runs: list[tuple[float, float, float]] = []
    run: list[dict[str, Any]] = []

    def flush() -> None:
        dots = [c for c in run if c["text"] != " "]
        if len(dots) >= 4:
            runs.append((dots[0]["x0"], dots[-1]["x1"], (dots[0]["top"] + dots[0]["bottom"]) / 2))
        else:
            out.extend(run)
        run.clear()

    for ch in chars:
        if ch.get("text") in (".", "…", "·", "_") or (run and ch.get("text") == " "):
            run.append(ch)
            continue
        flush()
        out.append(ch)
    flush()
    return out, runs


def _lines(page: Any) -> list[list[dict[str, Any]]]:
    """Words of a page grouped into visual lines, left to right."""
    from pdfplumber.utils import extract_words

    chars, leaders = _drop_leaders([c for c in page.chars if (c.get("text") or " ").translate(_INVISIBLE)])
    words = extract_words(chars, x_tolerance_ratio=0.2, y_tolerance=2)
    for a, b, y in leaders:
        for w in words:
            if w["top"] <= y <= w["bottom"] + 1 and abs(w["x1"] - a) <= 0.6 * (w["bottom"] - w["top"]):
                w["reach"] = b
    words.sort(key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"]))
    lines: list[list[dict[str, Any]]] = []
    for w in words:
        mid = (w["top"] + w["bottom"]) / 2
        if lines:
            ref = lines[-1]
            ref_mid = statistics.fmean((x["top"] + x["bottom"]) / 2 for x in ref)
            if abs(mid - ref_mid) <= max(2.0, 0.35 * (w["bottom"] - w["top"])):
                ref.append(w)
                continue
        lines.append([w])
    for ln in lines:
        ln.sort(key=lambda w: w["x0"])
    return lines


def _gap_factor(lines: list[list[dict[str, Any]]]) -> float:
    """How wide a gap (in text heights) still counts as a space between words. Monospaced
    text (Quinnipiac) has spaces as wide as its letters, so it needs a larger one."""
    widths = [(w["x1"] - w["x0"]) / len(w["text"]) for ln in lines for w in ln if len(w["text"]) >= 4]
    if len(widths) >= 10 and statistics.pstdev(widths) < 0.04 * statistics.fmean(widths):
        return 0.95
    return 0.55


def _cells(line: list[dict[str, Any]], gap_factor: float = 0.55) -> list[dict[str, Any]]:
    """Join words separated by normal spaces; a wider gap starts a new cell. Values always
    stand alone, so tightly set columns ("23 19 12") don't merge."""
    cells: list[dict[str, Any]] = []
    for w in line:
        size = max(4.0, w["bottom"] - w["top"])
        prev = cells[-1] if cells else None
        gap = w["x0"] - prev["x1"] if prev else 0.0
        if prev and gap <= gap_factor * size and not (_is_value(prev["text"]) and _is_value(w["text"]) and gap > 0.15 * size):
            prev["text"] += " " + w["text"]
            prev["x1"] = max(prev["x1"], w["x1"])
            prev["reach"] = w.get("reach")
        else:
            cells.append({"text": w["text"], "x0": w["x0"], "x1": w["x1"], "top": w["top"], "bottom": w["bottom"],
                          "reach": w.get("reach")})
    return cells


def _split_trailing_value(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """'Republican 22%' set with a normal space: peel the value off the label."""
    if len(cells) == 1 and (m := re.fullmatch(r"(.*[A-Za-z)].*?)\s+(\d[\d,.]*%)", cells[0]["text"])):
        c = cells[0]
        cut = c["x1"] - (c["x1"] - c["x0"]) * len(m.group(2)) / max(1, len(c["text"]))
        return [{**c, "text": m.group(1), "x1": cut - 1}, {**c, "text": m.group(2), "x0": cut}]
    return cells


def _columns(rows: list[list[dict[str, Any]]]) -> list[tuple[float, float]]:
    """x-ranges of the value columns: value cells that overlap horizontally share one."""
    spans = sorted((c["x0"], c["x1"]) for r in rows for c in r if c["value"])
    cols: list[list[float]] = []
    for a, b in spans:
        if cols and a < cols[-1][1] - 0.5:
            cols[-1][1] = max(cols[-1][1], b)
        else:
            cols.append([a, b])
    return [(a, b) for a, b in cols]


def _nearest(cols: list[tuple[float, float]], c: dict[str, Any]) -> int:
    mid = (c["x0"] + c["x1"]) / 2
    return min(range(len(cols)), key=lambda i: 0.0 if cols[i][0] <= mid <= cols[i][1]
               else min(abs(mid - cols[i][0]), abs(mid - cols[i][1])))


def _span(cols: list[tuple[float, float]], line: list[dict[str, Any]], c: dict[str, Any]) -> list[int]:
    """Columns a header cell sits over. Group headers ("Age") are centred over their columns
    (18-29, 30-44, 45-64), so take the widest run of nearby columns with the same centre."""
    mids = [(a + b) / 2 for a, b in cols]
    if c.get("reach"):  # "AGE IN YRS........" runs over exactly the columns it names
        return [i for i, m in enumerate(mids) if c["x0"] - 3 <= m <= c["reach"] + 3]
    centre = lambda x: (x["x0"] + x["x1"]) / 2
    mine = [i for i, m in enumerate(mids) if min(line, key=lambda o: abs(centre(o) - m)) is c]
    if not mine:
        return [min(range(len(cols)), key=lambda i: abs(mids[i] - centre(c)))]
    best, best_err = [mine[0]], float("inf")
    for a in range(len(mine)):
        for b in range(a, len(mine)):
            run = mine[a: b + 1]
            err = abs((cols[run[0]][0] + cols[run[-1]][1]) / 2 - centre(c))
            if (err <= 6 and (best_err > 6 or len(run) > len(best))) or (best_err > 6 and err < best_err):
                best, best_err = run, err
    return best


def _header(above: list[list[dict[str, Any]]], cols: list[tuple[float, float]], label_x1: float
            ) -> tuple[list[str], list[str]]:
    """Column names from the lines just above the first row, plus the text that isn't a
    column name (the question). Header cells sit over the columns; prose starts at the left."""
    names = [""] * len(cols)
    used = 0
    for line in reversed(above):  # nearest line first
        over = [c for c in line if (c["x0"] + c["x1"]) / 2 > label_x1 - 2]
        prose = len(line) == 1 and line[0]["x0"] < label_x1 and len(cols) > 1
        if prose or not over or used >= 4:
            break
        used += 1
        for c in over:
            targets = _span(cols, over, c)
            # A name wrapped over two lines ("Several / times a day") isn't a group header: the
            # rest of it, right below, goes on in lowercase. It belongs to that one column.
            own = min(range(len(cols)), key=lambda i: abs((cols[i][0] + cols[i][1] - c["x0"] - c["x1"]) / 2))
            if names[own][:1].islower() and not c.get("reach"):
                targets = [own]
            for i in targets:
                names[i] = f"{c['text']} {names[i]}".strip()
    rest = above[: len(above) - used]
    return names, [" ".join(c["text"] for c in ln) for ln in rest]


def _cell_text(t: str | None) -> str:
    t = re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", (t or "").translate(_INVISIBLE))  # "Some-\nwhat" -> "Somewhat"
    return re.sub(r"\s+", " ", t).strip()


def _ruled_tables(page: Any) -> tuple[list[dict[str, Any]], list[tuple[float, float, float, float]]]:
    """Tables with drawn cell borders: the borders say exactly what belongs to each cell."""
    out, boxes = [], []
    for t in page.find_tables():
        grid = t.extract()
        if len(grid) < 2 or len(grid[0]) < 3:
            continue
        filled = sum(1 for r in grid for c in r if c)
        if filled < 0.4 * len(grid) * len(grid[0]):
            continue
        # A first row with a single cell across the table is its title (Pew puts the question there).
        title = ""
        while len(grid) > 2 and sum(1 for c in grid[0] if _cell_text(c)) == 1:
            title = " ".join([title, *map(_cell_text, grid[0])]).strip()
            grid = grid[1:]
        rows, above = [], [""] * len(grid[0])
        for r in grid[1:]:
            # None = part of a cell merged with the one above (a label shared by several rows)
            row = [above[i] if c is None and i < 2 else _cell_text(c) for i, c in enumerate(r)]
            above = row
            rows.append(row)
        out.append({"top": t.bbox[1], "title": title[-900:], "columns": [_cell_text(c) for c in grid[0]], "rows": rows})
        boxes.append(t.bbox)
    return out, boxes


def tables_on_page(page: Any) -> list[dict[str, Any]]:
    """Every table on the page in reading order. Bordered ones are read from their borders,
    the rest are rebuilt from word positions."""
    ruled, boxes = _ruled_tables(page)
    raw = _lines(page)
    for t, box in zip(ruled, boxes):  # the question sits right above the table
        near = [ln for ln in raw if box[1] - 90 < ln[0]["bottom"] <= box[1] + 1
                and not any(b[1] <= ln[0]["top"] <= b[3] for b in boxes)]
        t["title"] = t["title"] or " ".join(w["text"] for ln in near for w in ln)[-400:]
    if boxes:
        raw = [ln for ln in raw if not any(b[1] - 1 <= (ln[0]["top"] + ln[0]["bottom"]) / 2 <= b[3] + 1 for b in boxes)]
    found = ruled + _aligned_tables(raw)
    found.sort(key=lambda t: t["top"])
    return [{k: v for k, v in t.items() if k != "top"} for t in found]


_QUESTION_TAG = re.compile(r"\[?(?:Q?\d+[A-Za-z]?|[A-Z][A-Z0-9_]{2,})[.:)\]]\s")  # "Q12. ", "PTYID. "


def _aligned_tables(raw: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    gap = _gap_factor(raw)
    lines = [_split_trailing_value(_cells(ln, gap)) for ln in raw]
    for ln in lines:
        for c in ln:
            c["value"] = _is_value(c["text"])
    out: list[dict[str, Any]] = []
    start = 0
    for a, b, tables in _beside_questions(lines):
        out += _stacked_tables(lines[start:a]) + tables
        start = b
    return out + _stacked_tables(lines[start:])


def _beside_questions(lines: list[list[dict[str, Any]]]) -> list[tuple[int, int, list[dict[str, Any]]]]:
    """Questions printed to the left of their answers (Navigator):

        IMPORTANT. How important is politics    Very important       34%
        to your identity?                       Somewhat important   31

    Read line by line, the question would swallow the first answers. Returns
    [(first line, end line, tables)] for each stretch of the page laid out this way."""
    def answer(ln: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The label right before the values, if the line ends in values."""
        n = len(ln)
        while n and ln[n - 1]["value"]:
            n -= 1
        return ln[n - 1] if 0 < n < len(ln) else None

    out = []
    i = 0
    while i < len(lines):
        lab = answer(lines[i])
        if lab is None or len(lines[i]) < 3 or not _is_side_text(lines[i], lab["x0"]):
            i += 1
            continue
        left = lab["x0"]
        # The stretch goes on over answers in the same place and lines that are only question text.
        j, last = i, i
        while j < len(lines):
            a = answer(lines[j])
            if a is not None and abs(a["x0"] - left) <= 3:
                last = j
            elif max(c["x1"] for c in lines[j]) > left - 5:
                break
            j += 1
        end = last + 1
        while end < j and lines[end][0]["top"] - lines[end - 1][0]["top"] < 13:  # the question's last lines
            end += 1
        groups: list[tuple[list[str], list[list[dict[str, Any]]]]] = []
        side_top = 0.0
        for ln in lines[i:end]:
            side = [c for c in ln if c["x1"] <= left - 5]
            if side:
                if not groups or _QUESTION_TAG.match(side[0]["text"]) or side[0]["top"] - side_top > 24:
                    groups.append(([], []))
                side_top = side[0]["top"]
            groups[-1][0].extend(c["text"] for c in side)
            if row := ln[len(side):]:
                groups[-1][1].append(row)
        tables = []
        for question, rows in groups:
            if not rows:
                continue
            cols = _columns(rows)
            body = []
            for r in rows:
                cells = [""] * len(cols)
                for c in r:
                    if c["value"]:
                        cells[_nearest(cols, c)] = c["text"]
                body.append([" ".join(c["text"] for c in r if not c["value"]), *cells])
            tables.append({"top": rows[0][0]["top"], "title": " ".join(question)[-900:],
                           "columns": [""] * (len(cols) + 1), "rows": body})
        out.append((i, end, tables))
        i = end
    return out


def _is_side_text(line: list[dict[str, Any]], left: float) -> bool:
    side = [c for c in line if c["x1"] <= left - 5]
    return len(side) == 1 and not side[0]["value"] and len(side[0]["text"]) >= 25 and bool(
        _QUESTION_TAG.match(side[0]["text"]))


def _stacked_tables(lines: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    # A data row has a value to the right of a label, or is mostly values.
    def is_row(ln: list[dict[str, Any]]) -> bool:
        vals = [c for c in ln if c["value"]]
        return bool(vals) and (len(ln) > len(vals) or len(vals) >= 2) and not (
            len(ln) - len(vals) > 1 and len(vals) < len(ln) - len(vals))

    out: list[dict[str, Any]] = []
    i, prev_end = 0, 0
    while i < len(lines):
        if not is_row(lines[i]):
            i += 1
            continue
        j, last = i, i
        while j < len(lines):  # extend over rows; allow one label-only line (a wrapped label or sub-heading)
            if is_row(lines[j]):
                last = j
            elif j - last > 1 or len(lines[j]) > 1 or len(lines[j][0]["text"]) > 90 or _starts_question(lines[j]):
                break
            j += 1
        block = lines[i: last + 1]
        rows = [ln for ln in block if is_row(ln)]
        if len(rows) >= 2:
            cols = _columns(rows)
            label_x1 = min(a for a, _ in cols)
            names, context = _header(lines[prev_end:i], cols, label_x1)
            body: list[list[str]] = []
            pending = ""
            for ln in block:
                label = " ".join(c["text"] for c in ln if not c["value"])
                if not is_row(ln):
                    pending = f"{pending} {label}".strip()
                    continue
                cells = [""] * len(cols)
                for c in ln:
                    if c["value"]:
                        k = _nearest(cols, c)
                        cells[k] = f"{cells[k]} {c['text']}".strip()
                # "Not at all 13" set tight: the value belongs to the empty first column.
                if not cells[0] and any(cells[1:]) and (m := re.fullmatch(r"(.*[A-Za-z)])\s+(\d{1,3}%?)", label)):
                    lab = next(c for c in reversed(ln) if not c["value"])
                    if lab["x1"] >= cols[0][0] - 2:
                        label, cells[0] = m.group(1), m.group(2)
                if pending and label[:1].islower():  # a label wrapped over two lines
                    label = f"{pending} {label}"
                elif pending:  # a sub-heading
                    body.append([pending] + [""] * len(cols))
                pending = ""
                body.append([label, *cells])
            out.append({"top": block[0][0]["top"], "title": " ".join(context)[-400:],
                        "columns": ["", *names], "rows": body})
            prev_end = last + 1
        i = last + 1
    return out


def _starts_question(ln: list[dict[str, Any]]) -> bool:
    return bool(_QUESTION_TAG.match(ln[0]["text"])) or ln[0]["text"].endswith("?")


def extract_tables(data: bytes, pages: list[int]) -> list[dict[str, Any]]:
    """[{page, title, columns, rows}] for the given 1-based pages. Every row has one cell
    per column; a blank cell in the PDF is an empty string. CPU-bound."""
    import pdfplumber

    out = []
    with pdfplumber.open(io.BytesIO(data)) as doc:
        for n in pages[:MAX_TABLE_PAGES]:
            if 1 <= n <= len(doc.pages):
                page = doc.pages[n - 1]
                for t in tables_on_page(page):
                    if not t["title"] and out:  # the table carries on (more subgroups, or the next page)
                        t["title"] = out[-1]["title"].removesuffix(" (continued)") + " (continued)"
                    out.append({"page": n, **t})
                page.close()  # frees the parsed layout
    return out


def parse_pages(spec: str, total: int) -> list[int]:
    """'3-5,8' -> [3, 4, 5, 8]"""
    out: dict[int, None] = {}
    for part in re.split(r"[,\s]+", spec.strip()):
        m = re.fullmatch(r"(\d+)(?:[-–](\d+))?", part)
        if not m:
            raise ValueError(f"pages must look like '3-5,8', not {spec!r}")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        for n in range(max(1, a), min(b, total) + 1):
            out[n] = None
    return list(out)
