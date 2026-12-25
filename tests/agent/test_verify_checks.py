"""AC11 regression tests for the claim checker: ranking and direction words, sums over values that
cannot be added, number words, and which result cells may vouch for a year or quarter."""

from __future__ import annotations

from typing import Any

import pytest

from plainquery.agent.schemas import FinalOutput
from plainquery.agent.verify import VerifyContext, VerifyResult, verify_final
from plainquery.engine import ColumnInfo, JsonValue, ResultSet
from plainquery.semantic.loader import metric_ref, semantic
from plainquery.tools.results import ResultStore
from tests.agent.scripted import answer, cell_claim, claim

QUESTION = "Which site type had the lowest pickup rate in Q3 2026?"


def store_of(
    columns: list[tuple[str, str]],
    rows: list[list[JsonValue]],
    *,
    metric: str | None = None,
    units: dict[str, str] | None = None,
) -> ResultStore:
    store = ResultStore()
    ref = metric_ref(semantic().metric(metric)) if metric else None
    store.add(
        ResultSet(
            columns=[ColumnInfo(name=n, type=t) for n, t in columns],
            rows=rows,
            row_count=len(rows),
        ),
        sql="SELECT 1",
        metric_ref=ref,
        unit_by_column=units,
    )
    return store


def verify(final: FinalOutput, store: ResultStore, question: str = QUESTION) -> VerifyResult:
    return verify_final(final, store, VerifyContext(question=question))


def codes(res: VerifyResult) -> list[str]:
    return [i.code for i in res.issues]


def details(res: VerifyResult) -> str:
    return " | ".join(i.detail for i in res.issues)


def agg(fn: str, column: str, label: str | None = None) -> dict[str, Any]:
    return {"fn": fn, "result_id": "r1", "column": column, "label_column": label}


def delta(a: int, b: int, column: str = "pickup_rate") -> dict[str, Any]:
    return {
        "a": {"result_id": "r1", "row": a, "column": column},
        "b": {"result_id": "r1", "row": b, "column": column},
        "mode": "abs",
    }


@pytest.fixture
def q3() -> ResultStore:
    """Pickup rate by site type, Q3 2026, hosted data: campus is the lowest, supermarket the highest."""
    return store_of(
        [("site_type", "VARCHAR"), ("pickup_rate", "DOUBLE")],
        [["campus", 0.810], ["residential", 0.869], ["transit", 0.900], ["supermarket", 0.929]],
        metric="pickup_rate",
        units={"pickup_rate": "ratio"},
    )


# ---- F2: a ranking or direction word needs a claim of the right kind and sign ----------------------
def test_lowest_is_not_backed_by_an_argmax_claim(q3: ResultStore) -> None:
    final = answer(
        "{c1} had the lowest pickup rate at {c2}.",
        [
            claim("c1", agg=agg("argmax", "pickup_rate", "site_type")),
            cell_claim("c2", "r1", 3, "pickup_rate"),
        ],
    )
    res = verify(final, q3)
    assert not res.ok and codes(res) == ["unbacked_comparison"]
    assert "argmin" in res.issues[0].detail and "lowest" in res.issues[0].detail


def test_lowest_with_an_argmin_claim_in_the_sentence_passes(q3: ResultStore) -> None:
    final = answer(
        "{c1} had the lowest pickup rate at {c2}.",
        [
            claim("c1", agg=agg("argmin", "pickup_rate", "site_type")),
            cell_claim("c2", "r1", 0, "pickup_rate"),
        ],
    )
    res = verify(final, q3)
    assert res.ok, res.issues
    assert res.rendered_text == "campus had the lowest pickup rate at 81.0%."


def test_highest_is_not_backed_by_an_argmin_claim(q3: ResultStore) -> None:
    final = answer(
        "{c1} was the highest.", [claim("c1", agg=agg("argmin", "pickup_rate", "site_type"))]
    )
    assert codes(verify(final, q3)) == ["unbacked_comparison"]


