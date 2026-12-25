"""AC24: the numbers block in README.md is exactly what `plainquery readme-facts` prints.

The README holds the block between two HTML comment markers, optionally inside a code fence. A
number edited by hand, a result file that changed after the README was written, or a block that was
never added all fail here with a message that says what to run.
"""

from __future__ import annotations

import re

import pytest

from plainquery import cli, config

START = "<!-- readme-facts:start -->"
END = "<!-- readme-facts:end -->"
FIX = "Fix: run `plainquery readme-facts` and paste its output between the markers in README.md."


def readme_block() -> str:
    path = config.ROOT / "README.md"
    assert path.is_file(), f"README.md is missing. {FIX}"
    text = path.read_text(encoding="utf-8")
    assert text.count(START) == 1 and text.count(END) == 1, (
        f"README.md needs exactly one {START} and one {END} marker. {FIX}"
    )
    head, _, rest = text.partition(START)
    block, _, _ = rest.partition(END)
    assert START not in head
    lines = block.strip().splitlines()
    if lines and lines[0].startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    return "\n".join(lines).strip()


def test_ac24_readme_facts_block_equals_the_command_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    block = readme_block()
    assert cli.main(["readme-facts"]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed, "plainquery readme-facts printed nothing"
    assert block == printed, (
        "The README facts block differs from `plainquery readme-facts`. "
        f"{FIX}\n--- README ---\n{block}\n--- command ---\n{printed}"
    )


def test_ac24_every_line_of_the_block_is_a_label_and_a_value() -> None:
    line = re.compile(r"^- [a-z0-9_.-]+: .+$")
    bad = [row for row in readme_block().splitlines() if not line.match(row)]
    assert not bad, f"lines that are not `- label: value`: {bad[:5]}"
