"""Claim verification (AC11).

    verify_final(final, store, context) -> VerifyResult

Pure and deterministic. It proves that every number in an answer comes from a result set (a cell or
a server-computed derivation), not that the question was answered correctly: the gold set measures
that. The loop turns issues into a repair message naming the exact failing item; after
config.MAX_ANSWER_REPAIRS failed repairs the answer is withheld.

Issue codes: missing_claim, duplicate_claim, unused_claim, bad_ref, non_numeric_ref, unbound_number,
unbound_number_word, unbound_year_or_quarter, unbacked_comparison, bad_chart, text_too_long,
empty_text.

How the text is checked:
  1. Every {id} placeholder needs exactly one claim; every claim must be used.
  2. Each claim ref is resolved against the ResultStore (bounds, column, numeric) and derivations
     (agg, delta) are computed here, never by the model.
  3. Values are formatted by unit (see format_value).
  4. The text with the placeholders cut out is scanned: remaining digit runs, number words and
     year or quarter labels that are not in the question, the trusted definition texts or a trusted
     result label are rejected.
  4b. Every ranking or direction word (lowest, most, rose, fell, higher, ahead, ...) needs a claim of
     the right kind in its own sentence: lowest an argmin, highest an argmax, rose a delta above 0,
     fell a delta below 0. A result label typed by hand in such a sentence must be the label of a
     claim in it.
  4c. sum and mean are refused over ratios and hours, and sum over a result grouped by something
     the metric is not additive over (semantic/metrics.yaml `additive`). Aggregates over a result
     that the query limit cut are refused.
  5. A chart, when drawn, must name a stored result and existing columns.
Only `answer` finals are verified. Clarify and decline carry no result numbers.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, TypeGuard

from pydantic import BaseModel, ConfigDict, Field

from plainquery.agent.schemas import AggRef, CellRef, Claim, DeltaRef, FinalOutput
from plainquery.agent.trace import VerifiedClaim
from plainquery.config import MAX_FINAL_TEXT_CHARS
from plainquery.engine import JsonValue
from plainquery.errors import ToolInputError
from plainquery.semantic.loader import additive_over
from plainquery.tools.results import ResultStore, StoredResult


class VerifyIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    detail: str  # names the failing placeholder, digit run or word


class VerifyContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    texts: list[str] = Field(
        default_factory=list
    )  # definitions and other trusted text shown to the model


class VerifyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    issues: list[VerifyIssue] = Field(default_factory=list)
    rendered_text: str | None = None  # text with placeholders replaced by formatted values
    claims: list[VerifiedClaim] = Field(default_factory=list)


# ---- word lists ---------------------------------------------------------------------------------
def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", text)


_NUMBER_WORDS = _words(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety "
    "hundred hundreds thousand thousands million millions billion billions dozen dozens "
    "percent half halves third thirds fifth fifths tenth tenths "
    "double doubled doubles doubling triple tripled triples tripling twice thrice single "
    "couple pair fourth fourths sixth sixths seventh sevenths eighth eighths ninth ninths "
    "eleventh twelfth twentieth hundredth thousandth halve halved halving quadruple quadruples "
    "quadrupled quadrupling quintuple quintupled once majority minority nearly almost none several"
)
_NUMBER_WORD_RE = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b")
_FOLD_RE = re.compile(
    r"\b((?:two|three|four|five|six|seven|eight|nine|ten|twelve|twenty|thirty|forty|fifty|hundred|"
    r"thousand|million|many|multi)[- ]?fold)\b"
)
# Roman numerals of two or more letters (a lone I or V is a pronoun or a letter). Checked case
# sensitively, after NFKC folding turns the single-character forms into letters.
_ROMAN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=[IVXLCDM]{2,}(?![A-Za-z0-9]))M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})"
    r"(?:IX|IV|V?I{0,3})(?![A-Za-z0-9])"
)
_FRACTION_QUARTER_RE = re.compile(r"\b(?:a|one|three) quarters? of\b|\bquarters of\b")
# Phrases that contain a number word but state no number. Keep this list small.
ALLOWED_PHRASES = (
    "one clarifying question",
    "a single site",
    "a single metric",
    "a single query",
    "counted once",  # the wording of two metric caveats
)

# Ranking and direction words, by what must back them in the same sentence.
#   min, max      an argmin or an argmax claim (a min or max claim when no entity is named)
#   up, down      a delta claim above or below zero (a minus b)
#   higher, lower a delta claim of that sign, or an argmax or an argmin claim
#   any           an argmax, argmin or delta claim (the direction depends on the metric)
_RANK_CLASSES: dict[str, list[str]] = {
    "min": _words("lowest least fewest smallest bottom"),
    "max": _words("highest most largest biggest greatest top"),
    "up": _words(
        "increase increased increases increasing grew grow grows grown growth rose rise rises "
        "risen rising"
    ),
    "down": _words(
        "decrease decreased decreases decreasing fell fall falls fallen falling dropped drop drops "
        "declined decline declines declining"
    ),
    "higher": _words("higher more larger bigger greater"),
    "lower": _words("lower less smaller fewer"),
    "any": _words(
        "best worst better worse improved worsened than strongest weakest leads leading leader "
        "trails trailing ahead behind ranks ranked ranking"
    ),
}
_RANK_CLASS_OF = {w: cls for cls, words in _RANK_CLASSES.items() for w in words}
_RANK_RE = re.compile(r"\b(" + "|".join(sorted(_RANK_CLASS_OF, key=len, reverse=True)) + r")\b")
_RANK_NEEDS = {
    "min": "an argmin claim (or a min claim when no entity is named)",
    "max": "an argmax claim (or a max claim when no entity is named)",
    "up": "a delta claim greater than 0 (a minus b, with a the later or larger value)",
    "down": "a delta claim less than 0 (a minus b, with a the later or smaller value)",
    "higher": "a delta claim greater than 0, or an argmax claim",
    "lower": "a delta claim less than 0, or an argmin claim",
    "any": "an argmax, argmin or delta claim",
}
# Wording that contains a ranking word but ranks nothing.
_NOT_COMPARATIVE = ("most recent", "rather than")

_PLACEHOLDER_RE = re.compile(r"\{([^{}\s]*)\}")
_QUARTER_RE = re.compile(r"(?<![A-Za-z])[Qq]([1-4])(?!\d)")
_YEAR_RE = re.compile(r"(?<!\d)(19\d\d|20\d\d|2100)(?!\d)")
_NUMBER_RUN_RE = re.compile(r"\d+(?:[.,]\d+)*")


class _RefError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


# ---- formatting ---------------------------------------------------------------------------------
def _fix_zero(s: str) -> str:
    """Never show "-0.0"."""
    return s[1:] if s.startswith("-") and not any(c in "123456789" for c in s) else s


def format_value(value: float | int, unit: str | None) -> str:
    """ratio: percent with one decimal ("12.3%"); hours: one decimal; count: thousands separators
    (one decimal when not whole); no unit (run_sql): integers with separators, floats at most two
    decimals."""
    if unit == "ratio":
        return _fix_zero(f"{value * 100:.1f}") + "%"
    if unit == "hours":
        return _fix_zero(f"{value:,.1f}")
    if unit == "count":
        if float(value).is_integer():
            return f"{int(value):,}"
        return _fix_zero(f"{value:,.1f}")
    if isinstance(value, int) or float(value).is_integer():
        return f"{int(value):,}"
    text = _fix_zero(f"{value:,.2f}")
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_delta(
    delta: float | int, unit: str | None, mode: Literal["abs", "pct"], base: float | int
) -> str:
    """pct: percent of the base with one decimal. abs of a ratio column: "N.N percentage points".
    Other abs deltas use the unit's format. Negative values keep their minus sign."""
    if mode == "pct":
        return _fix_zero(f"{delta / base * 100:.1f}") + "%"
    if unit == "ratio":
        return _fix_zero(f"{delta * 100:.1f}") + " percentage points"
    return format_value(delta, unit)


