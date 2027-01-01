"""Bounded cache of CEL programs, independent of request and account bindings."""

import math
from functools import lru_cache
from typing import Any, Callable

import celpy
from celpy import celtypes
from celpy.evaluation import base_functions


def _ordered(compare: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse to order a boolean against a number, or anything against NaN."""

    def ordered(left: Any, right: Any) -> Any:
        if isinstance(left, celtypes.BoolType) != isinstance(
            right, celtypes.BoolType
        ) or any(
            isinstance(value, celtypes.DoubleType) and math.isnan(value)
            for value in (left, right)
        ):
            # CEL reports this as a missing overload, like any other mismatch.
            raise TypeError("values cannot be ordered")
        return compare(left, right)

    return ordered


@lru_cache(maxsize=1)
def ordering_functions() -> dict[str, Callable[..., Any]]:
    """Return the CEL ordering operators used for every policy condition."""
    return {name: _ordered(base_functions[name]) for name in _ORDERING}


_ORDERING = ("_<_", "_<=_", "_>_", "_>=_")


@lru_cache(maxsize=256)
def compile_cel_program(expression: str) -> celpy.Runner:
    """Compile an expression once for validation and subsequent evaluations.

    Each evaluation creates its own activation; request values never enter
    this cache. Eviction bounds memory when accounts edit their policies.
    """
    environment = celpy.Environment()
    return environment.program(
        environment.compile(expression), functions=ordering_functions()
    )
