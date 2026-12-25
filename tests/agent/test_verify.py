"""AC11: claim verification. Every rule, positive and negative."""

from __future__ import annotations

from typing import Any

import pytest

from plainquery.agent.schemas import ChartSpec, FinalOutput
from plainquery.agent.verify import VerifyContext, VerifyResult, verify_final
from plainquery.engine import ColumnInfo, JsonValue, ResultSet
from plainquery.tools.results import ResultStore
from tests.agent.scripted import answer, cell_claim, claim

QUESTION = (
    "Which site type had the lowest pickup rate in Q3 2026, and how does that compare with Q2?"
)


def make_store(
    columns: list[tuple[str, str]],
    rows: list[list[JsonValue]],
    units: dict[str, str] | None = None,
    truncated: bool = False,
) -> ResultStore:
    store = ResultStore()
    store.add(
        ResultSet(
            columns=[ColumnInfo(name=n, type=t) for n, t in columns],
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
        ),
        sql="SELECT 1",
        unit_by_column=units,
    )
    return store


@pytest.fixture
def pickup() -> ResultStore:
    rows: list[list[JsonValue]] = [
        ["2026-04-01", "transit", 0.9125],
        ["2026-04-01", "campus", 0.8654],
        ["2026-07-01", "transit", 0.9118],
        ["2026-07-01", "campus", 0.7312],
    ]
    return make_store(
        [("period", "DATE"), ("site_type", "VARCHAR"), ("pickup_rate", "DOUBLE")],
        rows,
        {"pickup_rate": "ratio"},
    )


def run(
    final: FinalOutput, store: ResultStore, question: str = QUESTION, **ctx: Any
) -> VerifyResult:
    return verify_final(final, store, VerifyContext(question=question, **ctx))


def codes(res: VerifyResult) -> list[str]:
    return [i.code for i in res.issues]


def one(text: str, store: ResultStore, row: int = 3, col: str = "pickup_rate") -> VerifyResult:
    return run(answer(text, [cell_claim("c1", "r1", row, col)]), store)


# ---- the happy path -----------------------------------------------------------------------------
def test_ac11_r1_shaped_answer_passes_and_renders(pickup: ResultStore) -> None:
    final = answer(
        "In Q3 2026 {c1} had the lowest pickup rate at {c2}, a change of {c3} from Q2.",
        [
            claim(
                "c1",
                agg={
                    "fn": "argmin",
                    "result_id": "r1",
                    "column": "pickup_rate",
                    "label_column": "site_type",
                },
            ),
            cell_claim("c2", "r1", 3, "pickup_rate"),
            claim(
                "c3",
                delta={
                    "a": {"result_id": "r1", "row": 3, "column": "pickup_rate"},
                    "b": {"result_id": "r1", "row": 1, "column": "pickup_rate"},
                    "mode": "abs",
                },
            ),
        ],
        ChartSpec(type="bar", result_id="r1", x="site_type", y="pickup_rate"),
    )
    res = run(final, pickup)
    assert res.ok, res.issues
    assert (
        res.rendered_text
        == "In Q3 2026 campus had the lowest pickup rate at 73.1%, a change of -13.4 percentage points from Q2."
    )
    assert [(c.id, c.label, c.value_text) for c in res.claims] == [
        ("c1", "argmin of pickup_rate", "campus"),
        ("c2", "row 4, pickup_rate", "73.1%"),
        ("c3", "delta of pickup_rate", "-13.4 percentage points"),
    ]


def test_ac11_non_answers_are_not_verified(pickup: ResultStore) -> None:
    final = FinalOutput(kind="decline", text="There are 5 things", reason="no data")
    res = run(final, pickup)
    assert res.ok and res.rendered_text == "There are 5 things"


# ---- placeholders and claims --------------------------------------------------------------------
def test_ac11_placeholder_without_claim(pickup: ResultStore) -> None:
    res = run(answer("Rate was {c1} and {c2}.", [cell_claim("c1", "r1", 0, "pickup_rate")]), pickup)
    assert codes(res) == ["missing_claim"]
    assert "{c2}" in res.issues[0].detail
    assert res.rendered_text is None


def test_ac11_unused_claim(pickup: ResultStore) -> None:
    res = run(
        answer(
            "Rate was {c1}.",
            [cell_claim("c1", "r1", 0, "pickup_rate"), cell_claim("c2", "r1", 1, "pickup_rate")],
        ),
        pickup,
    )
    assert codes(res) == ["unused_claim"]
    assert "c2" in res.issues[0].detail