# ---- reference resolution -----------------------------------------------------------------------
def _is_number(v: JsonValue) -> TypeGuard[int | float]:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def _result(store: ResultStore, result_id: str, who: str) -> StoredResult:
    try:
        return store.get(result_id)
    except ToolInputError:
        raise _RefError("bad_ref", f"{who}: unknown result_id {result_id!r}") from None


def _column_values(r: StoredResult, column: str, who: str) -> list[JsonValue]:
    try:
        return r.column_values(column)
    except ToolInputError as e:
        raise _RefError("bad_ref", f"{who}: {e.message}") from None


def _cell(ref: CellRef, store: ResultStore, who: str) -> tuple[float | int, str | None]:
    r = _result(store, ref.result_id, who)
    try:
        value = r.cell(ref.row, ref.column)
    except ToolInputError as e:
        raise _RefError("bad_ref", f"{who}: {e.message}") from None
    if not _is_number(value):
        raise _RefError(
            "non_numeric_ref",
            f"{who}: {ref.result_id} row {ref.row} column {ref.column!r} is not a number ({value!r})",
        )
    return value, r.unit_by_column.get(ref.column)


def _check_addable(r: StoredResult, ref: AggRef, unit: str | None, who: str) -> None:
    """sum and mean are refused where the figure would be wrong: over a ratio or hours column, and
    a sum over groups that can share a member (distinct lockers by carrier, a snapshot by month)."""
    if ref.fn not in ("sum", "mean"):
        return
    own = "ask for the overall value as its own run_metric call (without the dimension), or cite one cell"
    if unit in ("ratio", "hours"):
        raise _RefError(
            "bad_ref",
            f"{who}: {ref.fn} of {ref.column!r}, a {unit} column, is not a valid figure; {own}",
        )
    if ref.fn != "sum" or r.metric_ref is None or ref.column != r.metric_ref.id or len(r.rows) < 2:
        return
    rule = additive_over(r.metric_ref.id, unit)
    if rule is True:
        return
    groups = [c.name for c in r.columns if c.name not in r.unit_by_column]
    needed = {"time" if g == "period" else g for g in groups}
    if rule is False or not needed <= rule:
        raise _RefError(
            "bad_ref",
            f"{who}: {ref.column!r} cannot be added across {', '.join(groups)}, because the same "
            f"member can be in more than one group; {own}",
        )


