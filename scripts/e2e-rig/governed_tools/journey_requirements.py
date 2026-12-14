"""Determine the outcome for a feature absent from the target build."""

import os
from typing import NoReturn

import pytest


def missing_feature(reason: str) -> NoReturn:
    """Fail acceptance runs that explicitly expect all selected features."""
    if os.getenv("JOURNEY_STRICT") == "1":
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason)
