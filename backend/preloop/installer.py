"""Render release and instance installers with the same version default."""

import re


RELEASE_VERSION = re.compile(
    r"[0-9]++\.[0-9]++\.[0-9]++(?:-[0-9A-Za-z.-]++)?(?:\+[0-9A-Za-z.-]++)?"
)


def render_installer(name: str, content: str, version: str) -> str:
    """Pin the script default while preserving an explicit PRELOOP_VERSION."""
    # Development package versions can use PEP 440 spellings without a tag.
    # Embed only literal-safe characters in either shell.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", version):
        raise ValueError("Invalid installer version")

    if name.endswith(".sh"):
        marker = 'PRELOOP_DEFAULT_VERSION="${PRELOOP_DEFAULT_VERSION:-}"'
        replacement = (
            'PRELOOP_DEFAULT_VERSION="${PRELOOP_DEFAULT_VERSION:-' + version + '}"'
        )
    else:
        marker = "{ Get-LatestPreloopVersion -Repo $repo -Asset $asset } else"
        replacement = "{ '" + version + "' } else"
    if content.count(marker) != 1:
        raise ValueError(f"Expected one version default in {name}")
    return content.replace(marker, replacement)
