"""Matching quotes, numbers, dates and names against a source text.

Matching ignores case and punctuation, but everything returned is the source's own wording.
A close match isn't enough: "61%" for "16%", or a dropped "not", barely moves a similarity
score and reverses the meaning. So the words that differ are listed, and a difference in a
number, a negation or a direction word (support/oppose, more/less) makes a quote `altered`.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from rapidfuzz import fuzz

_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_TENS = {w: (i + 2) * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}

_NEGATIONS = {"not", "no", "never", "none", "nobody", "nothing", "neither", "nor", "cannot", "without", "hardly",
              "barely", "dont", "doesnt", "didnt", "isnt", "arent", "wasnt", "werent", "wont", "cant", "couldnt",
              "wouldnt", "shouldnt", "hasnt", "havent", "hadnt"}
_DIRECTION = {
    "support", "supports", "supported", "oppose", "opposes", "opposed", "favor", "favors", "against", "approve",
    "approves", "disapprove", "disapproves", "agree", "agrees", "disagree", "disagrees", "more", "less", "fewer",
    "most", "least", "few", "increase", "increases", "increased", "decrease", "decreases", "decreased", "rise",
    "rose", "risen", "fall", "fell", "fallen", "up", "down", "above", "below", "over", "under", "before", "after",
    "majority", "minority", "likely", "unlikely", "safe", "unsafe", "good", "bad", "better", "worse", "higher",
    "lower", "all", "some", "only", "always", "positive", "negative", "confident", "concerned", "unconcerned",
    "million", "billion", "trillion", "thousand", "hundred", "half", "third", "quarter", "double", "twice",
}

_TOKEN_RE = re.compile(r"\d[\d,]*(?:\.\d+)?|%|[^\W_](?:[^\W_]|')*")


@dataclass
class Tokens:
    words: list[str]
    spans: list[tuple[int, int]]  # position of each word in the original text

    def __post_init__(self) -> None:
        self.joined = " ".join(self.words)
        self.starts, pos = [], 0
        for w in self.words:
            self.starts.append(pos)
            pos += len(w) + 1

    def index_at(self, joined_pos: int) -> int:
        return max(0, bisect_right(self.starts, joined_pos) - 1)


def tokenize(text: str) -> Tokens:
    """Comparable words: lowercase, "%" = "percent", "1,008" = "1008", "sixty-one" = "61"."""
    words: list[str] = []
    spans: list[tuple[int, int]] = []
    src = text.replace("’", "'").replace("‘", "'")
    tens_open = False
    for m in _TOKEN_RE.finditer(src):
        t = m.group(0).lower().strip("'")
        if not t:
            continue
        if t == "%":
            t = "percent"
        elif t[0].isdigit():
            t = t.replace(",", "")
        elif t in _TENS:
            words.append(str(_TENS[t]))
            spans.append(m.span())
            tens_open = True
            continue
        elif t in _UNITS:
            if tens_open and 0 < _UNITS[t] < 10 and m.start() - spans[-1][1] <= 1:
                words[-1] = str(int(words[-1]) + _UNITS[t])
                spans[-1] = (spans[-1][0], m.end())
                tens_open = False
                continue
            t = str(_UNITS[t])
        tens_open = False
        words.append(t)
        spans.append(m.span())
    return Tokens(words, spans)


def norm(s: str) -> str:
    return tokenize(s).joined


def is_number(w: str) -> bool:
    return bool(re.fullmatch(r"\d+(?:\.\d+)?", w))


def is_negation(w: str) -> bool:
    return w in _NEGATIONS or w.endswith("n't")


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _original(text: str, a: int, b: int) -> str:
    """text[a:b] plus closing punctuation, on one line."""
    m = re.match(r"[.!?…]+", text[b:b + 3])
    return _squash(text[a: b + (m.end() if m else 0)])


# ---------------------------------------------------------------- quotes
def match_quote(quote: str, text: str) -> dict[str, Any]:
    """{verdict, score, matched_text, context, char_offset, differences?, problems?, warning?}"""
    parts = [p for p in re.split(r"\s*[\[(]?(?:\.{3,}|…|\. \. \.)[\])]?\s*", quote) if tokenize(p).words]
    if len(parts) > 1:
        return _match_parts(parts, text)
    return _match_one(quote, tokenize(text), text)


_RANK = ["exact", "near_verbatim", "altered", "paraphrase_or_partial", "not_found", "no_text"]


def _match_parts(parts: list[str], text: str) -> dict[str, Any]:
    """A quote with an ellipsis: every piece must be there, in the same order."""
    src = tokenize(text)
    found = [_match_one(p, src, text) for p in parts]
    worst = max(found, key=lambda r: _RANK.index(r["verdict"]))
    offs = [r["char_offset"] for r in found if r.get("char_offset") is not None]
    out = {**worst, "score": min(r["score"] for r in found), "char_offset": offs[0] if offs else None,
           "matched_text": " … ".join(r.get("matched_text") or "[not found]" for r in found)}
    problems = [p for r in found for p in r.get("problems", [])]
    if len(offs) == len(found) and offs != sorted(offs):
        problems.append("The pieces around the ellipsis appear in a different order in the source.")
        out["verdict"] = "altered" if _RANK.index(worst["verdict"]) < 2 else worst["verdict"]
    elif len(offs) == len(found) and offs[-1] - offs[0] > 3000:
        problems.append("The pieces around the ellipsis are far apart in the source: check they belong together.")
    if problems:
        out["problems"] = problems
    return out


def _match_one(quote: str, src: Tokens, text: str) -> dict[str, Any]:
    q = tokenize(quote)
    if not q.words or not src.words:
        return {"score": 0.0, "verdict": "no_text"}
    n = len(q.words)
    at = f" {src.joined} ".find(f" {q.joined} ")
    if at >= 0:
        i = src.index_at(at)
        j, score, diffs = i + n, 100.0, []
    else:
        al = fuzz.partial_ratio_alignment(q.joined, src.joined, score_cutoff=0)
        if al is None or al.score < 50:
            return {"score": round(al.score, 1) if al else 0.0, "verdict": "not_found"}
        i, j = _fit(q.words, src.words, src.index_at(al.dest_start), src.index_at(max(al.dest_end - 1, 0)) + 1)
        score = fuzz.ratio(q.joined, " ".join(src.words[i:j]))
        score = max(score, al.score if j - i <= n + 2 else 0.0)
        diffs = _differences(q, quote, src, text, i, j)
    problems = [d.pop("_problem") for d in diffs if "_problem" in d]
    for d in diffs:
        d.pop("_problem", None)
    verdict = ("exact" if not diffs and score >= 97 else
               "altered" if problems and score >= 75 else
               "near_verbatim" if score >= 88 else
               "paraphrase_or_partial" if score >= 70 else
               "not_found")
    a, b = src.spans[i][0], src.spans[j - 1][1]
    out: dict[str, Any] = {
        "score": round(score, 1), "verdict": verdict, "matched_text": _original(text, a, b),
        "context": _squash(text[max(0, a - 300): b + 300]), "char_offset": a,
    }
    if diffs and verdict != "not_found":
        out["differences"] = diffs[:12]
    if problems and verdict != "not_found":
        out["problems"] = problems
    if verdict in ("exact", "near_verbatim"):
        before = src.words[max(0, i - 3): i]
        same_sentence = not re.search(r"[.!?;:]\s", text[src.spans[max(0, i - 3)][0]: a]) if before else False
        if same_sentence and any(is_negation(w) for w in before):
            out["warning"] = (f"In the source, the words right before this quote are "
                              f"{_squash(text[src.spans[max(0, i - 3)][0]: a])!r}. Leaving out the negation "
                              "reverses the meaning: quote the whole sentence.")
    return out


def _fit(q: list[str], src: list[str], i: int, j: int) -> tuple[int, int]:
    """Move the rough match [i, j) to the words that line up with the quote's first and last."""
    a, b = max(0, i - 6), min(len(src), j + 6)
    blocks = [m for m in SequenceMatcher(None, q, src[a:b], autojunk=False).get_matching_blocks() if m.size]
    if not blocks:
        return i, max(j, i + 1)
    first, last = blocks[0], blocks[-1]
    start = max(a, a + first.b - first.a)
    end = min(b, a + last.b + last.size + (len(q) - last.a - last.size))
    return start, max(end, start + 1)