def test_rose_with_a_negative_delta_is_refused(q3: ResultStore) -> None:
    final = answer(
        "Pickup rate rose by {c1} compared with the other site type.",
        [claim("c1", delta=delta(0, 3))],  # campus minus supermarket is negative
    )
    res = verify(final, q3)
    assert codes(res) == ["unbacked_comparison"]
    assert "rose" in res.issues[0].detail and "greater than 0" in res.issues[0].detail


@pytest.mark.parametrize(
    ("word", "a", "b", "ok"),
    [
        ("rose", 3, 0, True),
        ("rose", 0, 3, False),
        ("grew", 3, 0, True),
        ("increased", 0, 3, False),
        ("fell", 0, 3, True),
        ("fell", 3, 0, False),
        ("decreased", 0, 3, True),
        ("dropped", 3, 0, False),
        ("higher", 3, 0, True),
        ("higher", 0, 3, False),
        ("lower", 0, 3, True),
        ("lower", 3, 0, False),
        ("rose", 0, 0, False),
    ],
)
def test_direction_words_need_the_matching_sign(
    q3: ResultStore, word: str, a: int, b: int, ok: bool
) -> None:
    final = answer(f"The rate {word} by {{c1}}.", [claim("c1", delta=delta(a, b))])
    assert verify(final, q3).ok is ok


def test_a_backing_claim_in_another_sentence_does_not_count(q3: ResultStore) -> None:
    final = answer(
        "{c1} is a site type. Another had the lowest rate at {c2}.",
        [
            claim("c1", agg=agg("argmin", "pickup_rate", "site_type")),
            cell_claim("c2", "r1", 1, "pickup_rate"),
        ],
    )
    assert codes(verify(final, q3)) == ["unbacked_comparison"]


def test_entity_names_typed_by_hand_are_refused(q3: ResultStore) -> None:
    final = answer(
        "Campus was the lowest. The average is {c2}. Hills is far higher.",
        [
            claim("c1", agg=agg("argmax", "pickup_rate", "site_type")),
            claim("c2", agg=agg("mean", "pickup_rate")),
        ],
    )
    res = verify(final, q3)
    assert not res.ok
    assert codes(res).count("unbacked_comparison") >= 2  # lowest and higher


def test_a_typed_entity_must_be_the_label_of_a_claim_in_its_sentence(q3: ResultStore) -> None:
    right = answer(
        "Campus had the lowest rate, as {c1} shows.",
        [claim("c1", agg=agg("argmin", "pickup_rate", "site_type"))],
    )
    assert verify(right, q3).ok
    wrong = answer(
        "Transit had the lowest rate, as {c1} shows.",
        [claim("c1", agg=agg("argmin", "pickup_rate", "site_type"))],
    )
    res = verify(wrong, q3)
    assert codes(res) == ["unbacked_comparison"] and "transit" in details(res).lower()


def test_a_recorded_style_answer_still_passes(q3: ResultStore) -> None:
    final = answer(
        "In Q3 2026, {c1} sites had the lowest pickup rate at {c2}. The change against the other "
        "site type is {c3}, so it decreased.",
        [
            claim("c1", agg=agg("argmin", "pickup_rate", "site_type")),
            cell_claim("c2", "r1", 0, "pickup_rate"),
            claim("c3", delta=delta(0, 3)),
        ],
    )
    assert verify(final, q3).ok


# ---- F3: no sum or mean over values that cannot be added ------------------------------------------
@pytest.fixture
def deposits_by_carrier() -> ResultStore:
    """lockers_with_deposits by carrier: 158 for each of 7 carriers, the network value is 158."""
    return store_of(
        [("carrier", "VARCHAR"), ("lockers_with_deposits", "BIGINT")],
        [[f"carrier {i}", 158] for i in range(7)],
        metric="lockers_with_deposits",
        units={"lockers_with_deposits": "count"},
    )


def test_sum_of_distinct_lockers_over_carriers_is_refused(deposits_by_carrier: ResultStore) -> None:
    final = answer(
        "Lockers that received parcels: {c1}.",
        [claim("c1", agg=agg("sum", "lockers_with_deposits"))],
    )
    res = verify(final, deposits_by_carrier)
    assert codes(res) == ["bad_ref"]
    assert "own run_metric call" in res.issues[0].detail


