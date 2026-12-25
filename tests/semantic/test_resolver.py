"""Resolver tests: terms, ambiguity, time phrases against the as-of date."""

from __future__ import annotations

from datetime import date

import pytest

from plainquery.semantic.contracts import ResolveResult
from plainquery.semantic.loader import semantic
from plainquery.semantic.resolver import resolve_question, resolve_terms

SCENARIO = (
    "Which site type had the lowest pickup rate in Q3 2026, and how does that compare with Q2?"
)
ACTIVE = "How many lockers were active last month?"


def ids(r: ResolveResult) -> list[tuple[str, str]]:
    return [(m.kind, m.id) for t in r.terms for m in t.matches]


def ranges(r: ResolveResult) -> list[tuple[date, date]]:
    return [(h.from_, h.to) for h in r.time_hints]


def test_scenario_question_resolves_without_ambiguity() -> None:
    r = resolve_question(SCENARIO)
    assert r.as_of == date(2026, 12, 1)
    assert r.ambiguous_terms() == []
    assert ids(r) == [("dimension", "site_type"), ("metric", "pickup_rate")]
    assert ranges(r) == [
        (date(2026, 7, 1), date(2026, 10, 1)),  # Q3 2026
        (date(2026, 4, 1), date(2026, 7, 1)),  # bare Q2 takes the year written beside it
    ]
    assert [h.phrase for h in r.time_hints] == ["Q3 2026", "Q2"]


def test_active_lockers_is_flagged_with_both_options_and_the_time_hint() -> None:
    r = resolve_question(ACTIVE)
    amb = r.ambiguous_terms()
    assert [t.term for t in amb] == ["active lockers"]
    t = amb[0]
    assert [o.metric_id for o in t.options] == ["lockers_in_service", "lockers_with_deposits"]
    assert [m.id for m in t.matches] == ["lockers_in_service", "lockers_with_deposits"]
    assert all(o.label for o in t.options)
    assert "Which one do you mean" in t.note
    assert ranges(r) == [(date(2026, 11, 1), date(2026, 12, 1))]


@pytest.mark.parametrize(
    "question",
    [
        "How many active lockers do we have?",
        "active locker count",
        "Which lockers are active?",
        "How many lockers were still active in October?",
    ],
)
def test_active_lockers_wordings(question: str) -> None:
    assert [t.term for t in resolve_question(question).ambiguous_terms()] == ["active lockers"]


@pytest.mark.parametrize(
    ("question", "term", "options"),
    [
        ("How busy was the Coast region?", "busy", {"locker_utilisation", "parcels_deposited"}),
        ("Which site type was busiest in Q3?", "busy", {"locker_utilisation", "parcels_deposited"}),
        ("Show usage by site type", "usage", {"locker_utilisation", "parcels_deposited"}),
        ("How is carrier performance?", "performance", {"pickup_rate", "return_rate"}),
        ("What was the volume in 2026?", "volume", {"parcels_deposited", "parcels_collected"}),
    ],
)
def test_each_ambiguity_term_is_flagged(question: str, term: str, options: set[str]) -> None:
    amb = resolve_question(question).ambiguous_terms()
    assert [t.term for t in amb] == [term]
    assert {o.metric_id for o in amb[0].options} == options


@pytest.mark.parametrize(
    "question",
    [
        SCENARIO,
        "What was the pickup rate by region in 2026?",
        "Show pickup rate and return rate by carrier",
        "Monthly return-to-carrier rate for the last 6 months",
        "How many parcels were deposited at campus sites in Q2?",
        "What is the median dwell time by site type?",
        "How many lockers are in service?",
        "What was locker utilisation in November?",
        "Which carrier has the most parcels collected?",
        "The quick brown fox performs well",
        "",
    ],
)
def test_nothing_ordinary_is_flagged(question: str) -> None:
    assert resolve_question(question).ambiguous_terms() == []


def test_longest_phrase_wins() -> None:
    r = resolve_question("pickup rate")
    assert [(t.term, [m.id for m in t.matches]) for t in r.terms] == [
        ("pickup rate", ["pickup_rate"])
    ]
    assert ids(resolve_question("return-to-carrier rate")) == [("metric", "return_rate")]
    assert ids(resolve_question("Return to carrier rate by region")) == [
        ("metric", "return_rate"),
        ("dimension", "region"),
    ]


def test_naming_a_candidate_metric_in_full_settles_an_ambiguous_word() -> None:
    r = resolve_question("Compare performance, meaning pickup rate, by region")
    assert r.ambiguous_terms() == []
    assert ("metric", "pickup_rate") in ids(r)
    r = resolve_question("What was the volume of parcels collected?")
    assert r.ambiguous_terms() == []