def _differences(q: Tokens, quote: str, src: Tokens, text: str, i: int, j: int) -> list[dict[str, Any]]:
    window = src.words[i:j]
    out = []
    for op, a1, a2, b1, b2 in SequenceMatcher(None, q.words, window, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        mine, theirs = q.words[a1:a2], window[b1:b2]
        if "".join(mine) == "".join(theirs):  # a word split by a line break
            continue
        d: dict[str, Any] = {
            "quote": _squash(quote[q.spans[a1][0]: q.spans[a2 - 1][1]]) if a2 > a1 else "",
            "source": _squash(text[src.spans[i + b1][0]: src.spans[i + b2 - 1][1]]) if b2 > b1 else "",
        }
        changed = set(mine) ^ set(theirs)
        kind = ("a number" if any(is_number(w) for w in changed) else
                "a negation" if any(is_negation(w) for w in changed) else
                "the meaning" if changed & _DIRECTION else None)
        if kind:
            d["_problem"] = (f"The quote changes {kind}: it has {d['quote'] or 'nothing'!r} where the source "
                             f"has {d['source'] or 'nothing'!r}.")
        out.append(d)
    return out


# ---------------------------------------------------------------- claims: numbers
_YEAR = re.compile(r"(?:19|20)\d\d")


def numbers_in(s: str) -> list[str]:
    """Numbers worth checking in a statement: no bare "one", no years (dates are checked apart)."""
    toks = tokenize(s)
    out = []
    for w, (a, b) in zip(toks.words, toks.spans):
        if is_number(w) and w not in out and not _YEAR.fullmatch(w) and (s[a:b][0].isdigit() or float(w) >= 10):
            out.append(w)
    return out


_STOP = set("the a an and or of to in on for with by from that this these those is are was were be been it its as at "
            "than then into about their there they them people who whom what when where which while also said says "
            "percent".split())


def passages(text: str, claim: str, k: int = 4, window: int = 700) -> list[dict[str, Any]]:
    """The passages that share the most words and numbers with the claim: [{text, char_offset}]."""
    want = {w for w in tokenize(claim).words if w not in _STOP and (len(w) > 2 or is_number(w))}
    if not want:
        return []
    src = tokenize(text)
    step = window // 2
    scores: dict[int, set[str]] = {}
    for w, (a, _) in zip(src.words, src.spans):
        if w in want:
            for c in {a // step, max(0, a // step - 1)}:  # windows overlap by half
                scores.setdefault(c, set()).add(w)
    rank = sorted(scores, key=lambda c: (-sum(3 if is_number(w) else 1 for w in scores[c]), c))
    picked: list[int] = []
    for c in rank:
        if all(abs(c - p) > 1 for p in picked):
            picked.append(c)
        if len(picked) >= k:
            break
    return [{"char_offset": c * step, "text": _squash(text[c * step: c * step + window])} for c in sorted(picked)]


def check_numbers(claim: str, text: str) -> dict[str, list[str]]:
    have = set(tokenize(text).words)
    nums = numbers_in(claim)
    return {"found": [n for n in nums if n in have], "missing": [n for n in nums if n not in have]}


# ---------------------------------------------------------------- claims: who and when
def check_speaker(speaker: str, text: str, quote_offset: int | None) -> dict[str, Any]:
    """Is the person (or organization) named near the quote, elsewhere, or not at all?"""
    words = tokenize(speaker).words
    if not words:
        return {"verdict": "no_name"}
    full = re.compile(r"\W+".join(map(re.escape, words)), re.IGNORECASE)
    last = re.compile(rf"\b{re.escape(words[-1])}\b", re.IGNORECASE)
    src = text.replace("’", "'")

    def near(rx: re.Pattern[str]) -> re.Match[str] | None:
        if quote_offset is None:
            return None
        a = max(0, quote_offset - 800)
        return next(iter(sorted(rx.finditer(src, a, quote_offset + 1200),
                                key=lambda m: abs(m.start() - quote_offset))), None)

    hit = near(full) or near(last)
    if hit:
        return {"verdict": "named_near_quote", "snippet": _around(text, hit.start(), hit.end()),
                "note": "Read the snippet: being named nearby doesn't prove they said it."}
    if hit := full.search(src) or last.search(src):
        return {"verdict": "named_elsewhere_in_source" if quote_offset is not None else "named_in_source",
                "snippet": _around(text, hit.start(), hit.end()),
                "note": "Check who the source credits with these words." if quote_offset is not None else ""}
    return {"verdict": "not_named_in_source", "note": "The source doesn't mention this name. Don't attribute it."}


def _around(text: str, a: int, b: int, n: int = 160) -> str:
    return _squash(text[max(0, a - n): b + n])


_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]


def parse_date(s: str) -> tuple[int | None, int | None, int | None]:
    """(year, month, day) from "2026-10-08", "October 8, 2026", "8 Oct 2026", "Oct 2026", "2026"."""
    s = s.strip().lower()
    if m := re.search(r"\b(\d{4})-(\d{1,2})(?:-(\d{1,2}))?\b", s):
        return int(m[1]), int(m[2]), int(m[3]) if m[3] else None
    if m := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b", s):
        y = int(m[3])
        return y + 2000 if y < 100 else y, int(m[1]), int(m[2])
    year = int(m[0]) if (m := _YEAR.search(s)) else None
    month = next((i + 1 for i, name in enumerate(_MONTHS) if re.search(rf"\b{name[:3]}[a-z]*\b", s)), None)
    rest = _YEAR.sub("", s)
    day = int(m[1]) if month and (m := re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", rest)) else None
    return year, month, day


def check_date(date: str, text: str, published: str | None) -> dict[str, Any]:
    y, mo, d = parse_date(date)
    if y is None and mo is None:
        return {"verdict": "unreadable_date", "note": "Give the date as YYYY-MM-DD, YYYY-MM or 'October 8, 2026'."}
    if published and y:
        py, pm, pd = parse_date(published)
        if py == y and (mo is None or pm is None or pm == mo) and (d is None or pd is None or pd == d):
            return {"verdict": "matches_published_date", "published": published}
    pats: list[str] = []
    if mo:
        name = f"{_MONTHS[mo - 1][:3]}[a-z]*\\.?"
        yy = f"(?:,?\\s+{y})?" if y else ""
        if d:
            pats += [rf"\b{name}\s+{d}(?:st|nd|rd|th)?\b{yy}", rf"\b{d}(?:st|nd|rd|th)?\s+{name}{yy}",
                     # field dates: "October 5-9", "Sept 28 – Oct 2"
                     rf"\b{name}\s+\d{{1,2}}\s*[-–—]\s*{d}\b{yy}", rf"\b{name}\s+{d}\s*[-–—]"]
            if y:
                pats += [rf"\b{y}-{mo:02d}-{d:02d}\b", rf"\b0?{mo}/0?{d}/(?:{y}|{y % 100:02d})\b"]
        elif y:
            pats += [rf"\b{name}(?:\s+\d{{1,2}}(?:\s*[-–—]\s*\d{{1,2}})?)?,?\s+{y}\b", rf"\b{y}-{mo:02d}\b"]
        else:
            pats.append(rf"\b{name}\b")
    elif y:
        pats.append(rf"\b{y}\b")
    m = re.search("|".join(pats), text, re.IGNORECASE)
    out: dict[str, Any] = ({"verdict": "date_in_source", "snippet": _around(text, m.start(), m.end())} if m else
                           {"verdict": "date_not_in_source"})
    if published:
        out["published"] = published
    return out


# ---------------------------------------------------------------- where in the document
def locate(positions: list[tuple[int, Any]]) -> Callable[[int], Any]:
    """positions = sorted [(char offset, label)]; returns offset -> label in force there."""
    starts = [p for p, _ in positions]

    def at(offset: int | None) -> Any:
        if offset is None or not starts or offset < starts[0]:
            return None
        return positions[bisect_right(starts, offset) - 1][1]

    return at
