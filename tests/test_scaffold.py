"""The scaffold's own invariants. Generator and runner tests join this directory."""

from pathlib import Path

import gtm

ROOT = Path(__file__).resolve().parents[1]


def test_package_imports():
    assert gtm.__version__


def test_the_staging_compose_project_has_its_own_name():
    # `twenty` and `deploy` are production's compose project names on the VPS.
    compose = (ROOT / "staging" / "compose.yaml").read_text(encoding="utf-8")
    assert "\nname: gtm-staging\n" in "\n" + compose
