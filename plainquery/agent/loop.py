"""The agent loop. Plan 3.6 (limits, gates) and AC11 to AC16.

The loop asks the driver for the next step, validates tool input, applies gates, runs the tool,
appends results (ONE user message for parallel calls), and repeats with step, wall-time, tool-error
and repair limits from config. Every stop is a StopReason in the Trace. Before the first model step
it runs toolbox.resolve_question(question) itself and keeps the flags in RunState.

Decisions where the plan is silent:
  * A step needs a tool call or a final. A decision with neither is a tool error.
  * A decision with a final AND tool calls: the tool calls are NOT executed (a decline must never
    trigger a query); each gets an error result saying so, and the final is judged on its own.
    These unexecuted calls do not count as tool errors.
  * More than max_tool_calls_per_step calls: the extra calls get an error result and do not run;
    together they count as ONE tool error for the step.
  * Wall time is checked at the start of each step, with the injected clock.
  * "2 failed repairs": the first rejected final and the next two are repairs; the third rejection
    of a final withholds the answer.
  * A driver that raises anything other than DriverError is treated as a non-retryable driver error.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, cast

from plainquery.agent.drivers.base import (
    Block,
    Driver,
    Message,
    StepRequest,
    StepResponse,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from plainquery.agent.drivers.replay import ReplayDriver, ReplayExhausted
from plainquery.agent.policy import RunState, gate_final, gate_tool_call, init_state
from plainquery.agent.prompts import (
    build_system_prompt,
    prompt_hash,
    render_first_message,
    render_tool_result,
)
from plainquery.agent.schemas import FinalOutput, ToolCallDecision
from plainquery.agent.trace import (
    Outcome,
    ReplayResult,
    ReplayStepResult,
    ResultView,
    StepRecord,
    StopReason,
    ToolCallRecord,
    Trace,
    TraceHeader,
    Usage,
    tool_result_digest,
)
from plainquery.agent.verify import VerifyContext, referenced_result_ids, verify_final
from plainquery.config import (
    DRIVER_RETRIES,
    MAX_ANSWER_REPAIRS,
    MAX_CONSECUTIVE_TOOL_ERRORS,
    MAX_STEPS,
    MAX_TOOL_CALLS_PER_STEP,
    MAX_WALL_S,
    STEP_MAX_TOKENS,
)
from plainquery.errors import DriverError, PlainqueryError
from plainquery.semantic.contracts import ResolveResult
from plainquery.tools.registry import ToolBox, ToolOutcome
from plainquery.tools.results import ResultStore, StoredResult

REPLAY_RESULT_ROWS = 200


@dataclass(frozen=True)
class Limits:
    max_steps: int = MAX_STEPS
    max_wall_s: float = MAX_WALL_S
    max_tool_calls_per_step: int = MAX_TOOL_CALLS_PER_STEP
    max_consecutive_tool_errors: int = MAX_CONSECUTIVE_TOOL_ERRORS
    max_repairs: int = MAX_ANSWER_REPAIRS
    step_max_tokens: int = STEP_MAX_TOKENS


@dataclass
class AgentRun:
    trace: Trace
    store: ResultStore
    notes: list[str] = field(default_factory=list)


# ---- small helpers ------------------------------------------------------------------------------
def _error_outcome(code: str, message: str, **extra: Any) -> ToolOutcome:
    return ToolOutcome(ok=False, error={"code": code, "message": message, **extra})


def _one_line(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def _summarise(name: str, outcome: ToolOutcome) -> str:
    """One line for the UI."""
    if not outcome.ok:
        err = outcome.error or {}
        codes = [str(r.get("code")) for r in err.get("reasons") or [] if isinstance(r, dict)]
        if codes:
            return _one_line(f"guard rejected: {', '.join(codes)}")
        return _one_line(f"error {err.get('code', 'error')}: {err.get('message', '')}")
    out = outcome.output
    if "columns" in out and "row_count" in out:
        cols = ", ".join(str(c.get("name")) for c in out["columns"] if isinstance(c, dict))
        ref = out.get("metric_ref")
        head = f"{ref['id']}: " if isinstance(ref, dict) and "id" in ref else ""
        cut = " (truncated)" if out.get("truncated") else ""
        return _one_line(f"{head}{out['row_count']} rows{cut}, columns {cols}")
    if isinstance(out.get("tables"), list):
        return f"{len(out['tables'])} tables"
    if isinstance(out.get("metrics"), list):
        return f"{len(out['metrics'])} metrics"
    if isinstance(out.get("terms"), list):
        return f"{len(out['terms'])} terms looked up"
    ref = out.get("ref")
    if isinstance(ref, dict) and "id" in ref:
        return _one_line(f"definition of {ref['id']} version {ref.get('version', '?')}")
    return f"{name} ok"


def _sum_usage(usages: list[Usage]) -> Usage:
    costs = [u.cost_usd for u in usages if u.cost_usd is not None]
    return Usage(
        input_tokens=sum(u.input_tokens for u in usages),
        output_tokens=sum(u.output_tokens for u in usages),
        cache_read_tokens=sum(u.cache_read_tokens for u in usages),
        cache_write_tokens=sum(u.cache_write_tokens for u in usages),
        cost_usd=sum(costs) if costs else None,
    )


def _string_leaves(obj: Any, skip_keys: frozenset[str] = frozenset({"as_of"})) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for k, v in obj.items() if k not in skip_keys for s in _string_leaves(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _string_leaves(v)]
    return []


def _assistant_blocks(resp: StepResponse, calls: list[ToolCallDecision]) -> list[Block]:
    if resp.assistant_blocks:
        return list(resp.assistant_blocks)
    d = resp.decision
    blocks: list[Block] = []
    if d.note:
        blocks.append(TextBlock(text=d.note))
    for c in calls:
        assert c.id is not None
        blocks.append(ToolUseBlock(id=c.id, name=c.name, input=dict(c.input)))
    if d.final is not None:
        payload = d.final.model_dump(mode="json", exclude_none=True)
        if d.final_tool_use_id:
            blocks.append(ToolUseBlock(id=d.final_tool_use_id, name="final", input=payload))
        else:
            blocks.append(TextBlock(text=json.dumps(payload, separators=(",", ":"))))
    if not blocks:
        blocks.append(TextBlock(text="(no output)"))
    return blocks


@dataclass
class _CallResult:
    record: ToolCallRecord
    block: ToolResultBlock
    status: Literal["ok", "error", "skipped", "capped"]


class _Runner:
    def __init__(
        self,
        question: str,
        driver: Driver,
        toolbox: ToolBox,
        run_id: str,
        prior_question: str | None,
        chosen_metric_ids: list[str] | None,
        runs_made: int,
        runs_discarded: int,
        limits: Limits,
        clock: Callable[[], float],
    ) -> None:
        if toolbox.arm not in ("governed", "baseline", "baseline_defs"):
            raise ValueError(f"unknown arm {toolbox.arm!r}")
        self.question = question
        self.driver = driver
        self.toolbox = toolbox
        self.run_id = run_id
        self.prior_question = prior_question
        self.chosen = chosen_metric_ids
        self.runs_made = runs_made
        self.runs_discarded = runs_discarded
        self.limits = limits
        self.clock = clock
        self.arm = cast(Literal["governed", "baseline", "baseline_defs"], toolbox.arm)
        self.notes: list[str] = []
        self.steps: list[StepRecord] = []
        self.usages: list[Usage] = []
        self.trusted_texts: list[str] = []
        self.resolved: ResolveResult | None = None
        self.state: RunState | None = None

    # ---- trace assembly ----
    def _trace(self, outcome: Outcome) -> AgentRun:
        header = TraceHeader(
            run_id=self.run_id,
            question=self.question,
            arm=self.arm,
            driver=self.driver.name,
            model=self.driver.model,
            date=date.today().isoformat(),
            prompt_hash=prompt_hash(self.arm),
            steps=len(self.steps),
            tokens=_sum_usage(self.usages),
            runs_made=self.runs_made,
            runs_discarded=self.runs_discarded,
            clarification_of=self.prior_question,
            chosen_metric_ids=list(self.chosen or []),
        )
        trace = Trace(header=header, resolver=self.resolved, steps=self.steps, outcome=outcome)
        return AgentRun(trace=trace, store=self.toolbox.store, notes=self.notes)

    def _stopped(self, reason: StopReason, why: str) -> AgentRun:
        return self._trace(Outcome(kind="stopped", stop_reason=reason, reason=why))

    # ---- one tool call ----
    def _run_call(self, call: ToolCallDecision, position: int, final_present: bool) -> _CallResult:
        assert call.id is not None and self.state is not None
        state = self.state
        tb = self.toolbox
        status: Literal["ok", "error", "skipped", "capped"] = "error"
        executed = False
        outcome: ToolOutcome

        if final_present:
            status = "skipped"
            outcome = _error_outcome(
                "not_executed", "Not executed: a step with a final output must not call tools."
            )
        elif position >= self.limits.max_tool_calls_per_step:
            status = "capped"
            outcome = _error_outcome(
                "too_many_tool_calls",
                f"Not executed: at most {self.limits.max_tool_calls_per_step} tool calls per step.",
            )
        elif call.input_error is not None:
            outcome = _error_outcome(
                "invalid_tool_input", f"Tool input could not be parsed: {call.input_error}"
            )
        else:
            issue = gate_tool_call(state, call.name, tb.tool_names())
            if issue is not None:
                outcome = _error_outcome(issue.code, issue.message)
            else:
                try:
                    tb.validate(call.name, dict(call.input))
                except PlainqueryError as e:
                    outcome = _error_outcome(e.code, e.message)
                else:
                    executed = True
                    try:
                        outcome = tb.call(call.name, dict(call.input))
                    except Exception as e:  # a tool bug must not end the run with a traceback
                        self.notes.append(f"tool {call.name} raised {type(e).__name__}: {e}")
                        outcome = _error_outcome("tool_failed", "The tool failed unexpectedly.")
        if executed:
            if call.name == "run_sql":
                state.run_sql_calls += 1
            if outcome.ok:
                status = "ok"
                if outcome.result_id:
                    state.successful_result_ids.append(outcome.result_id)
                if call.name in ("describe_metric", "list_metrics"):
                    self.trusted_texts.extend(_string_leaves(outcome.output))

        body = outcome.output if outcome.ok else (outcome.error or {})
        err = outcome.error or {}
        guard_codes = (
            [
                str(r["code"])
                for r in err.get("reasons") or []
                if isinstance(r, dict) and "code" in r
            ]
            if not outcome.ok
            else []
        )
        record = ToolCallRecord(
            id=call.id,
            name=call.name,
            input=dict(call.input),
            input_error=call.input_error,
            ok=outcome.ok,
            result_id=outcome.result_id if outcome.ok else None,
            result_digest=tool_result_digest(body),
            result_summary=_summarise(call.name, outcome),
            guard_codes=guard_codes,
        )
        block = ToolResultBlock(
            tool_use_id=call.id, content=render_tool_result(outcome), is_error=not outcome.ok
        )
        return _CallResult(record, block, status)

    # ---- a final output ----
    def _judge_final(
        self, final: FinalOutput
    ) -> tuple[Literal["accepted", "rejected_gate", "rejected_verify"], list[str], Any]:
        """Returns (status, issue strings, VerifyResult or None)."""
        assert self.state is not None
        gate = gate_final(self.state, final)
        if gate:
            return "rejected_gate", [f"{g.code}: {g.message}" for g in gate], None
        if final.kind != "answer":
            return "accepted", [], None
        question = self.question + (f" {self.prior_question}" if self.prior_question else "")
        vr = verify_final(
            final, self.toolbox.store, VerifyContext(question=question, texts=self.trusted_texts)
        )
        if not vr.ok:
            return "rejected_verify", [f"{i.code}: {i.detail}" for i in vr.issues], vr
        return "accepted", [], vr

    def _accepted_outcome(self, final: FinalOutput, vr: Any) -> Outcome:
        if final.kind == "answer":
            return Outcome(
                kind="answer",
                stop_reason=StopReason.FINAL_ANSWER,
                text=vr.rendered_text,
                claims=vr.claims,
                chart=final.chart,
                result_ids=referenced_result_ids(final),
            )
        if final.kind == "clarify":
            return Outcome(
                kind="clarify",
                stop_reason=StopReason.FINAL_CLARIFY,
                text=final.text or None,
                options=final.options,
            )
        return Outcome(
            kind="decline",
            stop_reason=StopReason.FINAL_DECLINE,
            text=final.text or None,
            reason=final.reason,
        )

    def _withheld(self, final: FinalOutput, status: str, issues: list[str]) -> Outcome:
        assert self.state is not None
        store_ids = self.toolbox.store.ids()
        ids = [r for r in referenced_result_ids(final) if r in store_ids]
        codes = ", ".join(i.split(":", 1)[0] for i in issues)
        head = (
            "numbers could not be verified"
            if status == "rejected_verify"
            else "the final output was rejected"
        )
        return Outcome(
            kind="withheld",
            stop_reason=StopReason.ANSWER_WITHHELD,
            reason=f"{head} ({codes})",
            result_ids=ids or list(self.state.successful_result_ids),
        )

    # ---- main loop ----
    def run(self) -> AgentRun:
        lim = self.limits
        t0 = self.clock()
        self.resolved = self.toolbox.resolve_question(self.prior_question or self.question)
        state = init_state(self.question, self.resolved, self.chosen)
        self.state = state
        tools = self.toolbox.specs()
        system = build_system_prompt(self.arm, tools)
        messages: list[Message] = [
            Message(
                role="user",
                content=[
                    TextBlock(
                        text=render_first_message(
                            self.question,
                            self.resolved,
                            self.prior_question,
                            arm=self.arm,
                            chosen_metric_ids=self.chosen,
                        )
                    )
                ],
            )
        ]

        for index in range(lim.max_steps):
            if self.clock() - t0 > lim.max_wall_s:
                return self._stopped(StopReason.WALL_TIME, f"stopped after {lim.max_wall_s:g} s")
            state.step = index
            request = StepRequest(
                system=system,
                tools=tools,
                messages=list(messages),
                step_index=index,
                max_tokens=lim.step_max_tokens,
                arm=self.arm,
            )
            resp, failure = self._ask(request)
            if resp is None:
                assert failure is not None
                self.notes.append(f"driver error: {type(failure).__name__}: {failure}")
                code = failure.code if isinstance(failure, DriverError) else "driver_failed"
                detail = failure.message if isinstance(failure, ReplayExhausted) else code
                return self._stopped(StopReason.DRIVER_ERROR, f"driver error: {detail}")
            self.usages.append(resp.usage)
            d = resp.decision

            if resp.stop_reason != "end":
                self.steps.append(
                    StepRecord(
                        index=index,
                        note=d.note,
                        usage=resp.usage,
                        latency_ms=resp.latency_ms,
                        driver_stop=resp.stop_reason,
                    )
                )
                if resp.stop_reason == "refusal":
                    return self._stopped(StopReason.MODEL_REFUSAL, "the model refused")
                return self._stopped(
                    StopReason.MAX_TOKENS, "the model's reply hit the token limit and was discarded"
                )

            calls = [
                c if c.id else c.model_copy(update={"id": f"c{index + 1}_{n}"})
                for n, c in enumerate(d.tool_calls, start=1)
            ]
            assistant = Message(role="assistant", content=_assistant_blocks(resp, calls))
            record = StepRecord(
                index=index, note=d.note, usage=resp.usage, latency_ms=resp.latency_ms
            )
            user_blocks: list[Block] = []

            if not calls and d.final is None:
                state.consecutive_tool_errors += 1
                user_blocks.append(
                    TextBlock(
                        text="Your step had no tool call and no final output. Call a tool, or give "
                        "a final output."
                    )
                )
            else:
                final_present = d.final is not None
                capped = False
                for position, call in enumerate(calls):
                    res = self._run_call(call, position, final_present)
                    record.calls.append(res.record)
                    user_blocks.append(res.block)
                    if res.status == "ok":
                        state.consecutive_tool_errors = 0
                    elif res.status == "error" or (res.status == "capped" and not capped):
                        state.consecutive_tool_errors += 1
                        capped = capped or res.status == "capped"  # one error per step for the cap
                if d.final is not None:
                    record.final = d.final
                    status, issues, vr = self._judge_final(d.final)
                    record.final_status = status
                    record.final_issues = issues
                    if status == "accepted":
                        self.steps.append(record)
                        return self._trace(self._accepted_outcome(d.final, vr))
                    state.repairs += 1
                    if state.repairs > lim.max_repairs:
                        self.steps.append(record)
                        return self._trace(self._withheld(d.final, status, issues))
                    feedback = (
                        f"Your final output was rejected (repair {state.repairs} of "
                        f"{lim.max_repairs}). Fix every item and give the final output again:\n"
                        + "\n".join(f"- {i}" for i in issues)
                    )
                    if d.final_tool_use_id:
                        user_blocks.append(
                            ToolResultBlock(
                                tool_use_id=d.final_tool_use_id, content=feedback, is_error=True
                            )
                        )
                    else:
                        user_blocks.append(TextBlock(text=feedback))

            self.steps.append(record)
            messages.append(assistant)
            messages.append(Message(role="user", content=user_blocks))
            if state.consecutive_tool_errors >= lim.max_consecutive_tool_errors:
                return self._stopped(
                    StopReason.REPEATED_TOOL_ERRORS,
                    f"stopped: {state.consecutive_tool_errors} tool errors in a row",
                )
        return self._stopped(StopReason.MAX_STEPS, f"stopped after {lim.max_steps} steps")

    def _ask(self, request: StepRequest) -> tuple[StepResponse | None, Exception | None]:
        attempt = 0
        while True:
            try:
                return self.driver.next_step(request), None
            except DriverError as e:
                if e.retryable and attempt < DRIVER_RETRIES:
                    attempt += 1
                    continue
                return None, e
            except Exception as e:  # a driver bug must not end the run with a traceback
                return None, e


def run_agent(
    question: str,
    *,
    driver: Driver,
    toolbox: ToolBox,
    run_id: str = "r1",
    prior_question: str | None = None,
    chosen_metric_ids: list[str] | None = None,
    runs_made: int = 1,
    runs_discarded: int = 0,
    limits: Limits | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRun:
    """Run one question to a StopReason. Never raises for model or tool misbehaviour.
    `arm` comes from toolbox.arm. A clarification reply passes prior_question (the earlier
    question, which the resolver runs on) and chosen_metric_ids; `question` is then the user's
    reply."""
    return _Runner(
        question,
        driver,
        toolbox,
        run_id,
        prior_question,
        chosen_metric_ids,
        runs_made,
        runs_discarded,
        limits or Limits(),
        clock,
    ).run()


# ---- replay -------------------------------------------------------------------------------------
def _result_view(r: StoredResult) -> ResultView:
    return ResultView(
        result_id=r.result_id,
        sql=r.sql,
        columns=r.columns,
        rows=r.rows[:REPLAY_RESULT_ROWS],
        row_count=r.row_count,
        truncated=r.truncated or len(r.rows) > REPLAY_RESULT_ROWS,
        metric_ref=r.metric_ref,
        unit_by_column=r.unit_by_column,
        notes=r.notes,
    )


def replay_run(trace: Trace, toolbox: ToolBox, *, limits: Limits | None = None) -> ReplayResult:
    """Feed trace's recorded decisions through run_agent with a ReplayDriver and real tools. Each
    tool call gets live=match|diverged by comparing result_digest with the recording; `prompt_stale`
    compares trace.header.prompt_hash with prompts.prompt_hash(arm).

    `diverged` is True when any call diverged, or the replay made a different number of steps or
    calls, or ended with a different stop reason or text than the recording. A recording that ran
    into the wall-time limit replays on a virtual clock that reaches the limit after the recorded
    steps, so it stops the same way."""
    arm = trace.header.arm
    if toolbox.arm != arm:
        raise ValueError(f"the recording used arm {arm!r} but the toolbox is arm {toolbox.arm!r}")
    lim = limits or Limits()
    driver = ReplayDriver(trace)
    clock: Callable[[], float] = time.monotonic
    if trace.outcome.stop_reason is StopReason.WALL_TIME:

        def clock() -> float:
            return lim.max_wall_s + 1.0 if driver.served >= len(trace.steps) else 0.0

    run = run_agent(
        trace.header.question,
        driver=driver,
        toolbox=toolbox,
        run_id=trace.header.run_id,
        prior_question=trace.header.clarification_of,
        chosen_metric_ids=list(trace.header.chosen_metric_ids),
        runs_made=trace.header.runs_made,
        runs_discarded=trace.header.runs_discarded,
        limits=lim,
        clock=clock,
    )
    diverged = len(run.trace.steps) != len(trace.steps)
    steps: list[ReplayStepResult] = []
    for step in run.trace.steps:
        recorded = trace.steps[step.index] if step.index < len(trace.steps) else None
        calls: list[ToolCallRecord] = []
        for j, call in enumerate(step.calls):
            rec_call = recorded.calls[j] if recorded and j < len(recorded.calls) else None
            same = rec_call is not None and rec_call.result_digest == call.result_digest
            live: Literal["match", "diverged"] = "match" if same else "diverged"
            diverged = diverged or live == "diverged"
            calls.append(call.model_copy(update={"live": live}))
        if recorded is not None and len(recorded.calls) != len(step.calls):
            diverged = True
        steps.append(
            ReplayStepResult(index=step.index, note=step.note, calls=calls, final=step.final)
        )
    o, ro = run.trace.outcome, trace.outcome
    if (o.stop_reason, o.kind, o.text) != (ro.stop_reason, ro.kind, ro.text):
        diverged = True
    store = run.store
    return ReplayResult(
        run_id=trace.header.run_id,
        steps=steps,
        outcome=o,
        diverged=diverged,
        results=[_result_view(store.get(rid)) for rid in store.ids()],
        prompt_stale=trace.header.prompt_hash != prompt_hash(arm),
    )