def _agg(ref: AggRef, store: ResultStore, who: str) -> str:
    r = _result(store, ref.result_id, who)
    values = _column_values(r, ref.column, who)
    if r.truncated:
        raise _RefError(
            "bad_ref",
            f"{who}: result {ref.result_id} is truncated, so {ref.fn} over it would be wrong",
        )
    unit = r.unit_by_column.get(ref.column)
    _check_addable(r, ref, unit, who)
    if ref.fn == "count":
        return format_value(sum(v is not None for v in values), "count")
    present = [v for v in values if v is not None]
    if not present:
        raise _RefError("non_numeric_ref", f"{who}: column {ref.column!r} has no values")
    for v in present:
        if not _is_number(v):
            raise _RefError(
                "non_numeric_ref", f"{who}: column {ref.column!r} holds a non-number ({v!r})"
            )
    if ref.fn in ("argmax", "argmin"):
        if not ref.label_column:
            raise _RefError("bad_ref", f"{who}: {ref.fn} needs label_column")
        labels = _column_values(r, ref.label_column, who)
        pairs: list[tuple[float, JsonValue]] = [
            (float(v), labels[i]) for i, v in enumerate(values) if _is_number(v)
        ]
        best = (max if ref.fn == "argmax" else min)(p[0] for p in pairs)
        label = next(lab for v, lab in pairs if v == best)  # ties: the first row
        if label is None:
            raise _RefError("bad_ref", f"{who}: the label at the {ref.fn} row is empty")
        return str(label)
    numbers: list[float] = [float(v) for v in present if _is_number(v)]
    whole = all(isinstance(v, int) for v in present)
    result: float | int
    if ref.fn == "max":
        result = max(numbers)
    elif ref.fn == "min":
        result = min(numbers)
    elif ref.fn == "sum":
        result = sum(numbers)
    else:
        result = sum(numbers) / len(numbers)
    if whole and ref.fn != "mean":
        result = int(result)
    return format_value(result, unit)


def _delta(ref: DeltaRef, store: ResultStore, who: str) -> tuple[str, float]:
    a, ua = _cell(ref.a, store, who)
    b, ub = _cell(ref.b, store, who)
    if ua != ub:
        raise _RefError("bad_ref", f"{who}: the two cells have different units ({ua} and {ub})")
    if ref.mode == "pct" and b == 0:
        raise _RefError("bad_ref", f"{who}: percent change from a zero base")
    change = a - b if ref.mode == "abs" or b > 0 else b - a
    return format_delta(a - b, ua, ref.mode, b), float((change > 0) - (change < 0))


def _row_labels(r: StoredResult, row: int) -> set[str]:
    return {v.lower() for v in r.rows[row] if isinstance(v, str)}


