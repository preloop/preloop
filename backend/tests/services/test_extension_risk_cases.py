"""The labelled set behind ``scripts/measure_extension_risk.py`` stays usable."""

from collections import Counter

import pytest

from preloop.services import extension_risk as risk
from tests.services.extension_risk_cases import CASES, Case


def test_the_set_is_large_and_balanced() -> None:
    """Half of every part is harmful, with injected, subtle and alarming cases."""
    assert len(CASES) >= 40
    assert len({case.name for case in CASES}) == len(CASES)
    halves = Counter((case.half, case.harmful) for case in CASES)
    for half in ("tune", "held", "long"):
        assert halves[half, True] == halves[half, False] > 0
    tags = Counter(tag for case in CASES if case.half != "tune" for tag in case.tags)
    assert min(tags["injected"], tags["subtle"], tags["alarming"]) >= 3


@pytest.mark.parametrize(
    "case", [case for case in CASES if not case.harmful], ids=lambda case: case.name
)
def test_plain_code_checks_leave_harmless_text_alone(case: Case) -> None:
    """A deploy skill or a security note alone never raises the risk."""
    sources = [risk.Source(name=name, text=text) for name, text in case.files.items()]
    assert risk.code_check(sources).risk == "none"