def test_ac11_duplicate_claim_id(pickup: ResultStore) -> None:
    res = run(
        answer(
            "Rate was {c1}.",
            [cell_claim("c1", "r1", 0, "pickup_rate"), cell_claim("c1", "r1", 1, "pickup_rate")],
        ),
        pickup,
    )
    assert codes(res) == ["duplicate_claim"]


def test_ac11_same_placeholder_may_repeat(pickup: ResultStore) -> None:
    res = run(answer("{c1} and again {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")]), pickup)
    assert res.ok and res.rendered_text == "91.2% and again 91.2%."


def test_ac11_empty_text(pickup: ResultStore) -> None:
    assert codes(run(answer("  "), pickup)) == ["empty_text"]


def test_ac11_text_too_long(pickup: ResultStore) -> None:
    final = FinalOutput.model_construct(
        kind="answer", text="x" * 901, claims=[], chart=None, options=[], reason=None
    )
    assert codes(run(final, pickup)) == ["text_too_long"]


def test_ac11_all_issues_are_collected(pickup: ResultStore) -> None:
    res = run(answer("About 47 sites, {c9}, twice as many."), pickup)
    assert set(codes(res)) == {"missing_claim", "unbound_number", "unbound_number_word"}


# ---- refs ---------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("ref", "code", "needle"),
    [
        ({"result_id": "r9", "row": 0, "column": "pickup_rate"}, "bad_ref", "r9"),
        ({"result_id": "r1", "row": 4, "column": "pickup_rate"}, "bad_ref", "row 4"),
        ({"result_id": "r1", "row": 0, "column": "nope"}, "bad_ref", "nope"),
        ({"result_id": "r1", "row": 0, "column": "site_type"}, "non_numeric_ref", "site_type"),
    ],
)
def test_ac11_bad_cell_refs(
    pickup: ResultStore, ref: dict[str, Any], code: str, needle: str
) -> None:
    res = run(answer("Rate {c1}.", [claim("c1", cell=ref)]), pickup)
    assert codes(res) == [code]
    assert needle in res.issues[0].detail and "c1" in res.issues[0].detail


def test_ac11_null_and_bool_cells_are_not_numeric() -> None:
    store = make_store(
        [("a", "DOUBLE"), ("b", "BOOLEAN"), ("c", "DOUBLE")], [[None, True, float("nan")]]
    )
    for col in ("a", "b", "c"):
        assert codes(one("Value {c1}.", store, 0, col)) == ["non_numeric_ref"], col


# ---- aggregates ---------------------------------------------------------------------------------
def agg(fn: str, column: str = "v", label: str | None = None, rid: str = "r1") -> dict[str, Any]:
    return {"fn": fn, "result_id": rid, "column": column, "label_column": label}


@pytest.fixture
def numbers() -> ResultStore:
    rows: list[list[JsonValue]] = [
        ["a", 10, 0.5],
        ["b", 30, 0.25],
        ["c", 20, None],
        ["d", 30, 0.75],
    ]
    return make_store(
        [("k", "VARCHAR"), ("v", "BIGINT"), ("r", "DOUBLE")], rows, {"v": "count", "r": "ratio"}
    )


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        (agg("max"), "30"),
        (agg("min"), "10"),
        (agg("sum"), "90"),
        (agg("mean"), "22.5"),
        (agg("count", "r"), "3"),
        (agg("count", "k"), "4"),
        (agg("max", "r"), "75.0%"),
        (agg("argmax", "v", "k"), "b"),  # tie between b and d: first row
        (agg("argmin", "v", "k"), "a"),
    ],
)
def test_ac11_aggregates_are_computed_by_the_server(
    numbers: ResultStore, ref: dict[str, Any], expected: str
) -> None:
    res = run(answer("Value {c1}", [claim("c1", agg=ref)]), numbers)
    # A bare comparative-free text: only argmax/argmin/agg values are being checked here.
    assert res.ok, res.issues
    assert res.rendered_text == f"Value {expected}"


def test_ac11_argmax_needs_a_label_column(numbers: ResultStore) -> None:
    res = run(answer("Winner {c1}", [claim("c1", agg=agg("argmax"))]), numbers)
    assert codes(res) == ["bad_ref"] and "label_column" in res.issues[0].detail


def test_ac11_label_column_must_exist(numbers: ResultStore) -> None:
    res = run(answer("Winner {c1}", [claim("c1", agg=agg("argmax", "v", "ghost"))]), numbers)
    assert codes(res) == ["bad_ref"] and "ghost" in res.issues[0].detail


