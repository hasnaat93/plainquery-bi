# Discovery brief: Larkbox network analytics

Client: Larkbox, an invented parcel-locker operator in the invented region of Northmere. All data in this repository is synthetic. Prepared as a portfolio exercise by Hasnat Ahmed.

## Who asks, and what

- **Network operations managers** want pickup rate, return-to-carrier rate and locker utilisation by site type, region and carrier.
- **Carrier account managers** want deposits and return-to-carrier rate per carrier.
- **The BI analyst team (2 people)** receive about 40 ad hoc requests a week and write the SQL by hand.

## Today's process and the problem

A manager asks the analyst in chat. The analyst writes SQL against the warehouse tables. Turnaround is about a day. Definitions drift between people:

- "active lockers" is sometimes installed lockers and sometimes lockers with a deposit;
- "pickup rate" sometimes counts parcels that are still inside their hold window;
- test sites and carrier redeliveries inflate counts;
- a cut by local day and a cut by UTC day disagree.

Two managers have quoted different numbers for the same month. These are the stated facts of the invented company, not measurements. This repository measures only its own evaluation.

## Business definitions (plain language)

These are the definitions the governed metrics implement and the gold answers are written from. They are about parcels only.

| Term | Definition |
|---|---|
| Deposit | One row of `parcels`. Redeliveries (`redelivery_of` not null) are not new deposits: count only original deliveries. Sites flagged `is_test` are excluded everywhere. |
| Local day | The calendar day in `Europe/Dublin` of `deposited_at` (stored as naive UTC). Daily, monthly and quarterly cuts use the local day of deposit (cohort by deposit date). |
| Picked up | The parcel has a `collected_at` timestamp (the door-sensor record). The `status` text is typed by an app and can disagree; it is not used. |
| Resolved parcel | A parcel whose hold window has ended on or before the as-of date 2026-12-01 (`expiry_at` at or before 2026-12-01 00:00 UTC). Parcels still inside their hold window are not counted in rates. |
| Pickup rate | Picked-up parcels divided by resolved parcels, over original deliveries at non-test sites. |
| Return-to-carrier rate | Parcels with a `returned_at` timestamp divided by resolved parcels, same population. |
| Dwell time | Hours from `deposited_at` to `collected_at`, for picked-up parcels only. Reported as the median, because a long right tail makes the mean about three times larger. |
| In service (locker, on a day) | Installed on or before that local day and not decommissioned on or before it, at a non-test site. |
| Lockers in service (period) | Lockers in service on the last local day of the period. |
| Lockers with deposits (period) | Distinct lockers that received at least one original delivery in the period. |
| Utilisation | Occupied compartment-days divided by in-service compartment-days. A compartment is occupied on a local day if any parcel (redeliveries included, because they take up physical space) was inside it at any time that day; a parcel still in a locker counts up to the as-of date. |
| As-of date | 2026-12-01. "Last month", "this quarter" and similar phrases resolve against it, never against the current clock. |

Ambiguous words that must trigger a question, not a guess: "active lockers" (in service or with deposits), "usage" (utilisation or parcels deposited), "volume" (parcels deposited or collected), "performance" (pickup rate or return rate).

## Baseline

Analyst turnaround of about one day per request and no shared definitions. The repository's own baseline is the evaluation of an assistant without the semantic layer (arm B) against the governed arm (A). The gold set has 27 cases. The model evaluation ran on 14 of them, one model and one run per case, because of the spend cap. A third arm (B with the metric definitions pasted in) was planned and not run. Results are described, not claimed as a win.

## Success measures (all rerunnable commands)

- Gold-set result-set results for the governed and baseline arms, side by side, with per-case pass and fail.
- Zero hostile queries executed in the guard corpus.
- Zero unbound numbers in accepted answers.
- Every metric traceable to a YAML id and definition hash.

## Non-goals

Write access, joins to external data, memory beyond one clarification round, authentication, a live model on the hosted demo, a dashboard builder, exports beyond a CSV of the shown result, Postgres, a query history store, a public MCP endpoint.
