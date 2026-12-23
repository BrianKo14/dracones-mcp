"""Matching quotes, numbers, dates and names against a source text.

Matching ignores case and punctuation, but everything returned is the source's own wording.
A close match isn't enough: "61%" for "16%", or a dropped "not", barely moves a similarity
score and reverses the meaning. So the words that differ are listed, and a difference in a
number (or its sign), a negation, a direction word (support/oppose, more/less) or a swapped
content word (Democrats/Republicans) makes a quote `altered`.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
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
    # Qualifiers: "may cause" isn't "will cause", "somewhat support" isn't "support".
    "strongly", "somewhat", "very", "nearly", "almost", "slightly", "mostly", "many", "every", "any", "may", "might",
    "could", "would", "should", "must", "will", "can", "if", "unless", "except",
}
# Words that can differ without changing who or what a sentence is about.
_FUNCTION = set("the a an and or of to in on for with by from that this these those is are was were be been being it its "
                "as at than then into about their there they them he she his her him i we you our your my who whom which "
                "what when where while also just so but s t re ve ll d says said say has have had do does did".split())
_SHORT = {"can't": "can not", "cant": "can not", "cannot": "can not", "won't": "will not", "wont": "will not",
          "shan't": "shall not", "ain't": "is not"}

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
            if (a := _minus_at(src, m.start())) is not None:  # "-12 points" isn't "12 points"
                tens_open = False
                words.append("-" + t)
                spans.append((a, m.end()))
                continue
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


def _minus_at(src: str, i: int) -> int | None:
    """Where the minus sign of the number at src[i] is, or None. "18-29", "COVID-19" and
    "Oct. 5 –8" are ranges and names, not negative numbers."""
    j = i - 2 if i >= 2 and src[i - 1] == "$" else i - 1
    if j < 0 or src[j] not in "-−–" or (j > 0 and src[j - 1] not in " \t\n([|:,;="):
        return None
    before = src[max(0, j - 4): j].rstrip()
    return None if before and before[-1].isdigit() else j


def norm(s: str) -> str:
    return tokenize(s).joined


def is_number(w: str) -> bool:
    return bool(re.fullmatch(r"-?\d+(?:\.\d+)?", w))


def is_negation(w: str) -> bool:
    return w in _NEGATIONS or w.endswith("n't")


def _expand(words: list[str]) -> list[str]:
    """Contractions written out, so "don't" and "do not" compare as the same words."""
    out: list[str] = []
    for w in words:
        w = _SHORT.get(w, w)
        w = re.sub(r"n't$", " not", w) if w.endswith("n't") else re.sub(r"'(re|ve|ll)$", lambda m: {
            "re": " are", "ve": " have", "ll": " will"}[m[1]], w)
        out += w.split()
    return out


def _swapped(mine: set[str], theirs: set[str]) -> bool:
    """Each side has a content word the other lacks, and they aren't forms of one word."""
    a, b = mine - _FUNCTION, theirs - _FUNCTION
    a, b = ({w for w in x if not any(w[:5] == o[:5] or fuzz.ratio(w, o) >= 80 for o in y)} for x, y in ((a, b), (b, a)))
    return bool(a and b)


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
               "altered" if problems and score >= 70 else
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
    end = max(min(b, a + last.b + last.size + (len(q) - last.a - last.size)), start + 1)
    # A common word ("the") can line up with the wrong copy, so try the windows around this one.
    want = " ".join(q)
    near = [(x, y) for x in range(max(0, start - 2), start + 3) for y in range(end - 4, min(len(src), end + 4) + 1) if y > x]
    return max(near, key=lambda w: (fuzz.ratio(want, " ".join(src[w[0]:w[1]])), -abs(w[0] - start) - abs(w[1] - end)))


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
        long_mine, long_theirs = _expand(mine), _expand(theirs)
        changed = set(long_mine) ^ set(long_theirs)
        kind = (None if long_mine == long_theirs else
                "a number" if any(is_number(w) for w in changed) else
                "a negation" if any(is_negation(w) for w in changed) else
                "the meaning" if changed & _DIRECTION else
                "a word" if _swapped(set(long_mine), set(long_theirs)) else None)
        if kind:
            d["_problem"] = (f"The quote changes {kind}: it has {d['quote'] or 'nothing'!r} where the source "
                             f"has {d['source'] or 'nothing'!r}.")
        out.append(d)
    return out


