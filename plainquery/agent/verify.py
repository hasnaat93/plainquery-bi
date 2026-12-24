"""Claim verification. Plan 3.6 "Verification" is the algorithm; AC11 is the acceptance test.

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
     year or quarter labels that are not in the question, the trusted definition texts or a result
     label are rejected, and so is any superlative or comparative word that no argmax, argmin or
     delta claim backs.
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
    "couple pair"
)
_NUMBER_WORD_RE = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b")
_FRACTION_QUARTER_RE = re.compile(r"\b(?:a|one|three) quarters? of\b|\bquarters of\b")
# Phrases that contain a number word but state no number. Keep this list small.
ALLOWED_PHRASES = (
    "one clarifying question",
    "a single site",
    "a single metric",
    "a single query",
)

_COMPARATIVE_WORDS = _words(
    "lowest highest most least more less higher lower increase increased increases increasing "
    "decrease decreased decreases decreasing grew grow grows grown growth fell fall falls fallen "
    "falling rose rise rises risen rising dropped drop drops declined improved worsened worse "
    "worst better best largest smallest biggest bigger larger smaller fewer fewest greater "
    "greatest top bottom than"
)
_COMPARATIVE_RE = re.compile(r"\b(" + "|".join(_COMPARATIVE_WORDS) + r")\b")
# Wording that contains a comparative word but compares nothing.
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


def _agg(ref: AggRef, store: ResultStore, who: str) -> str:
    r = _result(store, ref.result_id, who)
    values = _column_values(r, ref.column, who)
    if r.truncated:
        raise _RefError(
            "bad_ref",
            f"{who}: result {ref.result_id} is truncated, so {ref.fn} over it would be wrong",
        )
    unit = r.unit_by_column.get(ref.column)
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


def _delta(ref: DeltaRef, store: ResultStore, who: str) -> str:
    a, ua = _cell(ref.a, store, who)
    b, ub = _cell(ref.b, store, who)
    if ua != ub:
        raise _RefError("bad_ref", f"{who}: the two cells have different units ({ua} and {ub})")
    if ref.mode == "pct" and b == 0:
        raise _RefError("bad_ref", f"{who}: percent change from a zero base")
    return format_delta(a - b, ua, ref.mode, b)


@dataclass
class _Resolved:
    claim: Claim
    value_text: str
    label: str
    kind: str  # cell | max | min | sum | mean | count | argmax | argmin | delta


def _resolve_claim(claim: Claim, store: ResultStore) -> _Resolved:
    who = f"claim {claim.id}"
    ref = claim.ref
    if ref.cell is not None:
        value, unit = _cell(ref.cell, store, who)
        return _Resolved(
            claim, format_value(value, unit), f"row {ref.cell.row + 1}, {ref.cell.column}", "cell"
        )
    if ref.agg is not None:
        return _Resolved(
            claim, _agg(ref.agg, store, who), f"{ref.agg.fn} of {ref.agg.column}", ref.agg.fn
        )
    assert ref.delta is not None
    return _Resolved(
        claim, _delta(ref.delta, store, who), f"delta of {ref.delta.a.column}", "delta"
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


def _haystack(context: VerifyContext, store: ResultStore) -> str:
    """Text a year or quarter label may be found in: the question, trusted definition texts and
    result labels (column names and string cells)."""
    parts = [context.question, *context.texts]
    for rid in store.ids():
        r = store.get(rid)
        parts.extend(c.name for c in r.columns)
        for row in r.rows:
            parts.extend(v for v in row if isinstance(v, str))
    return _clean("\n".join(parts))


def _scan_text(residual: str, haystack: str, comparison_backed: bool) -> list[VerifyIssue]:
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

    if not comparison_backed:
        cmp_text = low
        for phrase in _NOT_COMPARATIVE:
            cmp_text = cmp_text.replace(phrase, " ")
        for m in _COMPARATIVE_RE.finditer(cmp_text):
            add(
                "unbacked_comparison",
                f"comparative or superlative word {m.group(1)!r} needs an argmax, argmin or delta claim",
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
    backed = any(r.kind in ("argmax", "argmin", "delta") for r in resolved.values())
    issues.extend(_scan_text(residual, _haystack(context, store), backed))

    # (6) chart.
    issues.extend(_check_chart(final, store))

    claims = [
        VerifiedClaim(id=r.claim.id, ref=r.claim.ref, label=r.label, value_text=r.value_text)
        for r in resolved.values()
    ]
    ok = not issues
    return VerifyResult(ok=ok, issues=issues, rendered_text=rendered if ok else None, claims=claims)