def test_sum_of_distinct_lockers_over_site_types_is_allowed() -> None:
    store = store_of(
        [("site_type", "VARCHAR"), ("lockers_with_deposits", "BIGINT")],
        [["campus", 10], ["transit", 20]],
        metric="lockers_with_deposits",
        units={"lockers_with_deposits": "count"},
    )
    final = answer("Lockers: {c1}.", [claim("c1", agg=agg("sum", "lockers_with_deposits"))])
    res = verify(final, store)
    assert res.ok and res.rendered_text == "Lockers: 30."


def test_sum_of_distinct_lockers_over_months_is_refused() -> None:
    store = store_of(
        [("period", "DATE"), ("lockers_with_deposits", "BIGINT")],
        [["2026-07-01", 10], ["2026-08-01", 11]],
        metric="lockers_with_deposits",
        units={"lockers_with_deposits": "count"},
    )
    final = answer("Lockers: {c1}.", [claim("c1", agg=agg("sum", "lockers_with_deposits"))])
    assert codes(verify(final, store)) == ["bad_ref"]


def test_sum_of_parcels_over_carriers_and_days_is_allowed() -> None:
    store = store_of(
        [("period", "DATE"), ("carrier", "VARCHAR"), ("parcels_deposited", "BIGINT")],
        [["2026-07-01", "a", 5], ["2026-07-01", "b", 6], ["2026-07-02", "a", 7]],
        metric="parcels_deposited",
        units={"parcels_deposited": "count"},
    )
    final = answer("Parcels: {c1}.", [claim("c1", agg=agg("sum", "parcels_deposited"))])
    assert verify(final, store).rendered_text == "Parcels: 18."


def test_sum_and_mean_of_a_ratio_are_refused() -> None:
    store = store_of(
        [("region", "VARCHAR"), ("pickup_rate", "DOUBLE")],
        [["North", 0.9], ["Central", 0.88], ["Coast", 0.9], ["Hills", 0.91]],
        metric="pickup_rate",
        units={"pickup_rate": "ratio"},
    )
    for fn in ("sum", "mean"):
        final = answer("Network pickup rate: {c1}.", [claim("c1", agg=agg(fn, "pickup_rate"))])
        res = verify(final, store)
        assert codes(res) == ["bad_ref"], fn
        assert "ratio" in res.issues[0].detail
    ok = answer("Highest: {c1}.", [claim("c1", agg=agg("max", "pickup_rate"))])
    assert verify(ok, store).ok


def test_sum_and_mean_of_hours_are_refused_even_without_a_metric_ref() -> None:
    store = store_of(
        [("region", "VARCHAR"), ("h", "DOUBLE")], [["a", 5.0], ["b", 7.0]], units={"h": "hours"}
    )
    for fn in ("sum", "mean"):
        final = answer("Hours: {c1}.", [claim("c1", agg=agg(fn, "h"))])
        assert codes(verify(final, store)) == ["bad_ref"], fn


def test_a_one_row_result_may_be_summed() -> None:
    store = store_of(
        [("lockers_with_deposits", "BIGINT")],
        [[158]],
        metric="lockers_with_deposits",
        units={"lockers_with_deposits": "count"},
    )
    final = answer("Lockers: {c1}.", [claim("c1", agg=agg("sum", "lockers_with_deposits"))])
    assert verify(final, store).ok


# ---- F4 and ranking words: a number or rank stated in words ---------------------------------------
@pytest.mark.parametrize(
    "phrase",
    [
        "a twofold gap", "it halved", "it quadrupled", "fourfold", "tenfold", "a hundredfold",
        "an eighth", "at once", "III", "\u2162", "the majority", "nearly there", "almost none",
        "several sites", "the fourth", "a minority", "it halves", "five-fold",
    ],
)  # fmt: skip
def test_number_words_are_refused(q3: ResultStore, phrase: str) -> None:
    res = verify(
        answer(f"{{c1}} stands, {phrase}.", [cell_claim("c1", "r1", 0, "pickup_rate")]), q3
    )
    assert "unbound_number_word" in codes(res), phrase