# ---------------------------------------------------------------- claims: numbers
_YEAR = re.compile(r"(?:19|20)\d\d")
_SCALES = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9, "b": 1e9,
           "trillion": 1e12}
# "[page 61]" (our own marker) and "Page 2 / 45" would make every small number look sourced.
_PAGE_NO = re.compile(r"\[page \d+\]|\bpage\s+\d+(?:\s*(?:/|of)\s*\d+)?", re.IGNORECASE)


@dataclass(frozen=True)
class Quantity:
    text: str  # as written, e.g. "1.2 million"
    value: float
    scale: float
    decimals: int
    unit: str  # percent | money | "" (a table cell rarely says)
    negative: bool


def quantities(s: str) -> list[Quantity]:
    toks = tokenize(s)
    out = []
    for i, (w, (a, b)) in enumerate(zip(toks.words, toks.spans)):
        if not is_number(w):
            continue
        nxt = toks.words[i + 1] if i + 1 < len(toks.words) else ""
        gap = toks.spans[i + 1][0] - b if nxt else 99
        scale = _SCALES.get(nxt, 1.0) if (len(nxt) > 2 and gap <= 2) or gap == 0 else 1.0
        end = toks.spans[i + 1][1] if scale != 1.0 or (nxt == "percent" and gap <= 1) else b
        digits = w.lstrip("-")
        out.append(Quantity(_squash(s[a:end]), float(digits) * scale, scale, len(digits.partition(".")[2]),
                            "percent" if nxt in ("percent", "percentage", "pct") else
                            "money" if a and s[a - 1] == "$" or s[a:b].startswith(("-$", "−$")) else "", w[0] == "-"))
    return out


def _worth_checking(q: Quantity) -> bool:
    """No bare "one", and no years (dates are checked apart)."""
    year = _YEAR.fullmatch(q.text) and not q.unit and q.scale == 1.0
    return not year and (any(c.isdigit() for c in q.text) or q.value >= 10)


def _shares(words: list[str]) -> dict[float, str]:
    """Shares the source says in words, as percentages: "6 in 10" -> 60, "two-thirds" -> 67."""
    out: dict[float, str] = {}
    text = " ".join(words)
    for m in re.finditer(r"\b(\d+) (?:in|out of) (?:every )?(\d+)\b", text):
        if 0 < int(m[1]) < int(m[2]) <= 100:
            out.setdefault(int(100 * int(m[1]) / int(m[2]) + 0.5), m[0])
    for pat, v in ((r"2 thirds", 67), (r"(?:1|a) third", 33), (r"half", 50), (r"3 quarters", 75), (r"(?:1|a) quarter", 25)):
        if m := re.search(rf"\b{pat}\b", text):
            out.setdefault(v, m[0])
    return out


def _fits(q: Quantity, s: Quantity) -> bool:
    return not q.unit or not s.unit or q.unit == s.unit


def check_numbers(claim: str, text: str) -> dict[str, Any]:
    """Each number of a claim: found in the source (same value and unit), a rounding of one,
    the same share said in words, calculated from the claim's other numbers, or missing."""
    text = _PAGE_NO.sub(lambda m: " " * len(m[0]), text)
    have = quantities(text)
    by_value: dict[float, list[Quantity]] = {}
    for h in have:
        by_value.setdefault(h.value, []).append(h)
    shares: dict[float, str] | None = None
    found: list[Quantity] = []
    rest: list[Quantity] = []
    out: dict[str, Any] = {"found": [], "missing": [], "rounded": {}, "restated": {}, "calculated": {}, "check_sign": {}}
    for q in dict.fromkeys(q for q in quantities(claim) if _worth_checking(q)):
        same = [h for h in by_value.get(q.value, []) if _fits(q, h)]
        if same:
            found.append(q)
            out["found"].append(q.text)
            if all(h.negative != q.negative for h in same):
                out["check_sign"][q.text] = same[0].text
            continue
        near = next((h for h in have if h.value != q.value and _fits(q, h) and (h.decimals > q.decimals or q.scale > 1)
                     and int(h.value / q.scale * 10**q.decimals + 0.5) == round(q.value / q.scale * 10**q.decimals)), None)
        if near:
            out["rounded"][q.text] = near.text
            continue
        if q.unit == "percent":
            shares = _shares(tokenize(text).words) if shares is None else shares
            if hit := shares.get(q.value) or (shares.get(67) if q.value == 66 else None):
                out["restated"][q.text] = hit
                continue
        rest.append(q)
    for q in rest:
        pair = next(((a, b, op) for i, a in enumerate(found) for b in found[i + 1:] for op in "-+"
                     if abs(abs(a.value - b.value if op == "-" else a.value + b.value) - q.value) < 1e-6), None)
        if pair:
            hi, lo = sorted(pair[:2], key=lambda x: -x.value)
            out["calculated"][q.text] = f"{hi.text} {pair[2]} {lo.text}"
        else:
            out["missing"].append(q.text)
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


