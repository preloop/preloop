"""FastAPI dependency contract shared by permission decorators."""

from collections.abc import Callable, Iterator
from typing import Any, TypeVar

from starlette.routing import Mount

_Handler = TypeVar("_Handler", bound=Callable[..., Any])


def permission_checked(handler: _Handler) -> _Handler:
    """Mark a permission wrapper for validation when its route is registered."""
    handler._requires_permission_dependencies = True  # type: ignore[attr-defined]
    return handler


def permission_routes(app: Any) -> Iterator[tuple[str, Callable[..., Any], Any]]:
    """Yield protected routes, including plugin routers and mounted applications."""
    from preloop.api.auth.ci_policy import effective_routes, route_description

    for route in effective_routes(app):
        path, _, endpoint = route_description(route)
        original = getattr(route, "original_route", route)
        if isinstance(original, Mount):
            child = original.app
            while child is not None and not hasattr(child, "routes"):
                child = getattr(child, "app", None)
            if child is not None:
                yield from permission_routes(child)
        if getattr(endpoint, "_requires_permission_dependencies", False):
            yield path, endpoint, getattr(original, "dependant", None)


def validate_permission_routes(app: Any) -> None:
    """Reject permission handlers missing a named FastAPI dependency at startup.

    Args:
        app: The application with core and installed plugin routers registered.

    Raises:
        TypeError: A protected endpoint lacks a user or session dependency.
    """
    for path, endpoint, dependant in permission_routes(app):
        injected = {dep.name for dep in getattr(dependant, "dependencies", ())}
        missing = {"current_user", "db"} - injected
        if missing:
            raise TypeError(
                f"{endpoint.__module__}.{endpoint.__qualname__} ({path}) "
                f"requires FastAPI dependencies: {', '.join(sorted(missing))}"
            )