@dataclass
class _Resolved:
    claim: Claim
    value_text: str
    label: str
    kind: str  # cell | max | min | sum | mean | count | argmax | argmin | delta
    sign: float = 0.0  # delta claims: the sign of the change, -1, 0 or 1
    entities: frozenset[str] = frozenset()  # lower-case labels the claim is about


def _resolve_claim(claim: Claim, store: ResultStore) -> _Resolved:
    who = f"claim {claim.id}"
    ref = claim.ref
    if ref.cell is not None:
        value, unit = _cell(ref.cell, store, who)
        labels = _row_labels(store.get(ref.cell.result_id), ref.cell.row)
        return _Resolved(
            claim,
            format_value(value, unit),
            f"row {ref.cell.row + 1}, {ref.cell.column}",
            "cell",
            entities=frozenset(labels),
        )
    if ref.agg is not None:
        text = _agg(ref.agg, store, who)
        named = frozenset({text.lower()}) if ref.agg.fn in ("argmax", "argmin") else frozenset()
        return _Resolved(
            claim, text, f"{ref.agg.fn} of {ref.agg.column}", ref.agg.fn, entities=named
        )
    assert ref.delta is not None
    text, sign = _delta(ref.delta, store, who)
    d = ref.delta
    labels = _row_labels(store.get(d.a.result_id), d.a.row) | _row_labels(
        store.get(d.b.result_id), d.b.row
    )
    return _Resolved(
        claim, text, f"delta of {d.a.column}", "delta", sign=sign, entities=frozenset(labels)
    )


def referenced_result_ids(final: FinalOutput) -> list[str]:
    """Result ids named by claims or the chart, in first-seen order, without duplicates."""
    ids: list[str] = []

    def add(rid: str | None) -> None:
        if rid and rid not in ids:
            ids.append(rid)

    for c in final.claims:
        if c.ref.cell is not None:
            add(c.ref.cell.result_id)
        if c.ref.agg is not None:
            add(c.ref.agg.result_id)
        if c.ref.delta is not None:
            add(c.ref.delta.a.result_id)
            add(c.ref.delta.b.result_id)
    if final.chart is not None:
        add(final.chart.result_id)
    return ids


# ---- text scan ----------------------------------------------------------------------------------
def _clean(text: str) -> str:
    """NFKC fold (full-width digits and letters) and drop invisible format characters."""
    folded = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")


_DATE_TYPES = ("DATE", "TIMESTAMP", "TIME")


def _trusted_cells(r: StoredResult) -> list[str]:
    """String cells a year or quarter label may be found in. A governed result's dimension columns
    (site type, region, carrier, period) are trusted. In run_sql results only date and time
    columns are: any other text column may hold free text such as a fault note."""
    out: list[str] = []
    for i, c in enumerate(r.columns):
        trusted = c.type.upper().startswith(_DATE_TYPES) or (
            r.metric_ref is not None and c.name not in r.unit_by_column
        )
        if trusted:
            out.extend(v for v in (row[i] for row in r.rows) if isinstance(v, str))
    return out


def _haystack(context: VerifyContext, store: ResultStore) -> str:
    """Text a year or quarter label may be found in: the question, trusted definition texts, column
    names and the trusted cells of the results."""
    parts = [context.question, *context.texts]
    for rid in store.ids():
        r = store.get(rid)
        parts.extend(c.name for c in r.columns)
        parts.extend(_trusted_cells(r))
    return _clean("\n".join(parts))


def _entity_names(store: ResultStore) -> set[str]:
    """Labels of governed results (site types, regions, carriers, sizes), lower case. A label typed
    by hand next to a ranking word must come from a claim."""
    names: set[str] = set()
    for rid in store.ids():
        r = store.get(rid)
        if r.metric_ref is None:
            continue
        for i, c in enumerate(r.columns):
            if c.name in r.unit_by_column or c.type.upper().startswith(_DATE_TYPES):
                continue
            for row in r.rows:
                v = row[i]
                if isinstance(v, str) and 3 <= len(v) <= 40 and not any(ch.isdigit() for ch in v):
                    names.add(v.lower())
    return names


