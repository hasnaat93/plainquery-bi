"""Business-term resolver.

`resolve_question` is what the agent LOOP calls on the user's question before the first model step
(server side, not optional). `resolve_terms` backs the `resolve_terms` tool for the model.
Both use the same matching code (synonyms and the `ambiguity` block of metrics.yaml).
Relative time phrases ("last month", "Q3 2026", "last quarter") resolve against the as-of date of
the semantic model, never against the clock.

Matching works on word stems (a trailing plural "s" is ignored) and always takes the longest phrase
first, so "pickup rate" is one metric term and is never split into "pickup" plus "rate". Words that
mean more than one metric ("active lockers", "volume", ...) come from the `ambiguity` block. They
are not flagged when the question also names one of their candidate metrics with a full phrase
(two or more words, such as "pickup rate").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from plainquery.semantic.contracts import (
    ClarifyOption,
    ResolveResult,
    TermMatch,
    TermResolution,
    TimeHint,
)
from plainquery.semantic.loader import semantic
from plainquery.semantic.models import AmbiguityDef, SemanticModel

# ---- text ---------------------------------------------------------------------------------------


def _stem(tok: str) -> str:
    if len(tok) > 3 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


@dataclass(frozen=True)
class _Token:
    surface: str
    stem: str


def _tokens(text: str) -> list[_Token]:
    return [_Token(w, _stem(w)) for w in re.findall(r"[a-z0-9]+", text.lower())]


def stems(text: str) -> tuple[str, ...]:
    return tuple(t.stem for t in _tokens(text))


# ---- the phrase index ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    kind: Literal["metric", "dimension"]
    id: str
    name: str


@dataclass(frozen=True)
class _Hit:
    start: int  # token index, inclusive
    end: int  # token index, exclusive
    entry: _Entry | None = None
    ambiguity: AmbiguityDef | None = None


def build_index(model: SemanticModel) -> dict[tuple[str, ...], list[_Entry]]:
    index: dict[tuple[str, ...], list[_Entry]] = {}

    def add(phrase: str, entry: _Entry) -> None:
        key = stems(phrase)
        if key and entry not in index.setdefault(key, []):
            index[key].append(entry)

    for m in model.metrics:
        e = _Entry("metric", m.id, m.name)
        for p in (m.name, m.id.replace("_", " "), *m.synonyms):
            add(p, e)
    for dim_id, d in model.dimensions.items():
        if d.internal:
            continue
        e = _Entry("dimension", dim_id, d.label)
        for p in (d.label, dim_id.replace("_", " "), *d.synonyms):
            add(p, e)
    return index


def pattern_regex(pattern: str) -> re.Pattern[str]:
    """Regex over a space-joined stem string. `*` means zero to three other words."""
    words = pattern.lower().replace("-", " ").split()
    if not words or words[0] == "*" or words[-1] == "*":
        raise ValueError(f"ambiguity pattern {pattern!r} must start and end with a word")
    out = r"(?<!\S)"
    for i, w in enumerate(words):
        if w == "*":
            out += r"(?:\S+ ){0,3}"
        else:
            out += re.escape(_stem(w)) + (" " if i < len(words) - 1 else "")
    return re.compile(out + r"(?!\S)")


def _ambiguity_hits(toks: list[_Token], model: SemanticModel) -> list[_Hit]:
    joined = " ".join(t.stem for t in toks)
    starts: list[int] = []
    pos = 0
    for t in toks:
        starts.append(pos)
        pos += len(t.stem) + 1

    def token_at(char: int) -> int:
        idx = 0
        for i, s in enumerate(starts):
            if s <= char:
                idx = i
        return idx

    hits: list[_Hit] = []
    for a in model.ambiguity:
        for pattern in (a.term, *a.aliases):
            for m in pattern_regex(pattern).finditer(joined):
                hits.append(_Hit(token_at(m.start()), token_at(m.end() - 1) + 1, ambiguity=a))
    return hits


def _scan(text: str, model: SemanticModel) -> tuple[list[_Token], list[_Hit]]:
    """All non-overlapping hits in reading order. Ambiguity words win, then longest phrase first."""
    toks = _tokens(text)
    taken = [False] * len(toks)
    hits: list[_Hit] = []

    amb = sorted(_ambiguity_hits(toks, model), key=lambda h: (h.start, -(h.end - h.start)))
    for h in amb:
        if not any(taken[h.start : h.end]):
            hits.append(h)
            for i in range(h.start, h.end):
                taken[i] = True

    index = build_index(model)
    longest = max((len(k) for k in index), default=1)
    i = 0
    while i < len(toks):
        if taken[i]:
            i += 1
            continue
        for n in range(min(longest, len(toks) - i), 0, -1):
            span = tuple(t.stem for t in toks[i : i + n])
            if span in index and not any(taken[i : i + n]):
                entries = index[span]
                for e in entries:
                    hits.append(_Hit(i, i + n, entry=e))
                for j in range(i, i + n):
                    taken[j] = True
                i += n
                break
        else:
            i += 1
    hits.sort(key=lambda h: (h.start, h.end))
    return toks, hits


# ---- time phrases -------------------------------------------------------------------------------

_MONTHS = {
    name: i + 1
    for i, name in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ]
    )
}
_MONTHS["sept"] = 9
_MONTH_ABBR = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_ORDINALS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
}
# Every month spelling that is safe next to a day or a year. "may" is a word, so it is excluded
# from the abbreviation forms (the full name is still matched when a year or day is written).
_MONTH_WORDS = "|".join([*_MONTHS, *_MONTH_ABBR])
_MONTH_NUMBER = {**_MONTHS, **_MONTH_ABBR}
_NUMBER_WORDS = {
    w: i + 1
    for i, w in enumerate(
        ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven"]
    )
}
_NUMBER_WORDS["twelve"] = 12


# A year written as a number ("2025", "FY2025", the semantic model has no fiscal calendar, so FY is
# the calendar year) or relative to the as-of date ("last year", "this year").
_REL_YEAR = r"(?:last|previous|prior|this|current)\s+year"
_YEAR = rf"((?:fy\s*)?20\d\d|{_REL_YEAR})\b"


def _year_value(text: str, as_of: date) -> int:
    word = text.strip()
    if word[0].isalpha() and not word.startswith("fy"):
        return as_of.year - 1 if word.split()[0] in ("last", "previous", "prior") else as_of.year
    return int(word.removeprefix("fy").strip())


def _add_months(first_of_month: date, n: int) -> date:
    years, month0 = divmod(first_of_month.month - 1 + n, 12)
    return date(first_of_month.year + years, month0 + 1, 1)


def _quarter_range(year: int, q: int) -> tuple[date, date]:
    start = date(year, 3 * (q - 1) + 1, 1)
    return start, _add_months(start, 3)


def _month_floor(d: date) -> date:
    return date(d.year, d.month, 1)


def _quarter_floor(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def time_hints(text: str, as_of: date) -> list[TimeHint]:
    """Relative and absolute time phrases in `text`, resolved against `as_of`, in reading order."""
    found: list[tuple[int, TimeHint]] = []
    spans: list[tuple[int, int]] = []
    low = text.lower()
    source = text if len(text) == len(low) else low  # keep the written case in `phrase`

    def free(m: re.Match[str]) -> bool:
        return not any(m.start() < e and s < m.end() for s, e in spans)

    def take(m: re.Match[str], start: date, end: date) -> None:
        spans.append(m.span())
        phrase = source[m.start() : m.end()].strip()
        found.append(
            (m.start(), TimeHint.model_validate({"phrase": phrase, "from": start, "to": end}))
        )

    def yr(txt: str) -> int:
        return _year_value(txt, as_of)

    # Longer written forms first, so their year is never read again as a bare or relative year:
    # "third quarter of 2026", "first half of last year", "H2 2026", "Q1 last year".
    ordinal_words = "|".join(_ORDINALS)
    for m in re.finditer(rf"\b({ordinal_words})\s+quarter\s+(?:(?:of|in)\s+)?{_YEAR}", low):
        if free(m):
            take(m, *_quarter_range(yr(m.group(2)), _ORDINALS[m.group(1)]))
    for m in re.finditer(rf"\b(?:last|final)\s+(quarter|half)\s+(?:of|in)\s+{_YEAR}", low):
        if free(m):
            if m.group(1) == "quarter":
                take(m, *_quarter_range(yr(m.group(2)), 4))
            else:
                take(m, date(yr(m.group(2)), 7, 1), date(yr(m.group(2)) + 1, 1, 1))
    half_res = (
        (rf"\b(first|second|1st|2nd)\s+half\s+(?:(?:of|in)\s+)?{_YEAR}", False),
        (rf"\bh([12])\s*(?:(?:of|in)\s+|-|,\s*)?{_YEAR}", True),
        (r"\b((?:fy\s*)?20\d\d)\s*-?\s*h([12])\b", True),
    )
    for pos, (pattern, numeric) in enumerate(half_res):
        for m in re.finditer(pattern, low):
            if not free(m):
                continue
            year_txt, half_txt = (m.group(1), m.group(2)) if pos == 2 else (m.group(2), m.group(1))
            half = int(half_txt) if numeric else _ORDINALS[half_txt]
            start = date(yr(year_txt), 6 * (half - 1) + 1, 1)
            take(m, start, _add_months(start, 6))

    def take_day(m: re.Match[str], year: int, month: int, day: int) -> None:
        try:
            d = date(year, month, day)
        except ValueError:
            return
        take(m, d, d + timedelta(days=1))

    for m in re.finditer(r"\b(20\d\d)-(\d\d)-(\d\d)\b", low):
        if free(m):
            take_day(m, int(m.group(1)), int(m.group(2)), int(m.group(3)))
    for m in re.finditer(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_WORDS})\.?,?\s+(20\d\d)\b", low
    ):
        if free(m):
            take_day(m, int(m.group(3)), _MONTH_NUMBER[m.group(2)], int(m.group(1)))
    for m in re.finditer(
        rf"\b({_MONTH_WORDS})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", low
    ):
        if free(m):
            take_day(m, int(m.group(3)), _MONTH_NUMBER[m.group(1)], int(m.group(2)))
    # "Jan-Mar 2026", "January to March 2026": one range, both ends included.
    for m in re.finditer(
        rf"\b({_MONTH_WORDS})\.?\s*(?:-|\u2013|to|through|until)\s*({_MONTH_WORDS})\.?\s+(20\d\d)\b",
        low,
    ):
        first_month, last_month = _MONTH_NUMBER[m.group(1)], _MONTH_NUMBER[m.group(2)]
        if free(m) and first_month <= last_month:
            start = date(int(m.group(3)), first_month, 1)
            take(m, start, _add_months(start, last_month - first_month + 1))
    # An abbreviated month needs its year: "Dec 2025" (the full names are handled further down).
    for m in re.finditer(rf"\b({'|'.join(_MONTH_ABBR)})\.?\s+(20\d\d)\b", low):
        if free(m):
            start = date(int(m.group(2)), _MONTH_ABBR[m.group(1)], 1)
            take(m, start, _add_months(start, 1))

    # Quarters with a year: "Q3 2026", "Q3 of 2026", "Q3 FY2026", "Q3 last year", "Q3 '25",
    # "2026 Q3", and the year first: "last year's Q3".
    for m in re.finditer(rf"\bq([1-4])\s*(?:(?:of|in)\s+|-|,\s*)?{_YEAR}", low):
        if free(m):
            take(m, *_quarter_range(yr(m.group(2)), int(m.group(1))))
    for m in re.finditer(r"\bq([1-4])\s*['\u2019]\s*(\d\d)\b", low):
        if free(m):
            take(m, *_quarter_range(2000 + int(m.group(2)), int(m.group(1))))
    for m in re.finditer(r"\b((?:fy\s*)?20\d\d)\s*-?\s*q([1-4])\b", low):
        if free(m):
            take(m, *_quarter_range(yr(m.group(1)), int(m.group(2))))
    rel_first = rf"\b({_REL_YEAR})(?:['\u2019]s)?,?\s+(?:in\s+|during\s+)?"
    for m in re.finditer(rel_first + r"q([1-4])\b", low):
        if free(m):
            take(m, *_quarter_range(yr(m.group(1)), int(m.group(2))))
    for m in re.finditer(rel_first + r"h([12])\b", low):
        if free(m):
            start = date(yr(m.group(1)), 6 * (int(m.group(2)) - 1) + 1, 1)
            take(m, start, _add_months(start, 6))
    for m in re.finditer(rel_first + r"(" + "|".join(_MONTHS) + r")\b", low):
        if free(m) and not (m.group(2) == "may" and "in" not in m.group(0).split()):
            start = date(yr(m.group(1)), _MONTHS[m.group(2)], 1)
            take(m, start, _add_months(start, 1))
    # A month with its year, written or relative: "October 2026", "March of last year". The month
    # without a year is handled after the relative phrases below.
    month_year_re = (
        r"(?:(?:in|during|for|of|since)\s+)?\b("
        + "|".join(_MONTHS)
        + rf")\b\s+(?:(?:of|in)\s+)?{_YEAR}"
    )
    for m in re.finditer(month_year_re, low):
        if free(m):
            start = date(yr(m.group(2)), _MONTHS[m.group(1)], 1)
            take(m, start, _add_months(start, 1))
    explicit_years = [(m.start(), int(m.group(1))) for m in re.finditer(r"\b(20\d\d)\b", low)]
    # A bare quarter ("Q2") takes the year of the nearest year written in the question.
    for m in re.finditer(r"\bq([1-4])\b", low):
        if free(m):
            year = as_of.year
            if explicit_years:
                year = min(explicit_years, key=lambda p: abs(p[0] - m.start()))[1]
            take(m, *_quarter_range(year, int(m.group(1))))

    for m in re.finditer(r"\b(?:last|previous|prior)\s+quarter\b(?!\s+of\s+the\s+year)", low):
        if free(m):
            this_q = _quarter_floor(as_of)
            take(m, _add_months(this_q, -3), this_q)
    for m in re.finditer(r"\b(?:this|current)\s+quarter\b", low):
        if free(m):
            this_q = _quarter_floor(as_of)
            take(m, this_q, _add_months(this_q, 3))

    # "last 6 months": whole months before the as-of month. Days and weeks roll back from as-of.
    for m in re.finditer(
        r"\b(?:last|past|previous)\s+(\d+|"
        + "|".join(_NUMBER_WORDS)
        + r")\s+(month|quarter|year|week|day)s?\b",
        low,
    ):
        if not free(m):
            continue
        n = int(m.group(1)) if m.group(1).isdigit() else _NUMBER_WORDS[m.group(1)]
        unit = m.group(2)
        if n < 1:
            continue
        if unit == "month":
            end = _month_floor(as_of)
            take(m, _add_months(end, -n), end)
        elif unit == "quarter":
            end = _quarter_floor(as_of)
            take(m, _add_months(end, -3 * n), end)
        elif unit == "year":
            take(m, date(as_of.year - n, 1, 1), date(as_of.year, 1, 1))
        else:
            days = n * (7 if unit == "week" else 1)
            take(m, as_of - timedelta(days=days), as_of)

    for m in re.finditer(r"\b(?:last|previous)\s+month\b", low):
        if free(m):
            end = _month_floor(as_of)
            take(m, _add_months(end, -1), end)
    for m in re.finditer(r"\b(?:this|current)\s+month\b", low):
        if free(m):
            start = _month_floor(as_of)
            take(m, start, _add_months(start, 1))
    for m in re.finditer(r"\b(?:last|previous)\s+year\b", low):
        if free(m):
            take(m, date(as_of.year - 1, 1, 1), date(as_of.year, 1, 1))
    for m in re.finditer(r"\b(?:this|current)\s+year\b|\byear[- ]to[- ]date\b|\bytd\b", low):
        if free(m):
            if m.group(0).endswith("year"):
                take(m, date(as_of.year, 1, 1), date(as_of.year + 1, 1, 1))
            else:
                take(m, date(as_of.year, 1, 1), as_of)
    for m in re.finditer(r"\blast\s+week\b", low):
        if free(m):
            this_monday = as_of - timedelta(days=as_of.weekday())
            take(m, this_monday - timedelta(days=7), this_monday)
    for m in re.finditer(r"\byesterday\b", low):
        if free(m):
            take(m, as_of - timedelta(days=1), as_of)

    # A month without a year: "in July". "may" needs a preposition. The year is the latest one in
    # which that month is complete.
    month_re = r"(?:(in|during|for|of|since)\s+)?\b(" + "|".join(_MONTHS) + r")\b"
    for m in re.finditer(month_re, low):
        name, prep = m.group(2), m.group(1)
        if (name == "may" and not prep) or not free(m):
            continue
        month = _MONTHS[name]
        y = as_of.year
        if date(y, month, 1) >= _month_floor(as_of):
            y -= 1
        start = date(y, month, 1)
        take(m, start, _add_months(start, 1))

    # A year is a hint only after a preposition that means "during": a bare "of 2026" is never one.
    for m in re.finditer(r"\b(?:in|during|for|throughout|across)\s+(20\d\d)\b", low):
        # "Q3 in 2026" is the quarter, not the whole year: skip a year right next to another phrase.
        beside = any(-4 <= m.start() - e <= 4 or -4 <= s - m.end() <= 4 for s, e in spans)
        if free(m) and not beside:
            year = int(m.group(1))
            take(m, date(year, 1, 1), date(year + 1, 1, 1))

    found.sort(key=lambda p: p[0])
    out: list[TimeHint] = []
    for _, h in found:
        if not any(o.from_ == h.from_ and o.to == h.to for o in out):
            out.append(h)
    return out


# ---- resolutions --------------------------------------------------------------------------------


def _ambiguous_resolution(a: AmbiguityDef, model: SemanticModel, term: str) -> TermResolution:
    names = {m.id: m.name for m in model.metrics}
    return TermResolution(
        term=term,
        matches=[
            TermMatch(kind="metric", id=o.metric_id, name=names[o.metric_id]) for o in a.options
        ],
        ambiguous=True,
        options=[ClarifyOption(label=o.label, metric_id=o.metric_id) for o in a.options],
        note=a.question,
    )


def _resolutions(text: str, model: SemanticModel) -> list[TermResolution]:
    toks, hits = _scan(text, model)
    # Only a multi-word metric phrase settles an ambiguous word. A single word such as
    # "deposits" or "pickup" is too loose: "usage vs deposits" still needs a question.
    direct_metric_ids = {
        h.entry.id for h in hits if h.entry and h.entry.kind == "metric" and h.end - h.start >= 2
    }

    def surface(h: _Hit) -> str:
        return " ".join(t.surface for t in toks[h.start : h.end])

    out: list[TermResolution] = []
    seen: set[tuple[str, str]] = set()
    for h in hits:
        if h.ambiguity is not None:
            a = h.ambiguity
            key = ("ambiguity", a.term)
            if key in seen:
                continue
            seen.add(key)
            named = [o.metric_id for o in a.options if o.metric_id in direct_metric_ids]
            if named:
                names = {m.id: m.name for m in model.metrics}
                out.append(
                    TermResolution(
                        term=surface(h),
                        matches=[TermMatch(kind="metric", id=i, name=names[i]) for i in named],
                        note=f"{a.term!r} is settled by the metric named in the question.",
                    )
                )
            else:
                out.append(_ambiguous_resolution(a, model, a.term))
        elif h.entry is not None:
            key = (h.entry.kind, h.entry.id)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                TermResolution(
                    term=surface(h),
                    matches=[TermMatch(kind=h.entry.kind, id=h.entry.id, name=h.entry.name)],
                )
            )
    return out


def resolve_question(question: str, model: SemanticModel | None = None) -> ResolveResult:
    model = model or semantic()
    return ResolveResult(
        as_of=model.as_of,
        terms=_resolutions(question, model),
        time_hints=time_hints(question, model.as_of),
    )


def resolve_terms(terms: list[str], model: SemanticModel | None = None) -> ResolveResult:
    model = model or semantic()
    resolved: list[TermResolution] = []
    hints: list[TimeHint] = []
    for term in terms:
        found = _resolutions(term, model)
        term_hints = time_hints(term, model.as_of)
        for h in term_hints:
            if not any(o.from_ == h.from_ and o.to == h.to for o in hints):
                hints.append(h)
        if not found:
            note = (
                "A time phrase, resolved against the as-of date. See time_hints."
                if term_hints
                else "No governed metric or dimension matches this term. "
                "If the data does not hold it, decline instead of guessing."
            )
            resolved.append(TermResolution(term=term, matches=[], note=note))
            continue
        ambiguous = next((r for r in found if r.ambiguous), None)
        if ambiguous is not None:
            resolved.append(ambiguous.model_copy(update={"term": term}))
            continue
        matches: list[TermMatch] = []
        for r in found:
            matches += [m for m in r.matches if m not in matches]
        resolved.append(TermResolution(term=term, matches=matches))
    return ResolveResult(as_of=model.as_of, terms=resolved, time_hints=hints)