@pytest.mark.parametrize(
    "phrase", ["we uphold the scaffold", "a manifold question", "Is it I or V alone?", "Wide"]
)
def test_ordinary_words_that_look_like_numbers_pass(q3: ResultStore, phrase: str) -> None:
    res = verify(
        answer(f"{{c1}} stands, {phrase}.", [cell_claim("c1", "r1", 0, "pickup_rate")]), q3
    )
    assert res.ok, res.issues


def test_a_roman_looking_label_from_a_trusted_result_is_not_a_number() -> None:
    store = store_of(
        [("size", "VARCHAR"), ("parcels_deposited", "BIGINT")],
        [["XL", 3]],
        metric="parcels_deposited",
        units={"parcels_deposited": "count"},
    )
    ok = answer("Size XL had {c1}.", [cell_claim("c1", "r1", 0, "parcels_deposited")])
    assert verify(ok, store, question="How many?").ok
    bad = answer("Size XII had {c1}.", [cell_claim("c1", "r1", 0, "parcels_deposited")])
    assert codes(verify(bad, store, question="How many?")) == ["unbound_number_word"]


def test_the_phrase_counted_once_from_the_metric_caveats_is_allowed(q3: ResultStore) -> None:
    final = answer(
        "Redeliveries are counted once: {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")]
    )
    assert verify(final, q3).ok


@pytest.mark.parametrize(
    "word",
    ["weakest", "strongest", "leads", "trails", "ahead", "behind", "ranks", "leader"],
)
def test_ranking_words_need_an_argmax_argmin_or_delta_claim(q3: ResultStore, word: str) -> None:
    bare = verify(answer(f"It {word}: {{c1}}.", [cell_claim("c1", "r1", 0, "pickup_rate")]), q3)
    assert codes(bare) == ["unbacked_comparison"], word
    backed = verify(
        answer(f"It {word}: {{c1}}.", [claim("c1", agg=agg("argmin", "pickup_rate", "site_type"))]),
        q3,
    )
    assert backed.ok, backed.issues


# ---- F5: only trusted cells may vouch for a year or a quarter -------------------------------------
def test_a_governed_dimension_cell_grounds_a_quarter_label() -> None:
    store = store_of(
        [("period", "DATE"), ("quarter", "VARCHAR"), ("parcels_deposited", "BIGINT")],
        [["2024-01-01", "Q4", 3]],
        metric="parcels_deposited",
        units={"parcels_deposited": "count"},
    )
    final = answer("In Q4 there were {c1}.", [cell_claim("c1", "r1", 0, "parcels_deposited")])
    assert verify(final, store, question="How many?").ok


def test_a_planted_year_in_untrusted_sql_text_is_not_grounding() -> None:
    store = store_of(
        [("note", "VARCHAR"), ("n", "BIGINT")],
        [["see 2031 and Q4 for details", 3]],
    )
    final = answer("In 2031 and Q4 there were {c1}.", [cell_claim("c1", "r1", 0, "n")])
    res = verify(final, store, question="How many faults were there?")
    assert sorted(codes(res)) == ["unbound_year_or_quarter", "unbound_year_or_quarter"]


def test_date_typed_cells_and_governed_dimension_cells_still_ground_labels() -> None:
    by_date = store_of([("day", "DATE"), ("n", "BIGINT")], [["2027-01-03", 3]])
    final = answer("In 2027 there were {c1}.", [cell_claim("c1", "r1", 0, "n")])
    assert verify(final, by_date, question="How many?").ok
    governed = store_of(
        [("period", "DATE"), ("parcels_deposited", "BIGINT")],
        [["2027-01-01", 3]],
        metric="parcels_deposited",
        units={"parcels_deposited": "count"},
    )
    final2 = answer("In 2027 there were {c1}.", [cell_claim("c1", "r1", 0, "parcels_deposited")])
    assert verify(final2, governed, question="How many?").ok