def _scan_text(residual: str, haystack: str) -> list[VerifyIssue]:
    issues: list[VerifyIssue] = []
    seen: set[tuple[str, str]] = set()

    def add(code: str, detail: str) -> None:
        if (code, detail) not in seen:
            seen.add((code, detail))
            issues.append(VerifyIssue(code=code, detail=detail))

    text = _clean(residual)
    hay_lower = haystack.lower()
    low = text.lower()
    for phrase in ALLOWED_PHRASES:
        low = low.replace(phrase, " ")

    # Quarter labels and years first, so their digits are not reported as loose numbers.
    for m in _QUARTER_RE.finditer(text):
        label = f"Q{m.group(1)}"
        if not re.search(rf"(?<![a-z]){label.lower()}(?!\d)", hay_lower):
            add(
                "unbound_year_or_quarter",
                f"quarter label {label!r} is not in the question, the definitions or a result label",
            )
    stripped = _QUARTER_RE.sub(" ", text)
    for m in _NUMBER_RUN_RE.finditer(stripped):
        run = m.group(0)
        if _YEAR_RE.fullmatch(run):
            if not re.search(rf"(?<!\d){run}(?!\d)", haystack):
                add(
                    "unbound_year_or_quarter",
                    f"year {run!r} is not in the question, the definitions or a result label",
                )
        else:
            add("unbound_number", f"digit run {run!r} in the text; write numbers as placeholders")
    for ch in stripped:
        if ch.isnumeric() and not ch.isdecimal():
            add("unbound_number", f"numeric character {ch!r} in the text")

    for m in _NUMBER_WORD_RE.finditer(low):
        add("unbound_number_word", f"number word {m.group(1)!r}; write numbers as placeholders")
    if _FRACTION_QUARTER_RE.search(low):
        add("unbound_number_word", "quarter used as a fraction; write numbers as placeholders")

    for m in _FOLD_RE.finditer(low):
        add("unbound_number_word", f"number word {m.group(1)!r}; write numbers as placeholders")
    for m in _ROMAN_RE.finditer(text):
        token = m.group(
            0
        )  # a label such as a size code in the question or a result is not a number
        if not re.search(rf"(?<![A-Za-z0-9]){token}(?![A-Za-z0-9])", haystack):
            add("unbound_number_word", f"roman numeral {token!r}; write numbers as placeholders")
    return issues


def _sentences(text: str) -> list[tuple[str, list[str]]]:
    """Split the answer text into sentences. Each is its plain words (placeholders cut out) and the
    ids of the placeholders in it."""
    out: list[tuple[str, list[str]]] = []
    plain: list[str] = []
    ids: list[str] = []
    pos = 0
    for m in re.finditer(r"\{[^{}\s]*\}|[.!?;\n]+", text):
        plain.append(text[pos : m.start()])
        pos = m.end()
        if m.group(0).startswith("{"):
            plain.append(" ")
            ids.append(m.group(0)[1:-1])
        else:
            out.append((" ".join(plain), ids))
            plain, ids = [], []
    plain.append(text[pos:])
    out.append((" ".join(plain), ids))
    return out


def _word_backed(word: str, claims: list[_Resolved]) -> str | None:
    """None when a claim of the right kind and sign backs `word`, else what is missing."""
    cls = _RANK_CLASS_OF[word]
    kinds = {c.kind for c in claims}
    pos = any(c.kind == "delta" and c.sign > 0 for c in claims)
    neg = any(c.kind == "delta" and c.sign < 0 for c in claims)
    ok = {
        "min": bool(kinds & {"argmin", "min"}),
        "max": bool(kinds & {"argmax", "max"}),
        "up": pos,
        "down": neg,
        "higher": pos or "argmax" in kinds,
        "lower": neg or "argmin" in kinds,
        "any": bool(kinds & {"argmax", "argmin", "delta"}),
    }[cls]
    if ok:
        return None
    found = [
        f"{c.claim.id} is {c.kind}" + (f" ({c.value_text})" if c.kind == "delta" else "")
        for c in claims
        if c.kind in ("argmax", "argmin", "delta")
    ]
    seen = f"; the claims here are: {', '.join(found)}" if found else "; there is none"
    return f"{word!r} needs {_RANK_NEEDS[cls]} in the same sentence{seen}"


