"""Fixtures for classifier detector tests."""

from __future__ import annotations

import pytest

from preloop.services.classifier_detector.client import ClassifierPool


@pytest.fixture
def pool() -> ClassifierPool:
    """A private pool per test so caps never leak between tests."""
    return ClassifierPool(max_workers=8)
