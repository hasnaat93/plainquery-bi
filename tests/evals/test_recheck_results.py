"""The recheck script: it finds a result cut by LIMIT 200 and does not pretend to recheck answers."""

from __future__ import annotations

from pathlib import Path

from evals.recheck_results import _probe, recheck


def test_a_query_that_returned_exactly_200_rows_with_more_behind_it_is_reported(
    hosted_db_path: Path,
) -> None:
    out = _probe("SELECT parcel_id FROM parcels ORDER BY parcel_id LIMIT 200")
    assert out == {"status": "rerun", "row_count": 200, "cut_by_limit_200": True}


def test_a_complete_result_at_200_rows_is_not_reported(hosted_db_path: Path) -> None:
    sql = "SELECT carrier_id FROM carriers ORDER BY carrier_id LIMIT 200"
    assert "cut_by_limit_200" not in _probe(sql)


def test_the_published_files_hold_no_answer_text_so_answers_are_not_rechecked(
    hosted_db_path: Path,
) -> None:
    report = recheck()
    assert report["answers_in_files"] >= 1
    assert report["answers_with_final_text_stored"] == 0
    assert report["stricter_checker_rerun_on_answers"] is False
    assert report["queries_cut_by_the_limit"] == []