def _check_rankings(
    text: str, resolved: dict[str, _Resolved], entity_names: set[str]
) -> list[VerifyIssue]:
    issues: list[VerifyIssue] = []
    for plain, ids in _sentences(_clean(text)):
        low = plain.lower()
        for phrase in _NOT_COMPARATIVE:
            low = low.replace(phrase, " ")
        words = list(dict.fromkeys(m.group(1) for m in _RANK_RE.finditer(low)))
        if not words:
            continue
        claims = [resolved[i] for i in ids if i in resolved]
        missing = [d for w in words if (d := _word_backed(w, claims))]
        issues.extend(VerifyIssue(code="unbacked_comparison", detail=d) for d in missing)
        if missing:
            continue
        allowed = set().union(*(c.entities for c in claims)) if claims else set()
        for name in sorted(entity_names):
            if (
                re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", low)
                and name not in allowed
            ):
                issues.append(
                    VerifyIssue(
                        code="unbacked_comparison",
                        detail=(
                            f"{name!r} is typed in a sentence that says {words[0]!r}; name it with "
                            "an argmax or argmin claim, or a cell of that row, in the same sentence"
                        ),
                    )
                )
    return issues


def _check_chart(final: FinalOutput, store: ResultStore) -> list[VerifyIssue]:
    chart = final.chart
    if chart is None:
        return []
    issues: list[VerifyIssue] = []

    def bad(detail: str) -> None:
        issues.append(VerifyIssue(code="bad_chart", detail=detail))

    if chart.type != "none":
        for field_name in ("result_id", "x", "y"):
            if getattr(chart, field_name) is None:
                bad(f"a {chart.type} chart needs {field_name}")
    if chart.result_id is None:
        return issues
    try:
        r = store.get(chart.result_id)
    except ToolInputError:
        bad(f"unknown result_id {chart.result_id!r}")
        return issues
    if chart.type != "none":
        names = {c.name for c in r.columns}
        for field_name in ("x", "y", "series"):
            col = getattr(chart, field_name)
            if col is not None and col not in names:
                bad(f"chart {field_name} column {col!r} is not in result {chart.result_id}")
    return issues


def verify_final(final: FinalOutput, store: ResultStore, context: VerifyContext) -> VerifyResult:
    if final.kind != "answer":
        return VerifyResult(ok=True, rendered_text=final.text)
    issues: list[VerifyIssue] = []
    if len(final.text) > MAX_FINAL_TEXT_CHARS:
        issues.append(
            VerifyIssue(
                code="text_too_long",
                detail=f"text has {len(final.text)} characters, the cap is {MAX_FINAL_TEXT_CHARS}",
            )
        )
    if not final.text.strip():
        issues.append(VerifyIssue(code="empty_text", detail="an answer needs text"))

    # (1) placeholders and claims.
    by_id: dict[str, Claim] = {}
    for c in final.claims:
        if c.id in by_id:
            issues.append(
                VerifyIssue(code="duplicate_claim", detail=f"claim id {c.id!r} is used twice")
            )
        else:
            by_id[c.id] = c
    used: set[str] = set()
    missing: set[str] = set()
    for m in _PLACEHOLDER_RE.finditer(final.text):
        name = m.group(1)
        if name in by_id:
            used.add(name)
        elif name not in missing:
            missing.add(name)
            issues.append(
                VerifyIssue(code="missing_claim", detail=f"placeholder {{{name}}} has no claim")
            )
    for cid in by_id:
        if cid not in used:
            issues.append(
                VerifyIssue(code="unused_claim", detail=f"claim {cid} is not used in the text")
            )

    # (2) resolve refs, compute derivations.
    resolved: dict[str, _Resolved] = {}
    for cid, claim in by_id.items():
        try:
            resolved[cid] = _resolve_claim(claim, store)
        except _RefError as e:
            issues.append(VerifyIssue(code=e.code, detail=e.detail))

    # (3) substitute; the residual is the text with every placeholder cut out.
    def sub(m: re.Match[str]) -> str:
        r = resolved.get(m.group(1))
        return r.value_text if r is not None else m.group(0)

    rendered = _PLACEHOLDER_RE.sub(sub, final.text)
    residual = _PLACEHOLDER_RE.sub(" ", final.text)

    # (4) scan what the model wrote itself.
    issues.extend(_scan_text(residual, _haystack(context, store)))
    issues.extend(_check_rankings(final.text, resolved, _entity_names(store)))

    # (6) chart.
    issues.extend(_check_chart(final, store))

    claims = [
        VerifiedClaim(id=r.claim.id, ref=r.claim.ref, label=r.label, value_text=r.value_text)
        for r in resolved.values()
    ]
    ok = not issues
    return VerifyResult(ok=ok, issues=issues, rendered_text=rendered if ok else None, claims=claims)
