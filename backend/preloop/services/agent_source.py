"""The public source of this version, for the workspace of the Preloop agent.

The server image carries one archive, packed by ``scripts/pack_source.py`` when
the image is built. A workspace fetches it from the server that started it, so
the version always matches and no route to a code host is needed. A server
without the archive, such as one started from a checkout, offers no source.
"""

from pathlib import Path

#: Next to ``VERSION`` in the image. Nothing else is ever served from here.
ARCHIVE = Path(__file__).resolve().parents[3] / "preloop-source.tar.gz"


def available() -> bool:
    """Whether this server can give the agent the source it runs."""
    return ARCHIVE.is_file()