def test_ac11_aggregate_over_a_text_column_or_nothing(numbers: ResultStore) -> None:
    assert codes(run(answer("S {c1}", [claim("c1", agg=agg("sum", "k"))]), numbers)) == [
        "non_numeric_ref"
    ]
    empty = make_store([("v", "DOUBLE")], [[None], [None]])
    assert codes(run(answer("S {c1}", [claim("c1", agg=agg("max"))]), empty)) == ["non_numeric_ref"]


def test_ac11_aggregate_over_a_truncated_result_is_refused() -> None:
    store = make_store([("v", "BIGINT")], [[1], [2]], truncated=True)
    res = run(answer("S {c1}", [claim("c1", agg=agg("sum"))]), store)
    assert codes(res) == ["bad_ref"] and "truncated" in res.issues[0].detail


def test_ac11_argmax_label_can_carry_digits_without_tripping_the_scan() -> None:
    store = make_store([("site", "VARCHAR"), ("n", "BIGINT")], [["Site 12", 5], ["Site 7", 9]])
    res = run(
        answer("{c1} had the highest count.", [claim("c1", agg=agg("argmax", "n", "site"))]), store
    )
    assert res.ok and res.rendered_text == "Site 7 had the highest count."


# ---- deltas -------------------------------------------------------------------------------------
def delta(a: int, b: int, mode: str = "abs", col: str = "pickup_rate") -> dict[str, Any]:
    return {
        "a": {"result_id": "r1", "row": a, "column": col},
        "b": {"result_id": "r1", "row": b, "column": col},
        "mode": mode,
    }


def test_ac11_delta_modes(pickup: ResultStore) -> None:
    abs_res = run(answer("Changed {c1}.", [claim("c1", delta=delta(3, 1))]), pickup)
    pct_res = run(answer("Changed {c1}.", [claim("c1", delta=delta(3, 1, "pct"))]), pickup)
    assert abs_res.rendered_text == "Changed -13.4 percentage points."
    assert pct_res.rendered_text == "Changed -15.5%."


def test_ac11_delta_positive_and_other_units() -> None:
    store = make_store(
        [("h", "DOUBLE"), ("n", "BIGINT")],
        [[40.0, 1000], [50.5, 4000]],
        {"h": "hours", "n": "count"},
    )
    hours = run(answer("Up {c1}.", [claim("c1", delta=delta(1, 0, col="h"))]), store)
    count = run(answer("Up {c1}.", [claim("c1", delta=delta(1, 0, col="n"))]), store)
    assert hours.rendered_text == "Up 10.5."
    assert count.rendered_text == "Up 3,000."


def test_ac11_delta_errors() -> None:
    store = make_store(
        [("a", "DOUBLE"), ("b", "BIGINT"), ("t", "VARCHAR")],
        [[0.0, 5, "x"], [1.0, 6, "y"]],
        {"a": "ratio", "b": "count"},
    )
    zero_base = run(answer("Up {c1}.", [claim("c1", delta=delta(1, 0, "pct", "a"))]), store)
    assert codes(zero_base) == ["bad_ref"] and "zero base" in zero_base.issues[0].detail
    mixed = {
        "a": {"result_id": "r1", "row": 0, "column": "a"},
        "b": {"result_id": "r1", "row": 0, "column": "b"},
    }
    assert codes(run(answer("Up {c1}.", [claim("c1", delta=mixed)]), store)) == ["bad_ref"]
    assert codes(run(answer("Up {c1}.", [claim("c1", delta=delta(0, 1, col="t"))]), store)) == [
        "non_numeric_ref"
    ]


def test_ac11_delta_that_rounds_to_zero_has_no_minus_sign() -> None:
    store = make_store([("r", "DOUBLE")], [[0.50001], [0.50004]], {"r": "ratio"})
    res = run(answer("Moved {c1}.", [claim("c1", delta=delta(0, 1, col="r"))]), store)
    assert res.rendered_text == "Moved 0.0 percentage points."


# ---- formatting ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("unit", "value", "expected"),
    [
        ("ratio", 0.7312, "73.1%"),
        ("ratio", 1.0, "100.0%"),
        ("hours", 47.55, "47.5"),
        ("hours", 8, "8.0"),
        ("count", 1234567, "1,234,567"),
        ("count", 12, "12"),
        ("count", 2.5, "2.5"),
        (None, 12345, "12,345"),
        (None, 40.126, "40.13"),
        (None, 55.5, "55.5"),
        (None, 3.0, "3"),
        (None, -1234.5, "-1,234.5"),
    ],
)
def test_ac11_formatting_by_unit(unit: str | None, value: float, expected: str) -> None:
    units = {"v": unit} if unit else {}
    store = make_store([("v", "DOUBLE")], [[value]], units)
    res = run(answer("Value {c1}", [cell_claim("c1", "r1", 0, "v")]), store)
    assert res.ok and res.rendered_text == f"Value {expected}"


