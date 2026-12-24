"""Plan 3.1: there is exactly one path to the database. Only engine.py and data/ may touch DuckDB.

The DuckDB version string is covered too: outside those two places `duckdb.__version__` and any
`import duckdb` are forbidden, so versions have to come from importlib.metadata.
"""

from __future__ import annotations

import re
from pathlib import Path

from plainquery import config

PACKAGE = config.ROOT / "plainquery"
ALLOWED = (PACKAGE / "engine.py", PACKAGE / "data")

FORBIDDEN: dict[str, re.Pattern[str]] = {
    "execute": re.compile(r"\.execute\("),
    "executemany": re.compile(r"\.executemany\("),
    # duckdb.sql(...) or .sql("...") with a string literal; sqlglot's tree.sql(dialect=...) is fine.
    "sql": re.compile(r"\bduckdb\.sql\(|\.sql\(\s*[rRfF]?['\"]"),
    "cursor": re.compile(r"\.cursor\("),
    "base_connection": re.compile(r"\._base\b"),
    "connect": re.compile(r"duckdb\s*\.\s*connect"),
    "import": re.compile(r"^\s*(?:import\s+duckdb|from\s+duckdb\b)", re.MULTILINE),
    "duckdb_version": re.compile(r"duckdb\s*\.\s*__version__"),
    "dunder_import": re.compile(r"__import__\(\s*['\"]duckdb"),
    "importlib_duckdb": re.compile(r"import_module\(\s*['\"]duckdb"),
}


def _is_allowed(path: Path) -> bool:
    return any(path == a or a in path.parents for a in ALLOWED)


def _package_files() -> list[Path]:
    return sorted(p for p in PACKAGE.rglob("*.py") if not _is_allowed(p))


def _strip_comment_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_only_the_engine_and_data_builders_touch_duckdb() -> None:
    files = _package_files()
    assert files, "the scan found no package files; the path is wrong"
    hits: list[str] = []
    for path in files:
        text = _strip_comment_lines(path.read_text(encoding="utf-8"))
        for name, pattern in FORBIDDEN.items():
            if pattern.search(text):
                hits.append(f"{path.relative_to(config.ROOT).as_posix()}: {name}")
    assert hits == []


def test_the_scan_sees_the_files_it_should_exclude() -> None:
    assert (PACKAGE / "engine.py").is_file()
    assert (PACKAGE / "data").is_dir()
    engine_text = (PACKAGE / "engine.py").read_text(encoding="utf-8")
    assert FORBIDDEN["execute"].search(engine_text)
    assert FORBIDDEN["import"].search(engine_text)
    assert PACKAGE / "engine.py" not in _package_files()
    assert not any(p.is_relative_to(PACKAGE / "data") for p in _package_files())


def test_the_patterns_catch_what_they_are_for() -> None:
    samples = {
        "execute": "con.execute('select 1')",
        "executemany": "cur.executemany(q, rows)",
        "sql": "duckdb.sql('select 1')",
        "sql_literal": 'con.sql("select 1")',
        "cursor": "cur = db.cursor()",
        "base_connection": "db._base.execute",
        "connect": "c = duckdb.connect(':memory:')",
        "import": "import duckdb\n",
        "duckdb_version": "v = duckdb.__version__",
    }
    for name, text in samples.items():
        assert FORBIDDEN[name.split("_literal")[0]].search(text), name
    assert FORBIDDEN["import"].search("x = 1\nfrom duckdb import connect")
    assert not FORBIDDEN["import"].search("# import duckdb is only in engine.py")
    assert not FORBIDDEN["import"].search("x = 'duckdb docs'")
    # What the guard and the compiler legitimately do: render a sqlglot tree to text.
    for fine in (
        'sql = tree.sql(dialect="duckdb")',
        "text = expr.sql(dialect=dialect)",
        "tree.sql()",
    ):
        assert not FORBIDDEN["sql"].search(fine), fine
