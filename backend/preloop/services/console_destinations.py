"""The console's destinations, as the backend may name them.

The console owns the list and every route (``console-destinations.ts``). This
module reads the generated mirror, which carries no route, so nothing here can
send a person to an address. A destination is an id from the list, and a form
accepts only the fields the list gives it.
"""

import re
from collections.abc import Callable, Mapping
from functools import cache
from importlib.resources import files
from typing import Annotated, Literal, NamedTuple

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, WithJsonSchema

FieldType = Literal[
    "text", "multiline", "choice", "email", "amount", "page", "condition"
]
# The lists a field may choose an existing object from (``agent_choices``).
PickKind = Literal["preset", "tracker", "repository", "budget", "tool"]
_AMOUNT = re.compile(r"\d{1,9}(?:\.\d{1,2})?")
# "state == closed", "amount > 50" or "note empty": one argument, compared.
_CONDITION = re.compile(
    r"(?:args\.)?(?P<argument>[A-Za-z_][\w-]*)\s+"
    r"(?:(?P<empty>empty)|(?P<comparison>\S+)\s+(?P<value>\S.*))"
)
_EMAIL = re.compile(r"[^\s@<>,;\"']{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


class DestinationField(BaseModel):
    """One control of a form that may be filled for the person."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    label: str
    type: FieldType
    max: int | None = None
    choices: dict[str, str] = Field(default_factory=dict)
    # Filled only with a value the person typed themselves.
    typed: bool = False
    # The value names one existing object. The server resolves it to an id.
    pick: PickKind | None = None
    # The form has nothing to open without this value.
    required: bool = False
    # What the card calls it while the draft leaves it empty and the form
    # needs it.
    left: str | None = None


class DestinationSpec(BaseModel):
    """A console page or form, without its route."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    label: str
    permissions: tuple[str, ...]
    feature: str | None = None
    form: str | None = None
    action: str | None = None
    # What the agent never fills, in the words of the card.
    never: str | None = None
    # The button that leads on when the form opens, and the one that saves.
    next: str | None = None
    last: str | None = None
    # How many steps the form counts, when it counts them.
    steps: int | None = None
    # The server record that means the person finished here.
    done: str | None = None
    fields: dict[str, DestinationField]


class _Mirror(BaseModel):
    """The generated file as a whole."""

    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    destinations: dict[str, DestinationSpec]


@cache
def registry() -> Mapping[str, DestinationSpec]:
    """Load the mirror shipped with this release, once."""
    source = files("preloop.catalog").joinpath("destinations.yaml")
    return _Mirror.model_validate(yaml.safe_load(source.read_text())).destinations


def _known(value: str) -> str:
    """Refuse any id outside the console's list."""
    if value not in registry():
        raise ValueError("Unknown destination.")
    return value


Destination = Annotated[
    str,
    AfterValidator(_known),
    WithJsonSchema({"type": "string", "enum": sorted(registry())}),
]


def opens(
    spec: DestinationSpec,
    allowed: Callable[[str], bool],
    features: Mapping[str, bool],
) -> bool:
    """Whether a person may open a destination: every permission and its feature."""
    return (not spec.feature or features.get(spec.feature) is True) and all(
        allowed(permission) for permission in spec.permissions
    )


class Condition(NamedTuple):
    """One comparison of one argument, as the rule editor takes it."""

    argument: str
    comparison: str
    value: str

    def text(self) -> str:
        """Write it the one way the console reads it."""
        return " ".join(part for part in self if part)


def condition(field: DestinationField, text: str) -> Condition | None:
    """Read a condition, or None when it is not one the editor can take."""
    found = _CONDITION.fullmatch(text.strip())
    if found is None:
        return None
    if found["empty"]:
        return Condition(found["argument"], "empty", "")
    value = found["value"].strip()
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    if found["comparison"] not in field.choices or not value:
        return None
    return Condition(found["argument"], found["comparison"], value)


def problem(field: DestinationField, value: str) -> str | None:
    """Say why a value does not fit a field, without repeating the value."""
    if not value.strip():
        return "is empty"
    if field.max is not None and len(value) > field.max:
        return f"is longer than {field.max} characters"
    if field.type != "multiline" and re.search(r"[\x00-\x1f\x7f]", value):
        return "must be one line"
    if field.type == "choice" and value not in field.choices:
        return "must be one of " + ", ".join(field.choices)
    if field.type == "amount" and not _AMOUNT.fullmatch(value):
        return "must be a plain amount"
    if field.type == "email" and not _EMAIL.fullmatch(value):
        return "must be one email address"
    if field.type == "condition" and condition(field, value) is None:
        return (
            "must be one argument of the tool, a comparison and a value, like "
            f"state == closed. Comparisons: {', '.join(field.choices)}"
        )
    if field.type == "page":
        from preloop.services.capabilities import pages

        if value not in pages():
            return "must be a documentation page id"
    return None


def shown(field: DestinationField, value: str) -> str:
    """Return a value as the person reads it on the card."""
    if field.type == "condition" and (found := condition(field, value)):
        words = found._replace(comparison=field.choices[found.comparison])
        return words.text()
    return field.choices.get(value, value)
