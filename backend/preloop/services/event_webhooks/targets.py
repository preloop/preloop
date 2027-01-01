"""The network policy for addresses that an account member can choose.

Private servers stay reachable unless an operator turns on
``outbound_block_private_targets``. That setting covers every outbound request to
a member's address. ``webhook_block_private_targets`` is the older switch for
webhooks alone. Checks at registration give immediate feedback; the transports in
:mod:`preloop.services.event_webhooks.transport` resolve, check and pin the
address again for each connection.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from collections.abc import Sequence
from typing import Optional
from urllib.parse import urlparse

from preloop.config import settings

logger = logging.getLogger(__name__)

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

RUNNER_GUIDE_URL = "https://docs.preloop.ai/guide/tools/runner-mcp/"

#: What a person reads. It never says which address was found or how it was
#: recognised, and it is the same whether or not anything listens there.
INTERNAL_ADDRESS_MESSAGE = (
    "This is an internal address, so Preloop cannot connect to it. "
    "You can connect a local server through a runner: " + RUNNER_GUIDE_URL
)

#: The same for a target that no runner can reach on a person's behalf.
INTERNAL_TARGET_MESSAGE = (
    "This is an internal address, so Preloop cannot connect to it. "
    "Use an address that can be reached from the internet."
)

#: Ranges in which cloud providers run metadata, credential and platform services
#: outside the link-local range. The whole range is closed, because a provider may
#: add services next to the known one.
_METADATA = tuple(
    ipaddress.ip_network(network)
    for network in (
        "100.100.100.0/24",  # Alibaba Cloud
        "168.63.129.16/32",  # Azure
        "192.0.0.0/24",  # Oracle Cloud, in a block reserved for protocols
        "fd00:42::/64",  # Scaleway
        "fd00:100::100:0/112",  # Alibaba Cloud
        "fd00:a9fe::/32",  # Akamai
        "fd00:c1::/64",  # Oracle Cloud
        "fd00:ec2::/32",  # AWS, including EKS credentials
        "fd20:ce::/64",  # Google Cloud
    )
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NUMBER = re.compile(r"0x[0-9a-f]*|[0-9]+", re.IGNORECASE)

#: Names that only mean something inside a cluster or on the host itself.
INTERNAL_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".svc",
    ".cluster.local",
    ".localdomain",
)


class BlockedTargetError(ValueError):
    """The target is in address space that this deployment refuses."""


def outbound_targets_guarded() -> bool:
    """Whether internal addresses are blocked for every outbound request."""
    return bool(settings.outbound_block_private_targets)


def webhook_targets_guarded() -> bool:
    """Whether internal addresses are blocked for webhooks."""
    return bool(settings.webhook_block_private_targets) or outbound_targets_guarded()


def tracker_targets_guarded() -> bool:
    """Whether internal addresses are blocked for tracker connection tests."""
    return bool(settings.tracker_block_private_targets) or outbound_targets_guarded()


def allowed_networks() -> tuple[IPNetwork, ...]:
    """Networks the operator keeps reachable while internal ones are blocked."""
    networks: list[IPNetwork] = []
    for part in settings.outbound_allowed_cidrs.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("Ignoring an invalid OUTBOUND_ALLOWED_CIDRS entry")
    return tuple(networks)


def embedded_ipv4(address: IPAddress) -> IPAddress:
    """The IPv4 address that a mapped, 6to4 or NAT64 address leads to."""
    if not isinstance(address, ipaddress.IPv6Address):
        return address
    return (
        address.ipv4_mapped
        or address.sixtofour
        or (
            ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
            if address in _NAT64
            else address
        )
    )


def is_cloud_metadata(address: IPAddress) -> bool:
    """Whether a cloud provider may answer here with credentials of the machine.

    Providers often repeat 169.254 (a9fe) in a private IPv6 address, so every
    such address counts, also of a provider that is not listed.
    """
    if any(address in network for network in _METADATA):
        return True
    return (
        isinstance(address, ipaddress.IPv6Address)
        and address.is_private
        and "a9fe" in address.exploded.split(":")
    )


def blocked_reason_for_address(
    raw: str, allowed: Sequence[IPNetwork] = ()
) -> Optional[str]:
    """Return why one resolved address is off limits, or None.

    Args:
        raw: Address text. An IPv6 zone is ignored.
        allowed: Networks the operator opened. They never open link-local, cloud
            metadata, multicast or unspecified addresses.

    Returns:
        A short reason such as ``"loopback"``, or None when it may be contacted.
    """
    try:
        given = ipaddress.ip_address(raw.split("%", 1)[0])
        address = embedded_ipv4(given)
    except ValueError:
        return "invalid address"
    if address.is_link_local:
        return "link-local"
    if is_cloud_metadata(address):
        return "metadata"
    if address.is_multicast or address.is_unspecified:
        return "reserved"
    if any(address in network for network in allowed):
        return None
    if isinstance(given, ipaddress.IPv6Address) and (
        given.sixtofour or given.teredo or given in _NAT64
    ):
        # A gateway picks the real destination, so the check cannot vouch for it.
        return "transition address"
    if address.is_loopback:
        return "loopback"
    # ipaddress treats deprecated IPv6 site-local space as globally reachable.
    if isinstance(address, ipaddress.IPv6Address) and address.is_site_local:
        return "site-local"
    if address.is_private:
        return "private"
    if address.is_reserved:
        return "reserved"
    if not address.is_global:
        return "non-global"
    return None


# Former private name, kept for existing importers.
_blocked_reason_for_address = blocked_reason_for_address


def _is_address_notation(host: str) -> bool:
    """Whether a host is an address, also as ``0177.0.0.1``, ``0x7f.1`` or ``2130706433``."""
    return ":" in host or _NUMBER.fullmatch(host.rpartition(".")[2]) is not None


def is_internal_host_name(host: str) -> bool:
    """Whether a name can only belong to this host or cluster.

    A name without a dot resolves through the cluster search path, to the
    database or the API itself.
    """
    name = host.lower().rstrip(".")
    if _is_address_notation(name):
        return False
    return "." not in name or name.endswith(INTERNAL_SUFFIXES)


def resolver_name(host: str, allowed: Sequence[IPNetwork]) -> str:
    """The name to look up while everything is guarded.

    A final dot keeps the resolver from trying the cluster's search path, which
    would answer for ``service.namespace``. An operator who opened networks may
    rely on short names, so theirs stay as they are.
    """
    if not outbound_targets_guarded() or allowed or _is_address_notation(host):
        return host
    return host.rstrip(".") + "."


def checked_target_addresses(
    host: str, allowed: Optional[Sequence[IPNetwork]] = None
) -> list[str]:
    """Resolve once and reject the entire answer if any address is disallowed.

    Args:
        host: Host name or address literal.
        allowed: Networks that stay reachable; the operator's list when None.

    Returns:
        The addresses a connection to ``host`` may use.

    Raises:
        BlockedTargetError: The name or one of its addresses is refused.
        ValueError: The host is missing or does not resolve.
    """
    if not host:
        raise ValueError("no host")
    networks = allowed_networks() if allowed is None else tuple(allowed)
    # While everything is guarded, an internal name gets one answer whether or not
    # it exists. Otherwise the error would list the services of the cluster.
    internal = outbound_targets_guarded() and is_internal_host_name(host)
    if internal and not networks:
        raise BlockedTargetError("internal host name")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        name = resolver_name(host, networks)
        try:
            addresses = list(
                dict.fromkeys(
                    str(info[4][0]) for info in socket.getaddrinfo(name, None)
                )
            )
        except (OSError, UnicodeError) as exc:
            if internal:
                raise BlockedTargetError("internal host name") from exc
            raise ValueError("unresolvable") from exc
    else:
        addresses = [str(literal)]
    if not addresses:
        raise ValueError("unresolvable")
    for address in addresses:
        reason = blocked_reason_for_address(address, networks)
        if reason:
            raise BlockedTargetError("internal host name" if internal else reason)
    return addresses


def blocked_target_reason(url: str) -> Optional[str]:
    """Return why this URL may not be registered as a webhook, or None.

    Args:
        url: The absolute http(s) URL an operator wants to register.

    Returns:
        A short reason string ("loopback", "private", "unresolvable", ...) or
        None. Always None while webhooks are not guarded.
    """
    if not webhook_targets_guarded():
        return None
    try:
        checked_target_addresses((urlparse(url).hostname or "").strip())
    except ValueError as exc:
        return str(exc)
    return None


def is_internal_target(url: str) -> bool:
    """Whether the guard refuses this URL as an internal address.

    A name that does not resolve is not refused here: the connection reports it
    like any other failure. Blocks on DNS, so call it off the event loop.

    Args:
        url: Absolute URL an account member entered.
    """
    if not outbound_targets_guarded():
        return False
    try:
        checked_target_addresses((urlparse(url).hostname or "").strip())
    except BlockedTargetError:
        return True
    except ValueError:
        return False
    return False
