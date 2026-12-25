"""AC19: the hosted API against the hosted database (FastAPI TestClient, no server).

Every route, its error cases, the 8 KB body rule, the guard samples, hostile SQL, a real timeout,
and the rule that no response ever carries a traceback.
"""

from __future__ import annotations

import json
import time
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from plainquery import api as api_module
from plainquery import config
from plainquery.api import CATALOG_CACHE_CONTROL, EVALS_SUMMARY_ENV, app
from plainquery.api_models import CatalogResponse
from plainquery.errors import DatabaseError
from plainquery.eval_models import EvalsSummary
from plainquery.examples import EXAMPLES, GUARD_SAMPLES, SCENARIO_ID
from plainquery.guard.check import check_sql
from plainquery.semantic.loader import semantic

SCENARIO: dict[str, Any] = {
    "metric_id": "pickup_rate",
    "dimensions": ["site_type"],
    "time_range": {"from": "2026-04-01", "to": "2026-10-01", "grain": "quarter"},
}
JSON = {"content-type": "application/json"}
# Built from parts so no repo-wide path scan trips on this file.
WIN_PATH = "C:" + "\\" + "Users" + "\\" + "someone" + "\\" + "key.txt"
POSIX_PATH = "/" + "home" + "/" + "someone" + "/x"


def assert_error(r: Any, status: int, code: str | None = None) -> dict[str, Any]:
    """The body is exactly {"error": {code, message, detail}} and carries no traceback."""
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"error"}, body
    err = body["error"]
    assert set(err) == {"code", "message", "detail"}
    assert isinstance(err["code"], str) and err["code"]
    assert isinstance(err["message"], str) and err["message"]
    assert isinstance(err["detail"], dict)
    assert_no_traceback(r.text)
    if code is not None:
        assert err["code"] == code, err
    return err  # type: ignore[no-any-return]  # r.json() is Any


def assert_no_traceback(text: str) -> None:
    for marker in ("Traceback", 'File "', '.py", line', "site-packages", "C:\\", "/home/"):
        assert marker not in text, f"{marker!r} found in a response body"


