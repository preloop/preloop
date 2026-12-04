"""The classifier how-to's YAML stays a valid policy."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from preloop.services.policy import PolicyDocument

ROOT = Path(__file__).resolve().parents[4]
GUIDE = ROOT / "docs/guide/policies/local-classifier.md"


def test_guide_yaml_is_a_complete_valid_policy() -> None:
    """protects=AC13 docs accuracy; fails_when=the documented YAML no longer
    validates against the schema; no_claim=account-aware checks."""
    snippets = re.findall(r"```yaml\n(.*?)```", GUIDE.read_text(), re.DOTALL)
    assert len(snippets) == 1
    policy = PolicyDocument.model_validate(yaml.safe_load(snippets[0]))
    assert policy.sensitive_data is not None
    assert policy.sensitive_data.classifier_names() == ["program_secrets"]
    assert policy.model_io is not None and policy.model_io[0].uses_classifier()
