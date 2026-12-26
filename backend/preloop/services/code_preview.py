"""Transient, redaction-aware evidence for a single upstream policy preview."""

from dataclasses import dataclass, field
from typing import Any

from preloop.services.code_call_inspection import Profile
from preloop.services.code_call_profiles import (
    InspectionProfile,
    JSProfileName,
    js_profile_name,
    visible_inspection,
)
from preloop.services.policy.schema import SensitiveDataConfig
from preloop.services.sensitive_data.redact import redact_structure
from preloop.services.sensitive_data.reference import reference_rule_for
from preloop.services.sensitive_data.storage import (
    StorageScope,
    detector_config_for,
    redact_rules_for,
)
from preloop.utils.secret_scrubbing import scrub_secrets


@dataclass
class CodePreview:
    """Collect the evaluator's reading without re-parsing or exposing inputs."""

    profile: JSProfileName = "unsupported"
    complete: bool = False
    requests: list[dict[str, Any]] = field(default_factory=list)
    reason: str = "No request inspection was applied to this call."
    redacted: bool = False

    def capture(
        self,
        profile: InspectionProfile | None,
        binding: dict[str, Any] | None,
        *,
        arguments: dict[str, Any],
        scope: StorageScope,
        config: SensitiveDataConfig,
        sensitive: bool,
    ) -> None:
        """Only show a reading if both source and derived evidence are visible."""
        if not isinstance(profile, Profile):
            return
        self.profile = js_profile_name(profile)
        if not binding:
            self.reason = "Request inspection was unavailable."
            return
        self.redacted = True
        self.reason = "Request details are hidden by the data policy."
        if sensitive or reference_rule_for(
            config,
            tool_name=scope.tool_name,
            server_name=scope.server_name,
            managed_agent_id=scope.managed_agent_id,
        ):
            return
        source = arguments.get(profile.argument)
        if not isinstance(source, str) or scrub_secrets(source) != source:
            return
        summary = visible_inspection(binding, arguments, arguments, profile)
        if not summary or summary["requests"] != binding["requests"]:
            return
        for row in summary["requests"]:
            if scrub_secrets(row["path"]) != row["path"]:
                return
        # A path assembled from constants can contain a sensitive value even
        # if none of its literals did. Avoid storage helpers that may create
        # reference records or return unredacted input on a detector failure.
        rules = redact_rules_for(config, scope)
        if rules:
            detectors = detector_config_for(config, rules)
            for value in (arguments, summary):
                if redact_structure(value, detectors)[0] != value:
                    return
        self.complete = binding["complete"]
        self.reason = binding["reason"]
        self.requests = summary["requests"]
        self.redacted = False