def test_a_single_loose_word_does_not_settle_an_ambiguous_word() -> None:
    r = resolve_question("usage vs deposits by month")
    assert [t.term for t in r.ambiguous_terms()] == ["usage"]
    r = resolve_question("volume, pickup or return?")
    assert [t.term for t in r.ambiguous_terms()] == ["volume"]


def test_outside_the_data_matches_nothing() -> None:
    r = resolve_question("What was the revenue per locker last quarter?")
    assert r.terms == []
    assert ranges(r) == [(date(2026, 7, 1), date(2026, 10, 1))]


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("last month", date(2026, 11, 1), date(2026, 12, 1)),
        ("this month", date(2026, 12, 1), date(2027, 1, 1)),
        ("last quarter", date(2026, 7, 1), date(2026, 10, 1)),
        ("this quarter", date(2026, 10, 1), date(2027, 1, 1)),
        ("Q2 2026", date(2026, 4, 1), date(2026, 7, 1)),
        ("q4 of 2025", date(2025, 10, 1), date(2026, 1, 1)),
        ("2025 Q1", date(2025, 1, 1), date(2025, 4, 1)),
        ("Q3", date(2026, 7, 1), date(2026, 10, 1)),
        ("in 2026", date(2026, 1, 1), date(2027, 1, 1)),
        ("during 2025", date(2025, 1, 1), date(2026, 1, 1)),
        ("year to date", date(2026, 1, 1), date(2026, 12, 1)),
        ("YTD", date(2026, 1, 1), date(2026, 12, 1)),
        ("last 6 months", date(2026, 6, 1), date(2026, 12, 1)),
        ("past three months", date(2026, 9, 1), date(2026, 12, 1)),
        ("last 30 days", date(2026, 11, 1), date(2026, 12, 1)),
        ("last year", date(2025, 1, 1), date(2026, 1, 1)),
        ("this year", date(2026, 1, 1), date(2027, 1, 1)),
        ("last week", date(2026, 11, 23), date(2026, 11, 30)),
        ("yesterday", date(2026, 11, 30), date(2026, 12, 1)),
        ("in October", date(2026, 10, 1), date(2026, 11, 1)),
        ("March 2026", date(2026, 3, 1), date(2026, 4, 1)),
        ("in December", date(2025, 12, 1), date(2026, 1, 1)),  # the latest complete December
        ("in may", date(2026, 5, 1), date(2026, 6, 1)),
        ("in the third quarter of 2026", date(2026, 7, 1), date(2026, 10, 1)),
        ("in the fourth quarter 2025", date(2025, 10, 1), date(2026, 1, 1)),
        ("in the first half of 2026", date(2026, 1, 1), date(2026, 7, 1)),
        ("in the second half of 2025", date(2025, 7, 1), date(2026, 1, 1)),
        ("in H2 2026", date(2026, 7, 1), date(2027, 1, 1)),
        ("on 1 March 2026", date(2026, 3, 1), date(2026, 3, 2)),
        ("on March 5, 2026", date(2026, 3, 5), date(2026, 3, 6)),
        ("on 5th of March 2026", date(2026, 3, 5), date(2026, 3, 6)),
        ("on 2026-03-05", date(2026, 3, 5), date(2026, 3, 6)),
        ("in Dec 2025", date(2025, 12, 1), date(2026, 1, 1)),
        ("in Sept. 2025", date(2025, 9, 1), date(2025, 10, 1)),
    ],
)
def test_time_phrases_resolve_against_the_as_of_date(text: str, start: date, end: date) -> None:
    r = resolve_question(f"Show parcels deposited {text}")
    assert ranges(r) == [(start, end)], text


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("in the first half of last year", date(2025, 1, 1), date(2025, 7, 1)),
        ("in the first half of this year", date(2026, 1, 1), date(2026, 7, 1)),
        ("in the second half of last year", date(2025, 7, 1), date(2026, 1, 1)),
        ("in the third quarter of this year", date(2026, 7, 1), date(2026, 10, 1)),
        ("in the first quarter of last year", date(2025, 1, 1), date(2025, 4, 1)),
        ("in Q3 of last year", date(2025, 7, 1), date(2025, 10, 1)),
        ("in Q1 last year", date(2025, 1, 1), date(2025, 4, 1)),
        ("in Q2 this year", date(2026, 4, 1), date(2026, 7, 1)),
        ("in last year's Q3", date(2025, 7, 1), date(2025, 10, 1)),
        ("in H2 last year", date(2025, 7, 1), date(2026, 1, 1)),
        ("in March of last year", date(2025, 3, 1), date(2025, 4, 1)),
        ("in December last year", date(2025, 12, 1), date(2026, 1, 1)),
        ("in March this year", date(2026, 3, 1), date(2026, 4, 1)),
        ("last year in March", date(2025, 3, 1), date(2025, 4, 1)),
        ("in March of 2025", date(2025, 3, 1), date(2025, 4, 1)),
        ("in Q3 '25", date(2025, 7, 1), date(2025, 10, 1)),
        ("in Q3 FY2025", date(2025, 7, 1), date(2025, 10, 1)),
        ("in FY2025 Q3", date(2025, 7, 1), date(2025, 10, 1)),
        ("in the last quarter of 2025", date(2025, 10, 1), date(2026, 1, 1)),
        ("in the last quarter of last year", date(2025, 10, 1), date(2026, 1, 1)),
        ("in the final half of 2025", date(2025, 7, 1), date(2026, 1, 1)),
    ],
)
def test_a_part_of_a_year_gets_one_hint_for_the_year_it_names(
    text: str, start: date, end: date
) -> None:
    r = resolve_question(f"Show parcels deposited {text}")
    assert ranges(r) == [(start, end)], text