# ---------------------------------------------------------------- claims: who and when
_TITLES = set("dr mr mrs ms miss prof professor sen senator rep representative congressman congresswoman president gov "
              "governor ceo chief director secretary justice judge sir mayor chairman chair founder".split())
_ORG_WORDS = set("center centre institute university college party group poll polls polling research foundation association "
                 "company inc corp committee department agency council school times post news project initiative lab labs "
                 "coalition alliance fund network society union".split())
# Capitalized before a surname only because a sentence starts there: "But Doe said".
_OPENERS = _FUNCTION | set("when if yet however today meanwhile instead still because although after before later".split())


def check_speaker(speaker: str, text: str, quote_offset: int | None) -> dict[str, Any]:
    """Is the person (or organization) named near the quote, elsewhere, or not at all?"""
    src = text.replace("’", "'")
    raw = re.findall(r"[^\W_][\w'&-]*", speaker.replace("’", "'").split(",")[0])
    words = raw[next((i for i, w in enumerate(raw) if w.lower() not in _TITLES), 0):]
    if not words:
        return {"verdict": "no_name"}
    org = len(words) > 1 and any(w.lower() in _ORG_WORDS | {"for", "of"} for w in words)
    gap = r"\W+" if org else r"\W+(?:[\w'-]+\W+)?"  # a person's middle name or initial may be there or not
    ends = words if org or len(words) < 3 else [words[0], words[-1]]
    full = re.compile(r"\b" + gap.join(map(re.escape, ends)) + r"\b", re.IGNORECASE)
    hits = [m.span() for m in full.finditer(src)]
    others: Counter[str] = Counter()
    if org:
        if words[-1].lower() in _ORG_WORDS and words[0].lower() not in _ORG_WORDS | _FUNCTION:  # "Pew" for Pew Research Center
            hits += [m.span() for m in re.finditer(rf"\b{re.escape(words[0])}\b", src)]
        initials = "".join(w[0] for w in words if w[0].isupper() or w.isupper())
        if len(initials) >= 3:
            hits += [m.span() for m in re.finditer(rf"\b{initials}\b", src)]
    elif len(words) > 1:
        first = words[0].lower()
        bare = []
        for m in re.finditer(rf"\b{re.escape(words[-1])}\b", src, re.IGNORECASE):
            p = re.search(r"([^\W\d_][\w'-]*)\.?\s+(?:[A-Z]\.\s+)?$", src[max(0, m.start() - 40): m.start()])
            before = p[1] if p else ""
            low = before.lower()
            if not before[:1].isupper() or low in _TITLES | _OPENERS:
                bare.append(m.span())
            elif low[:3] == first[:3] or (min(len(low), len(first)) == 1 and low[0] == first[0]):  # Sam/Samuel, J./Jane
                hits.append(m.span())
            else:
                others[f"{before} {m[0]}"] += 1
        if hits or not others:  # "Doe said" is about the full name used elsewhere, or the only Doe there is
            hits += bare
        else:
            name = others.most_common(1)[0][0]
            return {"verdict": "different_person_in_source", "source_names": name,
                    "note": f"The source has {name!r}, not {' '.join(words)!r}. Check the name before crediting anyone."}
    if not hits:
        return {"verdict": "not_named_in_source", "note": "The source doesn't mention this name. Don't attribute it."}
    if quote_offset is None:
        a, b = min(hits)
        return {"verdict": "named_in_source", "snippet": _around(text, a, b), "note": ""}
    a, b = min(hits, key=lambda h: abs(h[0] - quote_offset))
    if quote_offset - 800 <= a <= quote_offset + 1200:
        return {"verdict": "named_near_quote", "snippet": _around(text, a, b),
                "note": "Read the snippet: being named nearby doesn't prove they said it."}
    return {"verdict": "named_elsewhere_in_source", "snippet": _around(text, a, b),
            "note": "Check who the source credits with these words."}


