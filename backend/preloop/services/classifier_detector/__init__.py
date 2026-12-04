"""Classifier detector: ask a local model whether text is sensitive (#2760).

* :mod:`.template` builds the fixed, injection-hardened prompt; its system
  message is a stable prefix across calls.
* :mod:`.parsing` validates the reply strictly against the verdict schema.
* :mod:`.client` runs calls on a dedicated bounded pool with a deadline
  that includes queue time, and retries an invalid reply once.
* :mod:`.transport` sends one call to a local model through the existing
  provider path (runner tunnel or the auxiliary client), never through the
  gateway endpoint, so the call is not evaluated against model I/O rules
  and is never captured.
* :mod:`.locality` resolves a gateway alias and answers "is it local".
* :mod:`.validation` is the account-aware policy check shared by
  ``/policies/validate``, ``/policies/upload`` and ``PolicyApplier``.
* :mod:`.chunking` splits long text on paragraph boundaries.
* :mod:`.segments` splits a request into segments and keys them (Phase B).
* :mod:`.cache` is the verdict cache, in-flight dedupe and segment scan.
* :mod:`.runtime` enforces verdicts on ``model.request``: bindings, per
  segment approvals, first-hit marks and tool-result pre-classification.

Tool targets (Phase C) are not enforced yet: a classifier rule on
``tool.args`` or ``tool.result`` is "classifier unavailable" and follows its
``on_detector_timeout`` fail mode, so it never reads as clean.
"""

from __future__ import annotations

import os

#: Environment flag that enables classifier calls (``true``/``1``/``yes``).
#: Off by default until the shipping gates in #2760 are set.
CLASSIFIER_FLAG_ENV = "PRELOOP_CLASSIFIER_DETECTOR"

#: ``purpose`` stamped on every classifier call's metadata.
CLASSIFIER_PURPOSE = "policy_classifier"


def classifier_detector_enabled() -> bool:
    """True when ``PRELOOP_CLASSIFIER_DETECTOR`` is set to a true value.

    Returns:
        Whether classifier calls may be made in this process.
    """
    raw = os.environ.get(CLASSIFIER_FLAG_ENV, "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}
