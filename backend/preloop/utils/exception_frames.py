"""Say where an exception was raised without logging what it carried."""

from __future__ import annotations

import traceback
from pathlib import Path

# Not resolved: code objects keep the path a symlinked install was loaded from.
_PACKAGE_ROOT = Path(__file__).parents[1]


def exception_frames(exc: BaseException, *, limit: int = 6) -> str:
    """Return the code locations an exception passed through, innermost first.

    Only file, line and function names are read. The message, source lines and
    local variables can hold request data or SQL parameters and are left out.
    Third-party frames are skipped, except the one that raised.

    Args:
        exc: A caught exception.
        limit: The most locations to return.

    Returns:
        Locations joined by `` <- ``, or ``unknown`` without a traceback.
    """
    locations: list[str] = []
    for frame, line in reversed(list(traceback.walk_tb(exc.__traceback__))):
        path = Path(frame.f_code.co_filename)
        if path.is_relative_to(_PACKAGE_ROOT):
            name = path.relative_to(_PACKAGE_ROOT.parent).as_posix()
        elif not locations:
            # Two parts name the library file, not the server's directories.
            name = "/".join(path.parts[-2:])
        else:
            continue
        locations.append(f"{name}:{line} in {frame.f_code.co_name}")
        if len(locations) >= limit:
            break
    return " <- ".join(locations) or "unknown"
