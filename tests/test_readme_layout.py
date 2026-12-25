"""The README leads with the problem, the build status and the results, not with a block of numbers."""

from __future__ import annotations

from plainquery import config

START = "<!-- readme-facts:start -->"


def _readme() -> str:
    return (config.ROOT / "README.md").read_text(encoding="utf-8")


def test_the_numbers_block_comes_after_results_and_the_skills_table() -> None:
    text = _readme()
    block_at = text.index(START)
    assert text.index("\n## Results") < block_at
    assert text.index("\n## What this shows") < block_at


def test_the_numbers_block_is_collapsed() -> None:
    text = _readme()
    section = text[text.index("## Reproducible numbers") :]
    assert section.index("<details>") < section.index(START) < section.index("</details>")


def test_the_single_path_claim_names_the_trusted_exceptions() -> None:
    text = _readme()
    assert "case_scoring.py" in text
    assert "A test fails if another module hands text" not in text


def test_the_rate_limit_rule_is_not_stated_as_in_place() -> None:
    for name in ("README.md", "docs/design.md"):
        text = (config.ROOT / name).read_text(encoding="utf-8")
        assert "rate-limit rule added by hand after deploy" not in text
        assert "none is verified" in text.lower()
