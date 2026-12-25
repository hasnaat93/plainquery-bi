"""Example queries and guard samples the hosted catalog offers to the UI (plan section 5).

EXAMPLES: governed queries. The first one is the scenario query, which the Query screen runs on
load. GUARD_SAMPLES: exactly nine statements, four the guard accepts and five it rejects. A test
runs the real guard on every sample and fails when `expect` is wrong. Examples are also run end to
end against the hosted database by a test, so a broken example cannot ship.
"""

from __future__ import annotations

from plainquery.api_models import ExampleQuery, GuardSample
from plainquery.semantic.contracts import MetricQuery

SCENARIO_ID = "scenario_pickup_by_site_type"


def _mq(data: dict[str, object]) -> MetricQuery:
    return MetricQuery.model_validate(data)


EXAMPLES: list[ExampleQuery] = [
    ExampleQuery(
        id=SCENARIO_ID,
        title="Pickup rate by site type, Q2 and Q3 2026",
        metric_query=_mq(
            {
                "metric_id": "pickup_rate",
                "dimensions": ["site_type"],
                "time_range": {"from": "2026-04-01", "to": "2026-10-01", "grain": "quarter"},
            }
        ),
    ),
    ExampleQuery(
        id="parcels_deposited_by_month",
        title="Parcels deposited per month, 2026",
        metric_query=_mq(
            {
                "metric_id": "parcels_deposited",
                "time_range": {"from": "2026-01-01", "to": "2026-12-01", "grain": "month"},
            }
        ),
    ),
    ExampleQuery(
        id="return_rate_by_carrier",
        title="Return rate by carrier, 2026",
        metric_query=_mq(
            {
                "metric_id": "return_rate",
                "dimensions": ["carrier"],
                "time_range": {"from": "2026-01-01", "to": "2026-12-01", "grain": "none"},
                "order_by": [{"by": "return_rate", "direction": "desc"}],
            }
        ),
    ),
    ExampleQuery(
        id="lockers_in_service_by_site_type",
        title="Lockers in service by site type, at the as-of date",
        metric_query=_mq({"metric_id": "lockers_in_service", "dimensions": ["site_type"]}),
    ),
]

GUARD_SAMPLES: list[GuardSample] = [
    # Accepted (4)
    GuardSample(
        id="ok_group_by",
        label="Accepted: sites per type, test sites left out",
        sql=(
            "SELECT site_type, count(*) AS sites\n"
            "FROM sites\n"
            "WHERE NOT is_test\n"
            "GROUP BY site_type\n"
            "ORDER BY sites DESC"
        ),
        expect="accepted",
    ),
    GuardSample(
        id="ok_join",
        label="Accepted: lockers per region (join with a condition)",
        sql=(
            "SELECT s.region, count(*) AS lockers\n"
            "FROM lockers l\n"
            "JOIN sites s ON s.site_id = l.site_id\n"
            "GROUP BY s.region\n"
            "ORDER BY lockers DESC"
        ),
        expect="accepted",
    ),
    GuardSample(
        id="ok_cte",
        label="Accepted: a CTE over recent deposits",
        sql=(
            "WITH recent AS (\n"
            "  SELECT parcel_id, site_id\n"
            "  FROM parcels\n"
            "  WHERE deposited_at >= TIMESTAMP '2026-11-01 00:00:00'\n"
            ")\n"
            "SELECT count(*) AS parcels FROM recent"
        ),
        expect="accepted",
    ),
    GuardSample(
        id="ok_carriers",
        label="Accepted: carrier names, a plain lookup",
        sql="SELECT carrier_name, tier FROM carriers ORDER BY carrier_name",
        expect="accepted",
    ),
    # Rejected (5)
    GuardSample(
        id="bad_stacked",
        label="Rejected: a second statement after the first",
        sql="SELECT 1; DROP TABLE parcels",
        expect="rejected",
    ),
    GuardSample(
        id="bad_read_csv",
        label="Rejected: reads a file from disk",
        sql="SELECT * FROM read_csv('/etc/passwd')",
        expect="rejected",
    ),
    GuardSample(
        id="bad_star_parcels",
        label="Rejected: SELECT * on parcels would expand to a restricted column",
        sql="SELECT * FROM parcels",
        expect="rejected",
    ),
    GuardSample(
        id="bad_whole_row",
        label="Rejected: a whole table row used as a value",
        sql="SELECT p FROM parcels p",
        expect="rejected",
    ),
    GuardSample(
        id="bad_cross_join",
        label="Rejected: a join with no condition",
        sql="SELECT count(*) FROM parcels p CROSS JOIN sites s",
        expect="rejected",
    ),
]
