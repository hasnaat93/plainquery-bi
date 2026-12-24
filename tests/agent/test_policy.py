"""AC12: the ambiguity gate and the other policy gates."""

from __future__ import annotations

from plainquery.agent.drivers.base import TextBlock
from plainquery.agent.loop import run_agent
from plainquery.agent.policy import (
    RunState,
    gate_final,
    gate_tool_call,
    init_state,
)
from plainquery.agent.schemas import ChartSpec, FinalOutput
from plainquery.agent.trace import StopReason
from tests.agent.scripted import (
    FakeToolBox,
    ScriptedDriver,
    ambiguous_resolve,
    answer,
    call,
    cell_claim,
    clarify,
    decline,
    pickup_by_site_type,
    plain_resolve,
    step,
)

Q = "How many lockers were active last month?"
TWO = [("In service", "lockers_in_service"), ("With deposits", "lockers_with_deposits")]
TOOLS = ["describe_schema", "list_metrics", "run_sql"]


def good_answer(result: str = "r1") -> FinalOutput:
    return answer("Rate was {c1}.", [cell_claim("c1", result, 0, "pickup_rate")])


# ---- init_state ---------------------------------------------------------------------------------
def test_ac12_flags_come_from_the_resolver() -> None:
    st = init_state(Q, ambiguous_resolve())
    assert [(f.term, f.resolved) for f in st.flags] == [("active lockers", False)]
    assert [o.metric_id for o in st.flags[0].options] == [
        "lockers_in_service",
        "lockers_with_deposits",
    ]
    assert init_state("q", plain_resolve([("pickup rate", "pickup_rate")])).flags == []


def test_ac12_a_chosen_option_starts_the_flag_resolved() -> None:
    assert init_state(Q, ambiguous_resolve(), ["lockers_with_deposits"]).flags[0].resolved
    assert not init_state(Q, ambiguous_resolve(), ["pickup_rate"]).flags[0].resolved
    assert not init_state(Q, ambiguous_resolve(), []).flags[0].resolved


# ---- gate_tool_call (d) -------------------------------------------------------------------------
def test_ac12_tool_not_in_the_arm_list() -> None:
    st = RunState(question="q")
    assert gate_tool_call(st, "run_sql", TOOLS) is None
    issue = gate_tool_call(st, "run_metric", TOOLS)
    assert issue is not None and issue.code == "tool_not_available"
    assert "run_metric" in issue.message and "run_sql" in issue.message


def test_ac12_run_sql_cap() -> None:
    st = RunState(question="q", run_sql_calls=3)
    assert gate_tool_call(st, "run_sql", TOOLS) is None
    st.run_sql_calls = 4
    issue = gate_tool_call(st, "run_sql", TOOLS)
    assert issue is not None and issue.code == "run_sql_cap"
    assert gate_tool_call(st, "list_metrics", TOOLS) is None  # only run_sql is capped


# ---- gate_final (a, b, c) -----------------------------------------------------------------------
def state(*, unresolved: bool = False, results: list[str] | None = None) -> RunState:
    st = init_state(Q, ambiguous_resolve() if unresolved else plain_resolve())
    st.successful_result_ids = results if results is not None else ["r1"]
    return st


def test_ac12_answer_rejected_while_a_flag_is_unresolved() -> None:
    issues = gate_final(state(unresolved=True), good_answer())
    assert [i.code for i in issues] == ["unresolved_ambiguity"]
    assert "active lockers" in issues[0].message and "lockers_in_service" in issues[0].message
    st = state(unresolved=True)
    st.flags[0].resolved = True
    assert gate_final(st, good_answer()) == []


def test_ac12_answer_needs_a_referenced_successful_result() -> None:
    no_ref = gate_final(state(), answer("Nothing numeric here."))
    assert [i.code for i in no_ref] == ["no_result_referenced"]
    assert "references no result" in no_ref[0].message
    stranger = gate_final(state(results=["r1"]), good_answer("r2"))
    assert [i.code for i in stranger] == ["no_result_referenced"] and "r2" in stranger[0].message
    assert gate_final(state(results=[]), good_answer("r1"))


def test_ac12_a_chart_reference_counts_even_without_claims() -> None:
    final = answer("Notes mention door jams.", chart=ChartSpec(type="none", result_id="r1"))
    assert gate_final(state(), final) == []


def test_ac12_both_answer_gates_can_fire_together() -> None:
    codes = [i.code for i in gate_final(state(unresolved=True, results=[]), answer("Hi."))]
    assert codes == ["unresolved_ambiguity", "no_result_referenced"]


def test_ac12_clarify_needs_two_options_and_no_result() -> None:
    st = state(unresolved=True, results=[])
    assert gate_final(st, clarify(TWO)) == []
    assert [i.code for i in gate_final(st, clarify(TWO[:1]))] == ["missing_options"]
    assert [i.code for i in gate_final(st, clarify([]))] == ["missing_options"]


def test_ac12_decline_needs_a_reason_and_no_result() -> None:
    st = state(unresolved=True, results=[])
    assert gate_final(st, decline("No revenue data.")) == []
    assert [i.code for i in gate_final(st, decline(reason=""))] == ["missing_reason"]
    assert [i.code for i in gate_final(st, decline(reason="   "))] == ["missing_reason"]


