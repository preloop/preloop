"""Classifier detector: ask a local model whether text is sensitive (#2760).

Phase A ships the pieces that do not touch the request path:

* :mod:`.template` builds the fixed, injection-hardened prompt.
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

Enforcement on ``model.request`` and tool targets (Phase B and C) is not
wired yet: a rule that uses a classifier is treated as "classifier
unavailable" and follows its ``on_detector_timeout`` fail mode, so it never
reads as clean.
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