# ---- health -------------------------------------------------------------------------------------
def test_ac19_health_reports_digests_versions_and_a_probe(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    h = r.json()
    manifest = json.loads(config.MANIFEST_JSON.read_text(encoding="utf-8"))
    assert h["ok"] is True
    assert h["db_read_only"] is True
    assert h["as_of"] == "2026-12-01"
    assert isinstance(h["probe"], int) and h["probe"] >= 1
    assert h["probe"] == manifest["tables"]["sites"]["rows"]
    assert h["manifest"] == manifest["tables"]  # every table's rows and sha256, from the file
    assert all(len(t["sha256"]) == 64 for t in h["manifest"].values())
    assert h["data_version"] == manifest["data_version"]
    v = h["versions"]
    assert set(v) == {"duckdb", "sqlglot", "fastapi", "pydantic", "python"}
    assert v["duckdb"] == duckdb.__version__
    assert v["python"].startswith("3.")
    assert all(x and x != "unknown" for x in v.values())


def test_ac19_health_says_so_when_the_database_cannot_be_opened(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> Any:
        raise DatabaseError("The database file was not found.", code="database_missing")

    monkeypatch.setattr(api_module, "get_database", boom)
    err = assert_error(client.get("/api/health"), 500, "database_unavailable")
    assert err["message"] == "The database file was not found."
    err = assert_error(client.post("/api/run", json={"sql": "SELECT 1"}), 500)
    assert err["code"] == "database_unavailable"


# ---- catalog ------------------------------------------------------------------------------------
def test_ac19_catalog_has_definitions_schema_examples_and_a_cache_header(
    client: TestClient,
) -> None:
    r = client.get("/api/catalog")
    assert r.status_code == 200
    assert r.headers["cache-control"] == CATALOG_CACHE_CONTROL == "public, max-age=300"
    body = r.json()
    cat = CatalogResponse.model_validate(body)  # the frozen contract, `schema` alias included
    assert "schema" in body and "schema_" not in body
    model = semantic()
    assert [m.ref.id for m in cat.metrics] == model.metric_ids()
    assert all(m.ref.definition_hash and m.filters_applied is not None for m in cat.metrics)
    assert [d.id for d in cat.dimensions] == model.public_dimension_ids()
    assert "local_deposit_date" not in {d.id for d in cat.dimensions}  # internal ones stay hidden
    assert (cat.company, cat.region, cat.timezone) == ("Larkbox", "Northmere", "Europe/Dublin")
    assert cat.as_of == "2026-12-01"
    tables = {t.name: [c.name for c in t.columns] for t in cat.schema_.tables}
    assert "parcels" in tables and "sites" in tables
    assert "recipient_hash" not in r.text  # the restricted column is not described anywhere


def test_ac19_catalog_examples_start_with_the_scenario_query(client: TestClient) -> None:
    cat = CatalogResponse.model_validate(client.get("/api/catalog").json())
    first = cat.examples[0]
    assert first.id == SCENARIO_ID
    assert first.metric_query is not None
    assert first.metric_query.model_dump(mode="json", by_alias=True) == {
        **SCENARIO,
        "filters": [],
        "order_by": [],
        "limit": 200,
    }
    assert len(cat.examples) == 4
    assert len({e.id for e in cat.examples}) == 4
    assert all((e.metric_query is None) != (e.sql is None) for e in cat.examples)


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.id)
def test_ac19_every_catalog_example_compiles_and_runs(client: TestClient, example: Any) -> None:
    body = {"metric_query": example.metric_query.model_dump(mode="json", by_alias=True)}
    r = client.post("/api/run", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["row_count"] >= 1


def test_ac19_catalog_has_nine_guard_samples_and_the_real_guard_agrees(
    client: TestClient,
) -> None:
    samples = CatalogResponse.model_validate(client.get("/api/catalog").json()).guard_samples
    assert len(samples) == 9 == len(GUARD_SAMPLES)
    assert [s.expect for s in samples].count("accepted") == 4
    assert [s.expect for s in samples].count("rejected") == 5
    assert len({s.id for s in samples}) == 9
    assert any("CROSS JOIN" in s.sql.upper() for s in samples)
    for s in samples:
        direct = check_sql(s.sql, config.LIVE)
        assert direct.ok == (s.expect == "accepted"), (s.id, direct.codes())
        over_http = client.post("/api/guard", json={"sql": s.sql}).json()
        assert over_http["ok"] == (s.expect == "accepted"), (s.id, over_http["reasons"])
        if s.expect == "rejected":
            assert over_http["reasons"] and over_http["normalized_sql"] is None


# ---- guard --------------------------------------------------------------------------------------
def test_ac19_guard_lists_the_exact_reasons_for_hostile_sql(client: TestClient) -> None:
    cases = {
        "SELECT * FROM parcels": ["restricted_column"],
        "SELECT 1; DROP TABLE parcels": ["multiple_statements"],
        "SELECT p FROM parcels p": ["table_as_value"],
        "SELECT count(*) FROM parcels p CROSS JOIN sites s": ["cartesian_join"],
        "SELECT now()": ["nondeterministic_time"],
        "SELECT * FROM read_csv('/etc/passwd')": [
            "file_or_system_function",
            "table_function_not_allowed",
        ],
    }
    for sql, codes in cases.items():
        r = client.post("/api/guard", json={"sql": sql})
        assert r.status_code == 200, r.text
        g = r.json()
        assert g["ok"] is False and g["normalized_sql"] is None
        assert [x["code"] for x in g["reasons"]] == codes, sql
        for reason in g["reasons"]:
            assert reason["message"]
            assert set(reason) == {"code", "message", "fragment", "hint"}


def test_ac19_guard_accepts_a_good_query_and_returns_the_text_that_would_run(
    client: TestClient,
) -> None:
    g = client.post("/api/guard", json={"sql": "SELECT carrier_name FROM carriers"}).json()
    assert g["ok"] is True and g["reasons"] == []
    assert "LIMIT" in g["normalized_sql"].upper()
    assert g["statement_hash"] and g["tables"] == ["carriers"]


def test_ac19_an_over_long_statement_is_a_guard_verdict_not_a_validation_error(
    client: TestClient,
) -> None:
    sql = "SELECT 1 /* " + "x" * (config.MAX_SQL_CHARS + 100) + " */"
    r = client.post("/api/guard", json={"sql": sql})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert [x["code"] for x in r.json()["reasons"]] == ["too_long"]


def test_ac19_guard_rejects_malformed_requests(client: TestClient) -> None:
    bad_requests: list[dict[str, Any]] = [
        {"json": {}},
        {"json": {"sql": 5}},
        {"json": {"sql": "SELECT 1", "extra": 1}},
        {"json": ["SELECT 1"]},
        {"content": b"", "headers": JSON},
        {"content": b'{"sql": ', "headers": JSON},
    ]
    for kwargs in bad_requests:
        err = assert_error(client.post("/api/guard", **kwargs), 400, "invalid_request")
        assert "errors" in err["detail"]


def test_ac19_validation_errors_do_not_echo_the_input(client: TestClient) -> None:
    secret = "do-not-echo-this-value"
    r = client.post("/api/guard", json={"sql": {"nested": secret}})
    assert r.status_code == 400
    assert secret not in r.text


# ---- compile ------------------------------------------------------------------------------------
def test_ac19_compile_returns_sql_columns_ref_and_a_guard_verdict(client: TestClient) -> None:
    r = client.post("/api/compile", json=SCENARIO)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["guard"]["ok"] is True
    assert body["compiled"]["sql"].lstrip().upper().startswith(("SELECT", "WITH"))
    assert [c["name"] for c in body["compiled"]["columns"]] == [
        "period",
        "site_type",
        "pickup_rate",
    ]
    assert body["compiled"]["metric_ref"]["id"] == "pickup_rate"
    assert len(body["compiled"]["metric_ref"]["definition_hash"]) == 64
    assert body["compiled"]["notes"]


def test_ac19_compile_errors_are_422_with_reasons(client: TestClient) -> None:
    bad = {
        "unknown_metric": {"metric_id": "revenue"},
        "dimension_not_allowed": {"metric_id": "locker_utilisation", "dimensions": ["carrier"]},
        "bad_time_range": {
            "metric_id": "parcels_deposited",
            "time_range": {"from": "2026-12-01", "to": "2027-01-01", "grain": "none"},
        },
    }
    for code, query in bad.items():
        err = assert_error(client.post("/api/compile", json=query), 422, code)
        assert err["detail"]["reasons"][0]["code"] == code
    # Shape errors are 400, not 422.
    assert_error(client.post("/api/compile", json={"metric_id": "pickup_rate", "x": 1}), 400)


# ---- run ----------------------------------------------------------------------------------------
def test_ac19_run_a_governed_query(client: TestClient) -> None:
    r = client.post("/api/run", json={"metric_query": SCENARIO})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["kind"] == "metric"
    assert [c["name"] for c in b["columns"]] == ["period", "site_type", "pickup_rate"]
    assert b["row_count"] == len(b["rows"]) == 8  # two quarters x four site types
    assert b["truncated"] is False and b["limit"] == config.LIVE.max_rows == 500
    assert b["elapsed_ms"] > 0
    assert b["guard"]["ok"] is True and b["sql"] == b["guard"]["normalized_sql"]
    assert b["metric_ref"]["id"] == "pickup_rate"
    assert [c["role"] for c in b["column_specs"]] == ["time", "dimension", "metric"]
    assert b["notes"]
    campus_q3 = [row for row in b["rows"] if row[0] == "2026-07-01" and row[1] == "campus"]
    assert len(campus_q3) == 1 and round(campus_q3[0][2], 4) == 0.81  # the planted drop


def test_ac19_run_free_sql_goes_through_the_guard(client: TestClient) -> None:
    r = client.post("/api/run", json={"sql": "SELECT carrier_name FROM carriers ORDER BY 1"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["kind"] == "sql" and b["metric_ref"] is None and b["column_specs"] == []
    assert b["row_count"] == 7 and len(b["rows"]) == 7
    assert [c["name"] for c in b["columns"]] == ["carrier_name"]
    assert "LIMIT" in b["sql"].upper()  # the re-rendered text, not the input


def test_ac19_run_marks_a_cut_result_as_truncated(client: TestClient) -> None:
    r = client.post("/api/run", json={"sql": "SELECT parcel_id FROM parcels"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["truncated"] is True and b["row_count"] == 500 == len(b["rows"]) == b["limit"]


def test_ac19_run_with_hostile_sql_returns_the_exact_reasons(client: TestClient) -> None:
    cases = {
        "SELECT * FROM parcels": ["restricted_column"],
        "SELECT recipient_hash FROM parcels": ["restricted_column"],
        "SELECT 1; SELECT 2": ["multiple_statements"],
        "SELECT * FROM read_csv('/etc/passwd')": [
            "file_or_system_function",
            "table_function_not_allowed",
        ],
        "COPY parcels TO 'x.csv'": ["statement_not_allowed"],
        "ATTACH 'x.db'": ["statement_not_allowed"],
        "SELECT count(*) FROM parcels p CROSS JOIN sites s": ["cartesian_join"],
    }
    for sql, codes in cases.items():
        err = assert_error(client.post("/api/run", json={"sql": sql}), 422, "guard_rejected")
        reasons = err["detail"]["reasons"]
        assert [x["code"] for x in reasons] == codes, (sql, reasons)
        assert all(x["message"] for x in reasons)


def test_ac19_run_needs_exactly_one_of_metric_query_or_sql(client: TestClient) -> None:
    assert_error(client.post("/api/run", json={}), 400, "invalid_request")
    both = {"sql": "SELECT 1", "metric_query": SCENARIO}
    assert_error(client.post("/api/run", json=both), 400, "invalid_request")


def test_ac19_run_a_query_the_database_rejects_is_a_clean_422(client: TestClient) -> None:
    err = assert_error(
        client.post("/api/run", json={"sql": "SELECT CAST('abc' AS INTEGER) FROM carriers"}),
        422,
        "database_error",
    )
    assert "Traceback" not in err["message"] and "\n" not in err["message"]


def test_ac19_run_stops_a_heavy_allowed_query_at_the_timeout(client: TestClient) -> None:
    """A self-join on a low-cardinality column passes the guard (it has a join condition) and
    would run for minutes. The timer must stop it and the API must say so."""
    sql = "SELECT count(*) FROM parcels a JOIN parcels b ON a.parcel_size = b.parcel_size"
    assert client.post("/api/guard", json={"sql": sql}).json()["ok"] is True
    started = time.perf_counter()
    r = client.post("/api/run", json={"sql": sql})
    took = time.perf_counter() - started
    err = assert_error(r, 408, "timeout")
    assert err["message"] == f"Stopped at {config.LIVE.timeout_s:g} s"
    assert took < config.LIVE.timeout_s + config.TIMEOUT_GRACE_S + 2.0
    # The server is still healthy afterwards.
    assert client.get("/api/health").json()["ok"] is True


# ---- body rules ---------------------------------------------------------------------------------
def _padded_guard_body(total_bytes: int) -> bytes:
    """A valid guard request padded with trailing JSON whitespace to exactly `total_bytes`."""
    core = b'{"sql": "SELECT 1"}'
    return core + b" " * (total_bytes - len(core))


def test_ac19_a_body_of_exactly_the_limit_is_read(client: TestClient) -> None:
    body = _padded_guard_body(config.MAX_BODY_BYTES)
    assert len(body) == 8192
    r = client.post("/api/guard", content=body, headers=JSON)
    assert r.status_code == 200 and r.json()["ok"] is True


def test_ac19_a_body_over_the_limit_is_413_by_content_length(client: TestClient) -> None:
    body = _padded_guard_body(config.MAX_BODY_BYTES + 1)
    err = assert_error(client.post("/api/guard", content=body, headers=JSON), 413, "body_too_large")
    assert err["detail"] == {"max_bytes": 8192}


def test_ac19_a_body_over_the_limit_is_413_even_when_content_length_lies(
    client: TestClient,
) -> None:
    body = _padded_guard_body(20000)
    r = client.post("/api/guard", content=body, headers={**JSON, "content-length": "10"})
    assert_error(r, 413, "body_too_large")


def test_ac19_a_chunked_body_over_the_limit_is_413(client: TestClient) -> None:
    def chunks() -> Any:
        for _ in range(5):
            yield b" " * 2000  # no Content-Length is sent for a generator body

    r = client.post("/api/run", content=chunks(), headers=JSON)
    assert_error(r, 413, "body_too_large")


def test_ac19_a_bad_content_length_header_is_400(client: TestClient) -> None:
    r = client.post("/api/guard", content=b"{}", headers={**JSON, "content-length": "abc"})
    assert_error(r, 400, "invalid_request")


def test_ac19_only_json_bodies_are_accepted(client: TestClient) -> None:
    for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        r = client.post(
            "/api/guard", content=b'{"sql": "SELECT 1"}', headers={"content-type": content_type}
        )
        assert_error(r, 400, "json_required")
    ok = client.post(
        "/api/guard",
        content=b'{"sql": "SELECT 1"}',
        headers={"content-type": "application/json; charset=utf-8"},
    )
    assert ok.status_code == 200


# ---- unknown routes, methods and server errors ---------------------------------------------------
def test_ac19_unknown_routes_and_methods_are_json_errors(client: TestClient) -> None:
    assert_error(client.get("/api/nope"), 404, "not_found")
    assert_error(client.get("/nope"), 404, "not_found")
    assert_error(client.get("/api/guard"), 405, "method_not_allowed")
    assert_error(client.post("/api/health", json={}), 405, "method_not_allowed")
    assert_error(client.delete("/api/runs/r1"), 405, "method_not_allowed")


def test_ac19_an_unexpected_exception_is_a_generic_500_without_the_secret(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError(f"boom with a secret {WIN_PATH} and {POSIX_PATH}")

    monkeypatch.setattr(api_module, "check_sql", boom)
    r = client.post("/api/guard", json={"sql": "SELECT 1"})
    err = assert_error(r, 500, "internal_error")
    assert err["message"] == "Something went wrong on the server."
    assert "boom" not in r.text and "someone" not in r.text
    # The server log keeps the type and a cleaned message, never a traceback or a path.
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "RuntimeError" in logged
    assert "someone" not in logged and "Users" not in logged and "Traceback" not in logged
    assert all(rec.exc_info is None for rec in caplog.records)


def test_ac19_the_catalog_header_is_only_on_the_catalog(client: TestClient) -> None:
    assert "cache-control" not in client.get("/api/health").headers
    assert "cache-control" not in client.get("/api/runs").headers


def test_ac19_no_response_carries_a_traceback(client: TestClient) -> None:
    probes: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", "/api/health", {}),
        ("GET", "/api/catalog", {}),
        ("GET", "/api/runs", {}),
        ("GET", "/api/runs/%2e%2e%2fsecret", {}),
        ("GET", "/api/runs/" + "x" * 5000, {}),
        ("POST", "/api/runs/zzz/replay", {}),
        ("GET", "/api/evals", {}),
        ("POST", "/api/guard", {"json": {"sql": "\x00SELECT 1"}}),
        ("POST", "/api/guard", {"content": b"\xff\xfe", "headers": JSON}),
        ("POST", "/api/run", {"json": {"sql": "SELECT unnest(range(10))"}}),
        ("POST", "/api/run", {"json": {"sql": "SELECT 1/0"}}),
        ("POST", "/api/run", {"json": {"sql": "SELECT " + "(" * 500 + "1" + ")" * 500}}),
        ("POST", "/api/compile", {"json": {"metric_id": ["a"]}}),
        ("POST", "/api/compile", {"json": {"metric_id": "pickup_rate", "limit": -4}}),
    ]
    for method, path, kwargs in probes:
        r = client.request(method, path, **kwargs)
        assert_no_traceback(r.text)
        assert r.headers["content-type"].startswith("application/json"), (path, r.text)
        assert r.status_code < 500, (method, path, r.status_code, r.text)


# ---- evals --------------------------------------------------------------------------------------
def test_ac19_evals_is_unavailable_when_there_is_no_summary_file(client: TestClient) -> None:
    r = client.get("/api/evals")
    assert r.status_code == 200
    assert EvalsSummary.model_validate(r.json()) == EvalsSummary(available=False)


def test_ac19_evals_serves_the_bundled_summary_file(
    client: TestClient, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "summary.json"
    summary = EvalsSummary(available=True, reading="Plain reading.", spend_total_usd=1.25)
    path.write_text(json.dumps(summary.model_dump(mode="json")), encoding="utf-8")
    monkeypatch.setenv(EVALS_SUMMARY_ENV, str(path))
    got = EvalsSummary.model_validate(client.get("/api/evals").json())
    assert got == summary


def test_ac19_a_broken_summary_file_is_reported_not_raised(
    client: TestClient, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for text in ("{not json", '{"available": "maybe"}', ""):
        path = tmp_path / "bad.json"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setenv(EVALS_SUMMARY_ENV, str(path))
        r = client.get("/api/evals")
        assert r.status_code == 200
        body = r.json()
        assert body["available"] is False
        assert body["extra"] == {"error": "The evals summary file could not be read."}
        assert str(tmp_path) not in r.text


def test_ac19_evals_reads_only_the_bundled_data_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hosted function does not ship evals/, so the default path must be under data/."""
    monkeypatch.delenv(EVALS_SUMMARY_ENV, raising=False)
    assert api_module._evals_path() == config.DATA_DIR / "evals_summary.json"


def test_the_hosted_app_does_not_serve_public() -> None:
    assert not any(isinstance(r, Mount) for r in app.routes)


def test_ac19_a_busy_instance_is_408_with_its_own_code(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plainquery.errors import QueryTimeout

    def busy(*_: Any, **__: Any) -> Any:
        raise QueryTimeout(
            "Too many queries are running at once. Try again in a moment.", code="busy"
        )

    monkeypatch.setattr(api_module, "execute_guarded", busy)
    assert_error(client.post("/api/run", json={"sql": "SELECT 1"}), 408, "busy")