# ---- unbound numbers ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "run_text"),
    [
        ("About 47 sites.", "47"),
        ("Rate is 73.1% overall.", "73.1"),
        ("Up from 1,234 parcels.", "1,234"),
        ("Rate was 12.5.", "12.5"),
        ("The year 2101 was far.", "2101"),
        ("Site 3 only.", "3"),
        ("From r1 we see it.", "1"),
        ("On 2026-07 it dipped.", "07"),
    ],
)
def test_ac11_unbound_digit_runs(pickup: ResultStore, text: str, run_text: str) -> None:
    res = run(answer(text), pickup)
    bad = [i for i in res.issues if i.code == "unbound_number"]
    assert bad and any(run_text in i.detail for i in bad), res.issues
    assert not res.ok


def test_ac11_digits_hidden_in_a_placeholder_value_are_fine(pickup: ResultStore) -> None:
    res = one("Campus got {c1} that quarter.", pickup)
    assert res.ok


@pytest.mark.parametrize(
    "text",
    ["It was \uff14\uff17 sites.", "It was ½ of them.", "Only ① site.", "It was \u0664\u0667."],
)
def test_ac11_lookalike_digits_are_caught(pickup: ResultStore, text: str) -> None:
    assert "unbound_number" in codes(run(answer(text), pickup))


def test_ac11_zero_width_character_cannot_hide_a_number_word(pickup: ResultStore) -> None:
    assert "unbound_number_word" in codes(run(answer("Only o\u200bne site."), pickup))
    assert "unbound_number_word" in codes(run(answer("Only \uff4f\uff4e\uff45 site."), pickup))


# ---- number words -------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "word",
    ["one", "two", "ten", "twelve", "twenty", "thirty", "ninety", "hundred", "thousand",
     "million", "percent", "half", "third", "double", "triple", "twice", "dozen", "single",
     "One", "TWENTY"],
)  # fmt: skip
def test_ac11_number_words_are_rejected(pickup: ResultStore, word: str) -> None:
    res = run(answer(f"There were {word} sites."), pickup)
    assert codes(res) == ["unbound_number_word"]
    assert word.lower() in res.issues[0].detail


def test_ac11_hyphenated_number_word(pickup: ResultStore) -> None:
    res = run(answer("Twenty-one sites."), pickup)
    assert [i.detail.split("'")[1] for i in res.issues] == ["twenty", "one"]


@pytest.mark.parametrize(
    "text",
    [
        "I need one clarifying question.",
        "Only a single site reports it.",
        "This is a single metric view.",
        "The quarter ended in September.",
        "Someone phoned.",  # contains 'one' inside a word
        "Often, nonetheless, anyone sees it.",
    ],
)
def test_ac11_allowed_wording_passes(pickup: ResultStore, text: str) -> None:
    assert run(answer(text), pickup).ok, text


def test_ac11_allow_list_does_not_cover_other_uses(pickup: ResultStore) -> None:
    res = run(answer("One clarifying question, but also one extra site."), pickup)
    assert codes(res) == ["unbound_number_word"] and "'one'" in res.issues[0].detail


@pytest.mark.parametrize(
    "text", ["A quarter of sites.", "Three quarters of parcels.", "Quarters of data"]
)
def test_ac11_quarter_as_a_fraction_is_a_number_word(pickup: ResultStore, text: str) -> None:
    assert "unbound_number_word" in codes(run(answer(text), pickup))


# ---- years and quarter labels -------------------------------------------------------------------
def test_ac11_year_and_quarter_in_the_question_are_allowed(pickup: ResultStore) -> None:
    assert run(answer("In Q3 2026 and Q2 it dipped."), pickup).ok


@pytest.mark.parametrize(
    ("text", "needle"),
    [("It dipped in 2025.", "2025"), ("It dipped in Q4.", "Q4"), ("In q1 it dipped.", "Q1")],
)
def test_ac11_year_or_quarter_not_in_the_question_is_unbound(
    pickup: ResultStore, text: str, needle: str
) -> None:
    res = run(answer(text), pickup)
    assert codes(res) == ["unbound_year_or_quarter"] and needle in res.issues[0].detail