# ---- through the loop: the model never calls resolve_terms --------------------------------------
def test_ac12_answer_to_an_ambiguous_question_is_rejected_though_resolve_terms_was_never_called() -> (
    None
):
    tb = FakeToolBox(resolver=ambiguous_resolve(), query_results=[pickup_by_site_type()])
    drv = ScriptedDriver(
        [
            step(call("run_sql", sql="SELECT n FROM x", purpose="count lockers")),
            step(final=answer("Active lockers: {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")])),
            step(final=clarify(TWO)),
        ]
    )
    run = run_agent(Q, driver=drv, toolbox=tb)
    assert "resolve_terms" not in [n for n, _ in tb.calls]
    rejected = run.trace.steps[1]
    assert rejected.final_status == "rejected_gate"
    assert rejected.final_issues[0].startswith("unresolved_ambiguity")
    assert "lockers_with_deposits" in rejected.final_issues[0]
    msg = drv.requests[2].messages[-1].content[0]
    assert (
        isinstance(msg, TextBlock) and "active lockers" in msg.text and "repair 1 of 2" in msg.text
    )
    o = run.trace.outcome
    assert (o.kind, o.stop_reason) == ("clarify", StopReason.FINAL_CLARIFY)
    assert [x.metric_id for x in o.options] == ["lockers_in_service", "lockers_with_deposits"]


def test_ac12_answering_immediately_without_any_tool_fails_both_gates() -> None:
    tb = FakeToolBox(resolver=ambiguous_resolve())
    drv = ScriptedDriver([step(final=answer("Probably many.")), step(final=clarify(TWO))])
    run = run_agent(Q, driver=drv, toolbox=tb)
    first = run.trace.steps[0]
    assert [i.split(":")[0] for i in first.final_issues] == [
        "unresolved_ambiguity",
        "no_result_referenced",
    ]
    assert run.trace.outcome.stop_reason is StopReason.FINAL_CLARIFY


def test_ac12_an_ambiguous_question_that_is_never_clarified_is_withheld_not_answered() -> None:
    tb = FakeToolBox(resolver=ambiguous_resolve(), query_results=[pickup_by_site_type()])
    steps = [step(call("run_sql", sql="SELECT 1", purpose="p"))]
    steps += [step(final=answer("Rate was {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")]))] * 3
    run = run_agent(Q, driver=ScriptedDriver(steps), toolbox=tb)
    assert run.trace.outcome.kind == "withheld"
    assert "unresolved_ambiguity" in (run.trace.outcome.reason or "")


def test_ac12_the_resolver_runs_on_the_question_and_its_output_is_in_the_first_message() -> None:
    tb = FakeToolBox(resolver=ambiguous_resolve())
    drv = ScriptedDriver([step(final=clarify(TWO))])
    run = run_agent(Q, driver=drv, toolbox=tb)
    assert tb.resolved_questions == [Q]
    first = drv.requests[0].messages[0].content[0]
    assert isinstance(first, TextBlock)
    assert (
        "AMBIGUOUS" in first.text
        and "lockers_in_service" in first.text
        and "last month" in first.text
    )
    assert run.trace.resolver is not None and run.trace.resolver.ambiguous_terms()


def test_ac12_baseline_arms_do_not_see_the_term_lookup_but_the_gate_still_applies() -> None:
    tb = FakeToolBox("baseline", resolver=ambiguous_resolve())
    drv = ScriptedDriver([step(final=answer("Probably many.")), step(final=clarify(TWO))])
    run = run_agent(Q, driver=drv, toolbox=tb)
    first = drv.requests[0].messages[0].content[0]
    assert isinstance(first, TextBlock)
    assert "lockers_in_service" not in first.text and "AMBIGUOUS" not in first.text
    assert "last month" in first.text  # relative dates are told to every arm
    assert run.trace.steps[0].final_status == "rejected_gate"
    assert (
        "lockers_in_service" in run.trace.steps[0].final_issues[0]
    )  # the gate message names the options


def test_ac12_a_clarification_reply_clears_the_flag() -> None:
    tb = FakeToolBox(resolver=ambiguous_resolve(), query_results=[pickup_by_site_type()])
    steps = [
        step(call("run_sql", sql="SELECT 1", purpose="p")),
        step(final=answer("Rate was {c1}.", [cell_claim("c1", "r1", 0, "pickup_rate")])),
    ]
    drv = ScriptedDriver(steps)
    run = run_agent(
        "Lockers in service",
        driver=drv,
        toolbox=tb,
        prior_question=Q,
        chosen_metric_ids=["lockers_in_service"],
    )
    assert run.trace.outcome.stop_reason is StopReason.FINAL_ANSWER
    assert tb.resolved_questions == [Q]  # the resolver ran on the earlier question
    assert (
        run.trace.header.clarification_of == Q and run.trace.header.question == "Lockers in service"
    )
    first = drv.requests[0].messages[0].content[0]
    assert isinstance(first, TextBlock)
    assert (
        Q in first.text
        and "Lockers in service" in first.text
        and "lockers_in_service" in first.text
    )
    assert "resolved" in first.text