def _around(text: str, a: int, b: int, n: int = 160) -> str:
    return _squash(text[max(0, a - n): b + n])


_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]
# Exact names and abbreviations: "declined 8 points" isn't December 8.
_MONTH_RE = [rf"\b(?:{m}|{m[:3]}|{m[:4]})\b\.?" for m in _MONTHS]


def parse_date(s: str) -> tuple[int | None, int | None, int | None]:
    """(year, month, day) from "2026-10-08", "October 8, 2026", "8 Oct 2026", "Oct 2026", "2026"."""
    s = s.strip().lower()
    if m := re.search(r"\b(\d{4})-(\d{1,2})(?:-(\d{1,2}))?\b", s):
        return int(m[1]), int(m[2]), int(m[3]) if m[3] else None
    if m := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b", s):
        y = int(m[3])
        return y + 2000 if y < 100 else y, int(m[1]), int(m[2])
    year = int(m[0]) if (m := _YEAR.search(s)) else None
    month = next((i + 1 for i, rx in enumerate(_MONTH_RE) if re.search(rx, s)), None)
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
    found = _find_day(y, mo, d, text) if mo and d else _find_month(y, mo, text)
    if found["verdict"] == "date_in_source_without_year" and published and parse_date(published)[0] == y:
        found = {"verdict": "date_in_source", "snippet": found["snippet"]}  # news stories leave out the current year
    if published:
        found["published"] = published
    return found


def _find_month(y: int | None, mo: int | None, text: str) -> dict[str, Any]:
    if mo and y:
        rx = rf"{_MONTH_RE[mo - 1]}(?:\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*[-–—]\s*\d{{1,2}})?)?,?\s+{y}\b|\b{y}-{mo:02d}\b"
    else:
        rx = _MONTH_RE[mo - 1] if mo else rf"\b{y}\b"
    m = re.search(rx, text, re.IGNORECASE)
    return ({"verdict": "date_in_source", "snippet": _around(text, m.start(), m.end())} if m
            else {"verdict": "date_not_in_source"})


def _find_day(y: int | None, mo: int, d: int, text: str) -> dict[str, Any]:
    """A day in the text, with the right year next to it. Field dates count: "October 5-9"."""
    if y and (m := re.search(rf"\b{y}-{mo:02d}-{d:02d}|\b0?{mo}/0?{d}/(?:{y}|{y % 100:02d})\b", text)):
        return {"verdict": "date_in_source", "snippet": _around(text, m.start(), m.end())}
    name, day = _MONTH_RE[mo - 1], r"(\d{1,2})(?:st|nd|rd|th)?\b"
    rx = re.compile(rf"{name}\s+{day}(?:\s*[-–—]\s*{day})?|\b{day}\s+(?:of\s+)?{name}", re.IGNORECASE)
    best: tuple[int, dict[str, Any]] = (0, {"verdict": "date_not_in_source"})
    for m in rx.finditer(text):
        a, b = int(m[1] or m[3]), int(m[2] or 0)
        inside = b and a < d < b
        if d not in (a, b) and not inside:
            continue
        after = re.match(r"(?:\s*[-–—]\s*[A-Za-z]{3,9}\.?\s+\d{1,2})?,?\s+((?:19|20)\d\d)\b", text[m.end(): m.end() + 30])
        snippet = _around(text, m.start(), m.end())
        if y and after and int(after[1]) != y:
            rank, got = 1, {"verdict": "different_year_in_source", "snippet": snippet,
                            "note": f"The source gives this day in {after[1]}, not {y}."}
        elif y and not after:
            rank, got = 2, {"verdict": "date_in_source_without_year", "snippet": snippet,
                            "note": f"The source gives the day but not the year here. Make sure it's {y}."}
        elif inside:
            rank, got = 3, {"verdict": "inside_a_date_range", "snippet": snippet,
                            "note": "The source gives a range of days. Give the range."}
        else:
            return {"verdict": "date_in_source", "snippet": snippet}
        if rank > best[0]:
            best = (rank, got)
    return best[1]


# ---------------------------------------------------------------- where in the document
def locate(positions: list[tuple[int, Any]]) -> Callable[[int], Any]:
    """positions = sorted [(char offset, label)]; returns offset -> label in force there."""
    starts = [p for p, _ in positions]

    def at(offset: int | None) -> Any:
        if offset is None or not starts or offset < starts[0]:
            return None
        return positions[bisect_right(starts, offset) - 1][1]

    return at