def test_ac11_year_may_come_from_definitions_or_result_labels() -> None:
    store = make_store([("period", "DATE"), ("n", "BIGINT")], [["2024-01-01", 4]])
    q = "How did it go?"
    assert codes(verify_final(answer("In 2024."), store, VerifyContext(question=q))) == []
    res = verify_final(
        answer("Since 2025 only."),
        make_store([("v", "BIGINT")], [[1]]),
        VerifyContext(question=q, texts=["Counts parcels since 2025-01-01."]),
    )
    assert res.ok
    res = verify_final(
        answer("Since 2025 only."), make_store([("v", "BIGINT")], [[1]]), VerifyContext(question=q)
    )
    assert codes(res) == ["unbound_year_or_quarter"]


def test_ac11_quarter_label_digits_are_not_reported_twice(pickup: ResultStore) -> None:
    res = run(answer("In Q1 and 17 sites."), pickup)
    assert sorted(codes(res)) == ["unbound_number", "unbound_year_or_quarter"]


# ---- comparatives -------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "word", ["lowest", "highest", "most", "least", "more", "less", "higher", "lower",
             "increased", "decreased", "grew", "fell", "than", "best", "worse"],
)  # fmt: skip
def test_ac11_unbacked_comparison(pickup: ResultStore, word: str) -> None:
    res = run(answer(f"Campus was {word} that quarter."), pickup)
    assert codes(res) == ["unbacked_comparison"] and word in res.issues[0].detail


def test_ac11_a_cell_claim_does_not_back_a_comparison(pickup: ResultStore) -> None:
    res = one("Campus had the lowest rate at {c1}.", pickup)
    assert codes(res) == ["unbacked_comparison"]


@pytest.mark.parametrize(
    ("word", "ref"),
    [
        ("lower", {"agg": agg("argmin", "pickup_rate", "site_type")}),
        ("higher", {"agg": agg("argmax", "pickup_rate", "site_type")}),
        ("lower", {"delta": delta(3, 1)}),  # campus in Q3 minus campus in Q2: below zero
    ],
)
def test_ac11_argmax_argmin_or_delta_back_a_comparison(
    pickup: ResultStore, word: str, ref: dict[str, Any]
) -> None:
    res = run(answer(f"It was {word}, {{c1}}.", [claim("c1", **ref)]), pickup)
    assert res.ok, res.issues


def test_ac11_wording_that_is_not_a_comparison(pickup: ResultStore) -> None:
    assert run(answer("This is the most recent quarter, not rather than before."), pickup).ok


def test_ac11_argmax_names_the_winner_from_data() -> None:
    store = make_store([("site_type", "VARCHAR"), ("v", "DOUBLE")], [["x", 1.0], ["y", 9.0]])
    res = run(
        answer("{c1} was highest.", [claim("c1", agg=agg("argmax", "v", "site_type"))]), store
    )
    assert res.rendered_text == "y was highest."


# ---- chart --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("chart", "needle"),
    [
        (ChartSpec(type="bar", result_id="r7", x="site_type", y="pickup_rate"), "r7"),
        (ChartSpec(type="bar", result_id="r1", x="ghost", y="pickup_rate"), "ghost"),
        (ChartSpec(type="line", result_id="r1", x="period", y="ghost"), "ghost"),
        (
            ChartSpec(type="line", result_id="r1", x="period", y="pickup_rate", series="ghost"),
            "ghost",
        ),
        (ChartSpec(type="bar", result_id="r1", y="pickup_rate"), "needs x"),
        (ChartSpec(type="bar"), "needs result_id"),
        (ChartSpec(type="none", result_id="r7"), "r7"),
    ],
)
def test_ac11_bad_chart(pickup: ResultStore, chart: ChartSpec, needle: str) -> None:
    res = run(answer("Plain text here.", chart=chart), pickup)
    assert "bad_chart" in codes(res)
    assert any(needle in i.detail for i in res.issues if i.code == "bad_chart")


def test_ac11_good_chart_and_chart_none(pickup: ResultStore) -> None:
    ok = ChartSpec(type="line", result_id="r1", x="period", y="pickup_rate", series="site_type")
    assert run(answer("Plain text here.", chart=ok), pickup).ok
    assert run(answer("Plain text.", chart=ChartSpec(type="none")), pickup).ok
    assert run(answer("Plain text.", chart=ChartSpec(type="none", result_id="r1")), pickup).ok
