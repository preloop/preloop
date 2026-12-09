"""Match provider labels to subscription catalog entries."""

from preloop.catalog.provider_plan_labels import DEVICE_LABELS


def match_label(provider: str, label: str) -> str | None:
    """Return the catalog key for an explicit device label alias."""
    normalized = label.strip().casefold()
    return next(
        (
            key
            for key, aliases in DEVICE_LABELS.get(provider, {}).items()
            if normalized in aliases
        ),
        None,
    )
