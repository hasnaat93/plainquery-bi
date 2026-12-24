"""The generator must not depend on hash randomisation, dict or set order (AC1, risk 6)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from plainquery import config
from plainquery.data.digest import load_manifest

pytestmark = pytest.mark.heavy

_CODE = (
    "import json;"
    "from plainquery.data.generate import generate_tables;"
    "from plainquery.data.digest import manifest_from_rows;"
    "from plainquery import config;"
    "m = manifest_from_rows(generate_tables(full=False), seed=config.SEED);"
    "print(json.dumps({t: d.sha256 for t, d in m.tables.items()}))"
)


def _digests(hash_seed: str) -> dict[str, str]:
    env = {**os.environ, "PYTHONHASHSEED": hash_seed}
    done = subprocess.run(
        [sys.executable, "-c", _CODE],
        cwd=config.ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    result: dict[str, str] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


def test_ac01_digests_do_not_depend_on_pythonhashseed() -> None:
    first = _digests("1")
    second = _digests("987654321")
    assert first == second
    assert first == {t: d.sha256 for t, d in load_manifest().tables.items()}