def test_two_quarters_each_take_their_own_relative_year() -> None:
    r = resolve_question("pickup rate in Q3 last year versus Q3 this year")
    assert ranges(r) == [
        (date(2025, 7, 1), date(2025, 10, 1)),
        (date(2026, 7, 1), date(2026, 10, 1)),
    ]


def test_last_quarter_of_the_year_is_not_the_previous_quarter() -> None:
    assert resolve_question("pickup rate in the last quarter of the year").time_hints == []


def test_may_the_verb_is_not_a_month() -> None:
    assert resolve_question("may I see parcels by region").time_hints == []


def test_a_bare_year_after_of_is_not_a_hint() -> None:
    assert resolve_question("what is the total of 2026 parcels").time_hints == []


def test_a_long_phrase_gives_one_hint_with_its_own_text() -> None:
    r = resolve_question("How many parcels were deposited in the third quarter of 2026?")
    assert [h.phrase for h in r.time_hints] == ["third quarter of 2026"]


def test_q3_in_2026_is_one_hint_not_two() -> None:
    r = resolve_question("median dwell time for Q3 in 2026")
    assert ranges(r) == [(date(2026, 7, 1), date(2026, 10, 1))]


def test_time_phrases_use_the_model_as_of_never_the_clock() -> None:
    model = semantic().model_copy(update={"as_of": date(2027, 3, 15)})
    r = resolve_question("last month and last quarter", model)
    assert r.as_of == date(2027, 3, 15)
    assert ranges(r) == [
        (date(2027, 2, 1), date(2027, 3, 1)),
        (date(2026, 10, 1), date(2027, 1, 1)),
    ]


def test_resolve_terms_for_the_tool() -> None:
    r = resolve_terms(["pickup rate", "active lockers", "Region", "revenue", "last month"])
    by_term = {t.term: t for t in r.terms}
    assert [m.id for m in by_term["pickup rate"].matches] == ["pickup_rate"]
    assert not by_term["pickup rate"].ambiguous
    assert by_term["active lockers"].ambiguous and len(by_term["active lockers"].options) == 2
    assert [(m.kind, m.id) for m in by_term["Region"].matches] == [("dimension", "region")]
    assert by_term["revenue"].matches == [] and "decline" in by_term["revenue"].note
    assert by_term["last month"].matches == []
    assert ranges(r) == [(date(2026, 11, 1), date(2026, 12, 1))]


def test_resolve_terms_catches_ambiguity_inside_a_longer_term() -> None:
    r = resolve_terms(["how busy"])
    assert r.terms[0].ambiguous and r.terms[0].term == "how busy"


def test_both_entry_points_agree() -> None:
    a = resolve_question("usage")
    b = resolve_terms(["usage"])
    assert [o.metric_id for o in a.terms[0].options] == [o.metric_id for o in b.terms[0].options]


@pytest.mark.parametrize("phrase", ["Jan-Mar 2026", "january to march 2026", "Jan \u2013 Mar 2026"])
def test_a_span_of_months_is_one_range(phrase: str) -> None:
    r = resolve_question(f"Parcels deposited {phrase}")
    assert ranges(r) == [(date(2026, 1, 1), date(2026, 4, 1))]
