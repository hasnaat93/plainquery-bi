# Pilot plan for Larkbox (an invented client)

This is a plan for a fictional client, written to show how a deployment would be run. Nothing here has been done and no number below has been measured. The thresholds are proposals to agree with the client before the pilot starts. Larkbox is invented and all data in this repository is synthetic.

## Goal of the pilot

Find out, with the analyst team watching, whether governed answers match what the analysts would have written, for the questions managers actually ask. The pilot does not replace anyone and does not change what managers are told until the stop criteria below are met.

## Scope

- Users: the network operations managers and carrier account managers named in `docs/brief.md`, plus the two BI analysts as reviewers.
- Data: read-only access to the same tables the analysts use. No write access, no customer-level data. The restricted pseudonymous column stays out of the deployed database.
- Questions: the metrics in `semantic/metrics.yaml`. Anything else goes to free SQL, which the result marks as such.
- Out of scope for the pilot: the non-goals in `docs/brief.md`.

## Weeks 0 to 1: agree the definitions

1. Walk through each metric with the owner named in the YAML. Compare the written definition with how the owner counts today.
2. Write down every place where two people give two answers (the brief lists four). Each one becomes a definition decision with a named owner, or an ambiguity that the system asks about.
3. Collect 30 to 50 real questions from the analysts' request chat for the last two months. Write the analyst's answer for each as the reference. This is the client's gold set, and it is separate from the synthetic one in this repository.

## Weeks 1 to 5: shadow mode, four weeks

- Managers ask as they do today. The analyst answers as today.
- The same question is also put to the assistant by the analyst. The analyst does not show the assistant's answer to the manager.
- For each question the analyst records: matches the analyst's result (yes or no), definition used, time to review, and whether the assistant asked a question, declined or answered.
- Every mismatch is classified: wrong definition, wrong time range, wrong dimension, free SQL error, wrong decline, wrong clarification, other. The classification is reviewed weekly with the semantic-layer owner.

## Success criteria (proposed)

- A match rate on answerable questions that the analysts and the operations manager agree is good enough to show managers. The number is set before week 1, not after the results.
- No answer in which a number was stated that is not in the result set (the system's own check, reviewed by sampling).
- Every mismatch has a recorded cause, and every definition cause has a decision.
- The analysts judge the review time per answer to be lower than the time to write the query.

## Stop criteria (proposed)

Stop and fix before continuing if any of these happens:

- A restricted column, or any value from it, appears in a result or an answer.
- A query that changes data runs (it should not be possible, so this would mean the guard or database settings are wrong).
- Two definitions of the same metric are in use at once with no owner decision.
- Spend per question exceeds the budget set with the client.
- The analysts lose confidence and ask to stop. This criterion needs no further justification.

## Who owns what

- **Semantic layer owner:** one named person on the client side (proposed: one of the two BI analysts) owns `semantic/metrics.yaml` and decides every definition. Each metric already has an `owner` field for the business owner of the definition.
- **Operations manager (a named person):** decides whether a definition change is a business change or a fix.
- **Engineering:** owns the guard, the engine settings and the deployment.

## Definition change process

1. A request names the metric, the change and the reason. The business owner approves.
2. The change is made with the `add-metric` skill (`.claude/skills/add-metric/SKILL.md`): edit the YAML, run `plainquery lint`, add or update a gold case with a reference query written independently of the YAML, run `python -m evals.run_deterministic -k <case>`.
3. Reviewed in a pull request. The definition hash of the metric changes with every edit, and the metric version is bumped.
4. Recorded runs and any saved answers that used the metric are marked stale (the stored prompt hash and the digest check do this) and are re-made, not edited.
5. The change is announced to managers with the old and new definition side by side.

## Risks

| Risk | Why it matters | Control in this repository | What the pilot adds |
|---|---|---|---|
| Wrong definitions | A fluent, wrong answer is worse than no answer | Governed metrics with owners; clarify on ambiguous terms; every governed answer shows the definition and its hash | Owner review in week 0; mismatch classification each week |
| Definition drift | People change a filter and forget to say so | Lint, gold cases compared by result set, hash change on every edit | Change process above; no edits outside it |
| Prompt injection through data | Free-text fields (site names, fault notes) can contain instructions | Tool results marked as untrusted; the model has no write or file tools; the guard and gates run regardless of what the model says | Review free-text fields in the real data for instruction-like text |
| Unsupported numbers in answers | Managers copy numbers into decks | Every number in an answer is bound to a result cell; unbound numbers are rejected | Sampling of answers each week. Known weak spots are listed in `docs/design.md` section 6 and must be closed or accepted before the pilot starts |
| Truncated or partial results | A series that stops early looks complete | A row cap with a truncated flag on free SQL; see `docs/design.md` section 6 for the governed cap | Fix before the pilot, then check row counts in review |
| Cost | Model calls cost money per question | A cost ledger and a budget cap exist for evals, not for live use | Set a per-question and a monthly budget with the client; add a hard stop before real use |
| Data exposure | A pseudonymous column leaving the system | Column removed from the deployed file, denied by name, whole-row tricks rejected, session read-only | Confirm what the client's real tables hold before anything is connected |
| Over-trust | Managers stop checking | A result is marked as a governed metric or free SQL | Shadow mode keeps the analyst in the loop until the criteria are met |

## What is not planned

Production hosting, authentication, a query history store and a public endpoint are outside this plan. Moving off DuckDB to the client's warehouse is a separate piece of work: the guard and the semantic layer would stay, the engine and the SQL dialect would change.
