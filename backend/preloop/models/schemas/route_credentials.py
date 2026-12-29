"""Write-only credentials in the free-form settings of an approval route.

``approval_config`` and ``channel_configs`` accept any key, so a read returns
the values of the settings listed here and replaces every other value with
:data:`MASKED_CREDENTIAL`. A key nobody listed is hidden, not published.
"""

from __future__ import annotations

from typing import Any

from .webhook_urls import MASKED_WEBHOOK

#: Stands for a stored value on reads. Sending it back keeps that value.
MASKED_CREDENTIAL = MASKED_WEBHOOK

PUBLIC_APPROVAL_SETTINGS = frozenset(
    {
        "approver",
        "expose_comment_to_agent",
        "external_approval_hosts",
        "external_approval_link",
        "guidelines",
        "model",
        "note_caller_user_id",
        "provider",
        "sensitive",
        "timeout",
    }
)
PUBLIC_CHANNEL_SETTINGS = frozenset(
    {
        "channel",
        "channel_id",
        "channel_name",
        "connection_id",
        "dms",
        "enabled",
    }
)
#: Two names of one destination: writing either replaces both.
_ADDRESS = frozenset({"url", "webhook_url"})


def _is_set(value: Any) -> bool:
    return value not in (None, "", {}, [])


def _is_plain(value: Any) -> bool:
    """A listed setting is published only as plain values, never as an address."""
    if isinstance(value, list):
        return all(_is_plain(item) for item in value if not isinstance(item, list))
    if isinstance(value, str):
        return "://" not in value
    return isinstance(value, (bool, int, float))


def _public(config: dict[str, Any], listed: frozenset[str]) -> dict[str, Any]:
    return {
        key: value
        if not _is_set(value) or (key in listed and _is_plain(value))
        else MASKED_CREDENTIAL
        for key, value in config.items()
    }


def public_approval_config(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return ``approval_config`` with every unlisted value masked."""
    return None if config is None else _public(config, PUBLIC_APPROVAL_SETTINGS)


def public_channel_configs(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return ``channel_configs`` with every unlisted value of a channel masked."""
    if config is None:
        return None
    return {
        channel: _public(entry, PUBLIC_CHANNEL_SETTINGS)
        if isinstance(entry, dict)
        else entry
        if not _is_set(entry) or isinstance(entry, bool)
        else MASKED_CREDENTIAL
        for channel, entry in config.items()
    }


def _restored(key: str, value: Any, stored: Any) -> Any:
    """Resolve the placeholder to the stored value; refuse it when there is none."""
    if not isinstance(value, str) or MASKED_CREDENTIAL not in value:
        return value
    if value != MASKED_CREDENTIAL or not _is_set(stored):
        raise ValueError(
            f"Enter a new value for {key}. The placeholder only keeps a value "
            "already saved on this route."
        )
    return stored


def _merged(
    config: dict[str, Any], stored: Any, listed: frozenset[str], keep_omitted: bool
) -> dict[str, Any]:
    stored = stored if isinstance(stored, dict) else {}

    def saved(key: str) -> Any:
        """The stored value, under either name when the key is an address."""
        names = [key, *sorted(_ADDRESS - {key})] if key in _ADDRESS else [key]
        return next((stored[n] for n in names if _is_set(stored.get(n))), None)

    result = {
        key: _restored(key, value, saved(key))
        for key, value in config.items()
        if value is not None or key in listed
    }
    if keep_omitted:
        given = set(config)
        if given & _ADDRESS:
            given |= _ADDRESS
        for key, value in stored.items():
            if key not in given and key not in listed:
                result[key] = value
    return result


def merge_approval_config(
    config: dict[str, Any] | None, stored: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Apply write-only semantics to an incoming ``approval_config``.

    Listed settings are replaced as a whole. Any other stored value is kept
    when its key is omitted or carries the placeholder, and removed by null.

    Args:
        config: The submitted value. ``None`` removes everything.
        stored: The route's current value.

    Returns:
        The value to store.

    Raises:
        ValueError: The placeholder names nothing stored, or the AI provider
            address changes without its key.
    """
    if config is None:
        return None
    merged = _merged(config, stored, PUBLIC_APPROVAL_SETTINGS, True)
    before = stored or {}
    if (
        # Removing the address sends the key to the provider's own one.
        (merged.get("api_endpoint") or None) != (before.get("api_endpoint") or None)
        and _is_set(before.get("api_key"))
        and config.get("api_key", MASKED_CREDENTIAL) == MASKED_CREDENTIAL
    ):
        # A key saved for one address is not sent to another.
        raise ValueError("Enter api_key again to change api_endpoint.")
    return merged


def merge_channel_configs(
    config: dict[str, Any] | None,
    stored: dict[str, Any] | None = None,
    *,
    keep_omitted: bool = True,
) -> dict[str, Any] | None:
    """Apply write-only semantics to an incoming ``channel_configs``.

    The submitted channels replace the stored ones, so leaving a channel out
    removes it with its credentials. Inside a channel that stays, an omitted or
    masked credential is kept and null removes it. The listed settings, which
    a read returns, are replaced as a whole.

    Args:
        config: The submitted value. ``None`` removes every channel.
        stored: The route's current value.
        keep_omitted: False restores a snapshot exactly as it was saved.

    Returns:
        The value to store.

    Raises:
        ValueError: The placeholder names nothing stored.
    """
    if config is None:
        return None
    before = stored or {}
    return {
        channel: _merged(
            entry, before.get(channel), PUBLIC_CHANNEL_SETTINGS, keep_omitted
        )
        if isinstance(entry, dict)
        else _restored(channel, entry, before.get(channel))
        for channel, entry in config.items()
    }
