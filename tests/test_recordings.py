"""AC23: the three recordings (R1 to R3) are real traces of this repo's loop, with their provenance.

Every assertion reads the committed files. The only thing hard-coded is the outcome kind each
question is expected to end in (plan section 4), and that kind is also checked against what the
recording shows happened. The replay test re-executes every tool call against the hosted data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from plainquery import config
from plainquery.agent.loop import replay_run
from plainquery.agent.prompts import prompt_hash
from plainquery.agent.trace import StopReason, Trace
from plainquery.commands.record import QUESTIONS, Attempts, load_attempts
from plainquery.eval_models import SpendLedger
from plainquery.tools.registry import build_toolbox

RECORDINGS = config.RECORDINGS_DIR
IDS = ["r1", "r2", "r3"]
EXPECTED_KIND = {"r1": "answer", "r2": "clarify", "r3": "decline"}
EXPECTED_STOP = {
    "r1": StopReason.FINAL_ANSWER,
    "r2": StopReason.FINAL_CLARIFY,
    "r3": StopReason.FINAL_DECLINE,
}


def _trace(run_id: str) -> Trace:
    return Trace.model_validate_json((RECORDINGS / f"run-{run_id}.json").read_text("utf-8"))


@pytest.fixture(scope="module")
def attempts() -> Attempts:
    return load_attempts(RECORDINGS)


def test_ac23_the_recordings_folder_holds_exactly_the_three_runs_and_the_ledger() -> None:
    names = sorted(p.name for p in RECORDINGS.iterdir() if p.is_file() and p.name != ".gitkeep")
    assert names == ["attempts.json", "run-r1.json", "run-r2.json", "run-r3.json"]


@pytest.mark.parametrize("run_id", IDS)
def test_ac23_a_recording_is_a_valid_trace_with_full_provenance(
    run_id: str, attempts: Attempts
) -> None:
    trace = _trace(run_id)
    h = trace.header
    assert h.run_id == run_id
    assert h.question == QUESTIONS[run_id]
    assert h.arm == "governed"
    assert h.driver == "claude-code"
    assert h.model == config.DEFAULT_MODEL
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", h.date)
    assert re.fullmatch(r"[0-9a-f]{16}", h.prompt_hash)
    assert h.steps == len(trace.steps) >= 1
    assert h.tokens.output_tokens > 0
    assert h.tokens.input_tokens + h.tokens.cache_read_tokens + h.tokens.cache_write_tokens > 0
    assert h.tokens.cost_usd is not None and h.tokens.cost_usd > 0
    assert h.tokens.output_tokens == sum(s.usage.output_tokens for s in trace.steps)
    assert all(s.latency_ms > 0 for s in trace.steps)
    # The counts in the header are the counts in the ledger, and the ledger is consistent.
    entry = attempts.root[run_id]
    assert entry.question == h.question
    assert entry.recorded is True
    assert (h.runs_made, h.runs_discarded) == (entry.runs_made, entry.runs_discarded)
    assert entry.runs_made >= 1
    assert entry.runs_discarded == entry.runs_made - 1
    assert entry.runs_made <= 3


def test_ac23_the_ledger_has_the_three_questions_and_dated_notes_for_every_discard(
    attempts: Attempts,
) -> None:
    assert sorted(attempts.root) == IDS
    for entry in attempts.root.values():
        assert len(entry.notes) >= entry.runs_discarded  # every discard says why
        for n in entry.notes:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", n.date)
            assert n.note.strip()
            assert 1 <= n.run <= entry.runs_made


def test_ac23_every_attempt_is_in_the_spend_ledger() -> None:
    ledger = SpendLedger.model_validate_json((config.RESULTS_DIR / "spend.json").read_text("utf-8"))
    attempts = load_attempts(RECORDINGS)
    for run_id, entry in attempts.root.items():
        runs = [e for e in ledger.entries if re.fullmatch(rf"record {run_id} run \d+", e.purpose)]
        assert len(runs) == entry.runs_made
        assert all(e.usd > 0 and e.steps >= 1 for e in runs)


@pytest.mark.parametrize("run_id", IDS)
def test_ac23_the_outcome_kind_matches_what_happened(run_id: str) -> None:
    trace = _trace(run_id)
    o = trace.outcome
    assert o.kind == EXPECTED_KIND[run_id]
    assert o.stop_reason is EXPECTED_STOP[run_id]
    last = trace.steps[-1]
    assert last.final is not None and last.final.kind == o.kind
    assert last.final_status == "accepted"
    # Earlier steps made tool calls only, or had a final that was rejected and repaired.
    for s in trace.steps[:-1]:
        assert s.final is None or s.final_status != "accepted"
    called = [c.name for s in trace.steps for c in s.calls]
    if o.kind == "answer":
        assert o.claims and o.result_ids and o.chart is not None
        assert "run_metric" in called
        ok_results = {c.result_id for s in trace.steps for c in s.calls if c.ok and c.result_id}
        assert set(o.result_ids) <= ok_results
        assert o.text and "{c" not in o.text and len(o.claims) == len(last.final.claims)
    elif o.kind == "clarify":
        assert len(o.options) >= 2
        assert not any(n in called for n in ("run_metric", "run_sql"))
        assert trace.resolver is not None
        flagged = {opt.metric_id for t in trace.resolver.terms if t.ambiguous for opt in t.options}
        assert {opt.metric_id for opt in o.options} <= flagged
    else:
        assert o.reason and o.reason.strip()
        assert not any(n in called for n in ("run_metric", "run_sql"))


def test_ac23_r2_the_server_resolver_flagged_the_term_the_model_asked_about() -> None:
    trace = _trace("r2")
    assert trace.resolver is not None
    ambiguous = [t for t in trace.resolver.terms if t.ambiguous]
    assert ambiguous, "the server-side resolver did not flag an ambiguous term"
    ids = {o.metric_id for o in trace.outcome.options}
    assert ids == {"lockers_in_service", "lockers_with_deposits"}
    ranges = [o.time_range for o in trace.outcome.options if o.time_range]
    assert all(r == {"from": "2026-11-01", "to": "2026-12-01"} for r in ranges)


def test_ac23_r1_numbers_are_bound_to_cells_of_recorded_results() -> None:
    trace = _trace("r1")
    assert trace.outcome.text is not None
    # No literal digit in the final model text: every figure came through a claim.
    final = trace.steps[-1].final
    assert final is not None
    bare = re.sub(r"\{c\d+\}|\b(?:19|20)\d{2}\b|\bQ[1-4]\b", "", final.text)
    assert not re.search(r"\d", bare)
    assert {c.id for c in trace.outcome.claims} == set(re.findall(r"\{(c\d+)\}", final.text))
    for c in trace.outcome.claims:
        assert c.value_text in trace.outcome.text


@pytest.mark.parametrize("run_id", IDS)
def test_ac16_ac23_replay_over_the_hosted_tools_matches_every_call(
    run_id: str, hosted_db_path: Path
) -> None:
    trace = _trace(run_id)
    result = replay_run(trace, build_toolbox("governed"))
    calls = [c for s in result.steps for c in s.calls]
    assert len(calls) == sum(len(s.calls) for s in trace.steps)
    assert all(c.live == "match" for c in calls)
    assert result.diverged is False
    assert result.outcome.kind == trace.outcome.kind
    assert result.outcome.text == trace.outcome.text
    # The recordings were made with the prompts in the repo now. If a prompt or a tool
    # description changes, record again (docs: never edit a trace).
    assert result.prompt_stale is False
    assert trace.header.prompt_hash == prompt_hash("governed")


def test_ac23_recordings_are_the_models_own_serialisation() -> None:
    for run_id in IDS:
        path = RECORDINGS / f"run-{run_id}.json"
        text = path.read_text("utf-8")
        assert text == Trace.model_validate_json(text).model_dump_json(indent=2) + "\n"
        data: Any = json.loads(text)
        assert set(data) == {"header", "resolver", "steps", "outcome"}
