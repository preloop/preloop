"""The public commit this server runs, whose source the Preloop agent may read.

The image records it when it is built and carries no source itself. The agent's
workspace downloads that commit from the public repository when it first looks.
A server that does not know its commit, such as one started from a checkout,
offers no source: the branch in development would describe what is not live.
"""

import json
import os
import re
from pathlib import Path

#: Recorded by the ``Dockerfile``. Set but empty, it turns the source off.
VARIABLE = "PRELOOP_SOURCE_COMMIT"
#: An edition image ships its release manifest here. ``oss_sha`` in it is the
#: public commit that image was built from.
MANIFEST = Path(__file__).resolve().parents[3] / "EE-RELEASE.json"


def load_commit(manifest: Path = MANIFEST) -> str:
    """Return the full public commit this server was built from.

    Args:
        manifest: The release manifest of an edition image.

    Returns:
        The commit, or an empty string when it is not known for certain.
    """
    value = os.environ.get(VARIABLE)
    if value is None:
        try:
            value = json.loads(manifest.read_text(encoding="utf-8"))["oss_sha"]
        except (OSError, ValueError, KeyError, TypeError):
            return ""
    known = isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value)
    return value if known else ""


COMMIT = load_commit()


def available() -> bool:
    """Whether this server can tell a workspace which source to read."""
    return bool(COMMIT)
