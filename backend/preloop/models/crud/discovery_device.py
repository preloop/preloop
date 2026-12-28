"""Who and what stands behind a discovery device fingerprint.

A discovery report keys a workstation by a salted fingerprint and, from
current CLIs, a ``device`` block naming the machine. This module keeps the
latest block per fingerprint and joins everything else the server holds, so
the compliance views show a device by a name a person recognises, best
first:

* an admin-given label,
* the hostname the device reported,
* the hostname or name of a runner registered from the same workstation,
* the hostname recorded when an agent on it was onboarded,

and the people behind it: whoever's credential sent the reports, registered
the runner, or owns an onboarded agent there. Device fleet (enterprise)
names devices from the same runner and onboarding records.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name, named_users
from preloop.models import models
from preloop.models.crud.agent_approval import HARNESS_AGENT_KINDS
from preloop.models.crud.flow_runner import ONLINE_HEARTBEAT_TTL
from preloop.models.models.discovered_agent_candidate import (
    CANDIDATE_STATUS_ONBOARDED,
)
from preloop.models.models.discovery_device import (
    DEVICE_FIELD_LENGTHS,
    DEVICE_LABEL_MAX_LENGTH,
)

#: Where a device name came from, best first.
NAME_SOURCES = (
    "label",
    "reported_hostname",
    "runner_hostname",
    "runner_name",
    "enrollment_hostname",
)
#: Machine details a report may carry, as stored and returned.
REPORTED_FIELDS = tuple(DEVICE_FIELD_LENGTHS)


def _aware(value: datetime | None) -> datetime | None:
    """Read a naive timestamp as UTC so values from every table compare."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _earliest(*values: datetime | None) -> datetime | None:
    present = [v for v in (_aware(x) for x in values) if v is not None]
    return min(present) if present else None


def _latest(*values: datetime | None) -> datetime | None:
    present = [v for v in (_aware(x) for x in values) if v is not None]
    return max(present) if present else None


def person_view(user: models.User) -> dict[str, Any]:
    """The fields the console shows for a person, as on the Users page.

    Args:
        user: The user row.

    Returns:
        ``id``, ``name`` (full name, else username, else e-mail), ``email``
        and ``claimed`` (False here; True on a device the person is credited
        with only through a Claude seat that claimed their email).
    """
    return {
        "id": user.id,
        "name": member_name(user),
        "email": user.email,
        "claimed": False,
    }


class CRUDDiscoveryDevice:
    """Read model over the device fingerprints an account reported."""

    def _new(self, fingerprint: str) -> dict[str, Any]:
        return {
            "fingerprint": fingerprint,
            "label": None,
            **{field: None for field in REPORTED_FIELDS},
            "cli_version": None,
            "reported_at": None,
            "name": None,
            "name_source": None,
            "os": None,
            "people": {},
            "agents": {},
            "extension_count": 0,
            "first_seen_at": None,
            "last_seen_at": None,
            "runner_ids": [],
        }

    def labels(
        self, db: Session, *, account_id: UUID, fingerprints: list[str]
    ) -> dict[str, str]:
        """Return admin labels for the requested devices in this account."""
        if not fingerprints:
            return {}
        device = models.DiscoveryDevice
        rows = db.execute(
            select(device.workstation_fingerprint, device.label).where(
                device.account_id == account_id,
                device.workstation_fingerprint.in_(fingerprints),
                device.label.is_not(None),
            )
        )
        return {fingerprint: label for fingerprint, label in rows}

    def directory(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprints: list[str] | None = None,
        person_id: UUID | None = None,
        include_runner_versions: bool = False,
    ) -> list[dict[str, Any]]:
        """Return every device that reported, with its best name and people.

        Args:
            db: Active session.
            account_id: Account to read.
            fingerprints: Only these devices, when given.
            person_id: Only devices this user is linked to, when given.
            include_runner_versions: Harness versions from runners are
                admin-only; False leaves them out.

        Returns:
            Dicts with ``fingerprint``, ``label``, ``name`` (None when the
            server holds no name), ``name_source``, ``os``, ``people``
            (list of :func:`person_view`), ``agents`` (``agent_kind``,
            ``version``, ``onboarded``, ``enrolled``: the managed agents
            onboarded there with ``id``, ``name`` and ``role`` taken from the
            agent's ``role`` tag), ``extension_count``,
            ``first_seen_at``, ``last_seen_at`` and ``runner_ids``; most
            recently seen first.
        """
        wanted = set(fingerprints) if fingerprints is not None else None
        if wanted is not None and not wanted:
            return []
        devices: dict[str, dict[str, Any]] = {}
        user_ids: dict[str, set[UUID]] = {}

        def device(fingerprint: str) -> dict[str, Any] | None:
            if wanted is not None and fingerprint not in wanted:
                return None
            if fingerprint not in devices:
                devices[fingerprint] = self._new(fingerprint)
                user_ids[fingerprint] = set()
            return devices[fingerprint]

        def scoped(column: Any) -> list[Any]:
            return [column.in_(wanted)] if wanted is not None else []

        candidate, agent = models.DiscoveredAgentCandidate, models.ManagedAgent
        hostnames: dict[str, str] = {}
        for row, owner_id, enrolled_host, enrolled_name, enrolled_tags in db.execute(
            select(
                candidate,
                agent.owner_user_id,
                agent.enrollment_hostname,
                agent.display_name,
                agent.tags,
            )
            .outerjoin(agent, agent.id == candidate.managed_agent_id)
            .where(
                candidate.account_id == account_id,
                candidate.status != "ignored",
                *scoped(candidate.workstation_fingerprint),
            )
        ):
            item = device(row.workstation_fingerprint)
            if item is None:
                continue
            item["os"] = item["os"] or row.os_family
            item["first_seen_at"] = _earliest(item["first_seen_at"], row.first_seen_at)
            item["last_seen_at"] = _latest(item["last_seen_at"], row.last_seen_at)
            held = item["agents"].get(row.agent_kind)
            onboarded = models.candidate_is_onboarded(row.status, row.managed_agent_id)
            if held is None or (row.agent_version and not held["version"]):
                item["agents"][row.agent_kind] = {
                    "agent_kind": row.agent_kind,
                    "version": row.agent_version,
                    "onboarded": onboarded or bool(held and held["onboarded"]),
                    "enrolled": held["enrolled"] if held else [],
                }
            elif onboarded:
                held["onboarded"] = True
            enrolled = item["agents"][row.agent_kind]["enrolled"]
            if enrolled_name is not None and all(
                e["id"] != row.managed_agent_id for e in enrolled
            ):
                role = (enrolled_tags or {}).get("role")
                enrolled.append(
                    {
                        "id": row.managed_agent_id,
                        "name": enrolled_name,
                        "role": role if isinstance(role, str) else None,
                    }
                )
            if owner_id is not None:
                user_ids[row.workstation_fingerprint].add(owner_id)
            if enrolled_host:
                hostnames.setdefault(row.workstation_fingerprint, enrolled_host)

        extension = models.DiscoveredExtension
        for fingerprint, count, first, last in db.execute(
            select(
                extension.workstation_fingerprint,
                func.count(extension.id),
                func.min(extension.first_seen_at),
                func.max(extension.last_seen_at),
            )
            .where(
                extension.account_id == account_id,
                extension.present.is_(True),
                *scoped(extension.workstation_fingerprint),
            )
            .group_by(extension.workstation_fingerprint)
        ):
            item = device(fingerprint)
            if item is None:
                continue
            item["extension_count"] = int(count)
            item["first_seen_at"] = _earliest(item["first_seen_at"], first)
            item["last_seen_at"] = _latest(item["last_seen_at"], last)

        org_owners, claimed, enrolled_at = self._org_route_people(
            db, account_id=account_id, fingerprints=wanted
        )

        # Reports from a person's credential name that person; runner
        # reports use the runner id as their source and name nobody. On a
        # machine that enrolled through a Claude organization, reports sent
        # before the enrollment belong to an earlier setup and name nobody.
        observation, api_key = models.DiscoveryObservation, models.ApiKey
        user = models.User
        reporter = func.coalesce(api_key.user_id, user.id)
        for fingerprint, user_id, last_received in db.execute(
            select(
                observation.workstation_fingerprint,
                reporter,
                func.max(observation.received_at),
            )
            .outerjoin(api_key, api_key.id == observation.source_ref)
            .outerjoin(user, user.id == observation.source_ref)
            .where(
                observation.account_id == account_id,
                reporter.is_not(None),
                *scoped(observation.workstation_fingerprint),
            )
            .group_by(observation.workstation_fingerprint, reporter)
        ):
            since = enrolled_at.get(fingerprint)
            received = _aware(last_received)
            if since is not None and received is not None and received < since:
                continue
            if device(fingerprint) is not None:
                user_ids[fingerprint].add(user_id)

        runner = models.FlowRunner
        runner_names: dict[str, tuple[str, str]] = {}
        for runner_row in db.scalars(
            select(runner).where(
                runner.account_id == account_id,
                runner.workstation_fingerprint.is_not(None),
                *scoped(runner.workstation_fingerprint),
            )
        ):
            fingerprint = runner_row.workstation_fingerprint or ""
            item = device(fingerprint)
            if item is None:
                continue
            item["runner_ids"].append(runner_row.id)
            item["os"] = item["os"] or runner_row.os
            # An organization device's runner is credited through the device.
            if (
                runner_row.registered_by_user_id is not None
                and runner_row.claude_org_device_id is None
            ):
                user_ids[fingerprint].add(runner_row.registered_by_user_id)
            if runner_row.hostname:
                runner_names.setdefault(
                    fingerprint, (runner_row.hostname, "runner_hostname")
                )
            elif runner_row.name:
                runner_names.setdefault(fingerprint, (runner_row.name, "runner_name"))
            for entry in (runner_row.harness_inventory or {}).get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                kind = HARNESS_AGENT_KINDS.get(str(entry.get("harness") or ""))
                if kind is None:
                    continue
                version = entry.get("version") if include_runner_versions else None
                held = item["agents"].get(kind)
                if held is None:
                    item["agents"][kind] = {
                        "agent_kind": kind,
                        "version": version if isinstance(version, str) else None,
                        "onboarded": True,
                        "enrolled": [],
                    }
                else:
                    held["onboarded"] = True
                    if isinstance(version, str) and not held["version"]:
                        held["version"] = version

        record = models.DiscoveryDevice
        records = {}
        for record_row in db.scalars(
            select(record).where(
                record.account_id == account_id,
                *scoped(record.workstation_fingerprint),
            )
        ):
            if device(record_row.workstation_fingerprint) is None:
                continue
            records[record_row.workstation_fingerprint] = record_row
            if record_row.reported_by_user_id is not None:
                user_ids[record_row.workstation_fingerprint].add(
                    record_row.reported_by_user_id
                )

        for fingerprint, owners in org_owners.items():
            if fingerprint in devices:
                user_ids[fingerprint].update(owners)

        everyone = {uid for ids in user_ids.values() for uid in ids}
        people = (
            {
                u.id: person_view(u)
                for u in db.scalars(
                    named_users([account_id]).where(
                        user.id.in_(everyone), user.account_id == account_id
                    )
                )
            }
            if everyone
            else {}
        )

        out: list[dict[str, Any]] = []
        for fingerprint, item in devices.items():
            item["people"] = sorted(
                (
                    {**people[u], "claimed": (fingerprint, u) in claimed}
                    for u in user_ids[fingerprint]
                    if u in people
                ),
                key=lambda p: (str(p["name"]).lower(), str(p["id"])),
            )
            if person_id is not None and person_id not in {
                p["id"] for p in item["people"]
            }:
                continue
            for entry in item["agents"].values():
                entry["enrolled"].sort(key=lambda e: (e["name"].lower(), str(e["id"])))
            item["agents"] = sorted(
                item["agents"].values(), key=lambda a: a["agent_kind"]
            )
            latest = records.get(fingerprint)
            if latest is not None:
                item["label"] = latest.label
                for field in (*REPORTED_FIELDS, "cli_version"):
                    item[field] = getattr(latest, field)
                item["reported_at"] = _aware(latest.reported_at)
                item["last_seen_at"] = _latest(item["last_seen_at"], latest.reported_at)
            if item["label"]:
                item["name"], item["name_source"] = item["label"], "label"
            elif item["hostname"]:
                item["name"] = item["hostname"]
                item["name_source"] = "reported_hostname"
            elif fingerprint in runner_names:
                item["name"], item["name_source"] = runner_names[fingerprint]
            elif fingerprint in hostnames:
                item["name"] = hostnames[fingerprint]
                item["name_source"] = "enrollment_hostname"
            out.append(item)
        out.sort(
            key=lambda d: (
                d["last_seen_at"] or datetime.min.replace(tzinfo=UTC),
                d["fingerprint"],
            ),
            reverse=True,
        )
        return out

    def known(self, db: Session, *, account_id: UUID, fingerprint: str) -> bool:
        """Whether the account ever saw this device.

        Args:
            db: Active session.
            account_id: Account to read.
            fingerprint: Device fingerprint.

        Returns:
            True when a candidate, extension, observation, runner, policy
            delivery or control expectation names it.
        """
        for model in (
            models.DiscoveredAgentCandidate,
            models.DiscoveredExtension,
            models.DiscoveryObservation,
            models.FlowRunner,
            models.DiscoveryDevice,
            models.ExtensionPolicyDelivery,
            models.ControlExpectation,
        ):
            found = db.scalar(
                select(model.id)
                .where(
                    model.account_id == account_id,
                    model.workstation_fingerprint == fingerprint,
                )
                .limit(1)
            )
            if found is not None:
                return True
        return False

    def delete_for_account(
        self, db: Session, *, account_id: UUID, fingerprint: str
    ) -> dict[str, int]:
        """Erase a device's collected data and detach its runner registrations.

        Args:
            db: Session holding the account's inventory write lock.
            account_id: Account that owns the discovery data.
            fingerprint: Salted workstation identifier.

        Returns:
            Counts for the deletion audit. The caller commits the transaction.
        """
        counts = {}
        db.execute(
            delete(models.DiscoveryReceipt).where(
                models.DiscoveryReceipt.account_id == account_id,
                models.DiscoveryReceipt.workstation_fingerprint == fingerprint,
            )
        )
        db.execute(
            delete(models.DiscoveryReview).where(
                models.DiscoveryReview.account_id == account_id,
                models.DiscoveryReview.kind == "device",
                models.DiscoveryReview.subject == fingerprint,
            )
        )
        for model in (
            models.DiscoveredExtension,
            models.DiscoveryObservation,
            models.DiscoveredAgentCandidate,
            models.ExtensionPolicyDelivery,
            models.DiscoveryDevice,
        ):
            counts[model.__tablename__] = (
                db.query(model)
                .filter(
                    model.account_id == account_id,
                    model.workstation_fingerprint == fingerprint,
                )
                .delete(synchronize_session=False)
            )
        finding = models.FleetFinding
        counts["fleet_finding"] = (
            db.query(finding)
            .filter(
                finding.account_id == account_id,
                finding.device_key == f"fp:{fingerprint}",
            )
            .delete(synchronize_session=False)
        )
        runner = models.FlowRunner
        counts["detached_runners"] = (
            db.query(runner)
            .filter(
                runner.account_id == account_id,
                runner.workstation_fingerprint == fingerprint,
            )
            .update({runner.workstation_fingerprint: None}, synchronize_session=False)
        )
        return counts

    def absorb_replaced(
        self,
        db: Session,
        *,
        account_id: UUID,
        replaced: str,
        current: str,
        now: datetime | None = None,
    ) -> bool:
        """Fold a machine's earlier device into its current one; caller commits.

        A machine that first reported under the CLI's random fallback id and
        later under a device reference shows as two devices. The caller has
        verified that the reporter holds the fallback id itself (only its
        salted fingerprint is ever shown), so the earlier device is this
        machine. Candidates move to the current fingerprint with their
        status (onboarded links and ignore decisions survive); extensions,
        observations, policy deliveries and the device row of the earlier
        fingerprint go; its bundle expectations are retired and manual ones
        move. While a connected runner is still bound to the earlier
        fingerprint the fold waits: the runner moves itself on its next
        identity refresh, and a fold now would be undone by its cached
        heartbeat. Stopped runners move with the device.

        Args:
            db: Active session.
            account_id: Reporting account.
            replaced: The machine's earlier fingerprint.
            current: The fingerprint of this report.
            now: Fold time; defaults to the current time.

        Returns:
            True when the earlier device was folded in.
        """
        if not replaced or replaced == current:
            return False
        if not self.known(db, account_id=account_id, fingerprint=replaced):
            return False
        now = now or datetime.now(UTC)
        runner = models.FlowRunner
        live_runner = db.scalar(
            select(runner.id)
            .where(
                runner.account_id == account_id,
                runner.workstation_fingerprint == replaced,
                runner.status != "offline",
                runner.last_heartbeat >= now - ONLINE_HEARTBEAT_TTL,
            )
            .limit(1)
        )
        if live_runner is not None:
            return False
        # A stopped runner cannot send a cached heartbeat; when it starts
        # again it registers under the remembered device reference.
        db.execute(
            update(runner)
            .where(
                runner.account_id == account_id,
                runner.workstation_fingerprint == replaced,
            )
            .values(workstation_fingerprint=current)
        )
        self._move_candidates(
            db, account_id=account_id, replaced=replaced, current=current
        )
        for model in (
            models.DiscoveredExtension,
            models.DiscoveryObservation,
            models.ExtensionPolicyDelivery,
        ):
            db.execute(
                delete(model).where(
                    model.account_id == account_id,
                    model.workstation_fingerprint == replaced,
                )
            )
        self._fold_expectations(
            db,
            account_id=account_id,
            replaced=replaced,
            current=current,
            now=now,
        )
        old_row = self._row(db, account_id=account_id, fingerprint=replaced)
        if old_row is not None:
            new_row = self._row(db, account_id=account_id, fingerprint=current)
            if new_row is not None and not new_row.label and old_row.label:
                new_row.label = old_row.label
                new_row.label_updated_by_user_id = old_row.label_updated_by_user_id
            db.delete(old_row)
        db.flush()
        return True

    def _org_route_people(
        self, db: Session, *, account_id: UUID, fingerprints: set[str] | None
    ) -> tuple[dict[str, set[UUID]], set[tuple[str, UUID]], dict[str, datetime]]:
        """Who each Claude organization device is credited to, by fingerprint.

        A device counts under its plugin reference and, once bootstrapped,
        under its workstation fingerprint. Its owner is the member whose
        email the seat claimed, else the connecting admin
        (:func:`~preloop.models.crud.claude_org_seat.device_owner_id`).

        Args:
            db: Active session.
            account_id: Account to read.
            fingerprints: Only these, when given.

        Returns:
            Owners per fingerprint; ``(fingerprint, user id)`` pairs whose
            seat email is claimed, not yet verified; and when each
            fingerprint enrolled its inventory-only runner.
        """
        from preloop.models.crud.claude_org_seat import device_owner_ids

        org, runner = models.ClaudeOrgDevice, models.FlowRunner
        query = (
            select(org, runner.created_at)
            .outerjoin(runner, runner.id == org.runner_id)
            .where(
                org.account_id == account_id,
                org.bootstrap_state.not_in(("offboarded", "opted_out")),
            )
        )
        if fingerprints is not None:
            query = query.where(
                org.workstation_fingerprint.in_(fingerprints)
                | org.plugin_device_ref.in_(fingerprints)
            )
        owners: dict[str, set[UUID]] = {}
        claimed: set[tuple[str, UUID]] = set()
        enrolled_at: dict[str, datetime] = {}
        rows = list(db.execute(query).tuples())
        owner_of = device_owner_ids(db, [row for row, _ in rows])
        for row, runner_created in rows:
            owner = owner_of[row.id]
            keys = {
                key
                for key in (row.plugin_device_ref, row.workstation_fingerprint)
                if key
            }
            for key in keys:
                if owner is not None:
                    owners.setdefault(key, set()).add(owner)
                    if row.identity_state == "claimed" and owner == row.member_user_id:
                        claimed.add((key, owner))
            fingerprint = row.workstation_fingerprint
            created = _aware(runner_created)
            if (
                fingerprint
                and created is not None
                and row.bootstrap_state == ("enrolled")
            ):
                held = enrolled_at.get(fingerprint)
                enrolled_at[fingerprint] = min(held, created) if held else created
        return owners, claimed, enrolled_at

    def link_plugin_profile(
        self, db: Session, *, device: models.ClaudeOrgDevice
    ) -> None:
        """Move a reporting plugin profile to its CLI workstation.

        Args:
            db: Active exchange transaction.
            device: Enrolling profile with its new workstation fingerprint.
        """
        old, current = device.plugin_device_ref, device.workstation_fingerprint
        if not current or current == old:
            return
        observation = models.DiscoveryObservation
        evidence = select(observation.id).where(
            observation.account_id == device.account_id,
            observation.workstation_fingerprint == old,
        )
        if (
            db.scalar(evidence.where(observation.source_ref == device.id).limit(1))
            is None
        ):
            return
        self._move_candidates(
            db,
            account_id=device.account_id,
            replaced=old,
            current=current,
            profile=("claude_code", device.user_ref),
        )
        # The runner is the reporter of record from here on; the plugin's own
        # observations would keep its reference counted as a second device.
        self._drop_plugin_observations(db, device=device)
        # The shared directory record stays with any remaining profiles or
        # independent CLI reporters. Plugin reports carry no CLI machine details.
        record = self._row(db, account_id=device.account_id, fingerprint=old)
        if record is None or any(
            getattr(record, field) for field in (*REPORTED_FIELDS, "cli_version")
        ):
            return
        candidate = models.DiscoveredAgentCandidate
        if (
            db.scalar(
                select(candidate.id)
                .where(
                    candidate.account_id == device.account_id,
                    candidate.workstation_fingerprint == old,
                )
                .limit(1)
            )
            is not None
        ):
            return
        plugin = models.ClaudeOrgDevice
        plugin_sources = select(plugin.id).where(
            plugin.account_id == device.account_id, plugin.plugin_device_ref == old
        )
        if (
            db.scalar(
                evidence.where(observation.source_ref.not_in(plugin_sources)).limit(1)
            )
            is not None
        ):
            return
        target = self._row(db, account_id=device.account_id, fingerprint=current)
        if target is None:
            record.workstation_fingerprint = current
        else:
            if record.label and not target.label:
                target.label = record.label
                target.label_updated_by_user_id = record.label_updated_by_user_id
            db.delete(record)
        db.flush()

    def _drop_plugin_observations(
        self, db: Session, *, device: models.ClaudeOrgDevice
    ) -> None:
        """Delete the observations this plugin profile filed under its ref."""
        observation = models.DiscoveryObservation
        db.execute(
            delete(observation).where(
                observation.account_id == device.account_id,
                observation.workstation_fingerprint == device.plugin_device_ref,
                observation.source_ref == device.id,
            )
        )

    def fold_linked_plugin_profiles(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str,
        reporting_device: models.ClaudeOrgDevice | None = None,
    ) -> bool:
        """Make a bootstrapped machine one device with one Claude Code.

        After the exchange the runner reports the Claude Code the plugin had
        reported, under the CLI's config path hash instead of the plugin's
        ``user_ref``. When the runner's report holds exactly one Claude Code
        candidate, the plugin's row merges into it (status, managed agent and
        first seen carry over) so the seat attribution is kept. Observations
        the plugin filed under its own reference are dropped, which also
        repairs devices linked before this ran at exchange time.

        Args:
            db: Active report transaction.
            account_id: Reporting account.
            fingerprint: The runner's workstation fingerprint.
            reporting_device: Owning device for an organization runner.
                Its report can fold only that OS user's plugin profile.

        Returns:
            Whether the workstation has linked profiles. Even a report without
            candidates can merge existing rows or retire plugin observations.
        """
        plugin = models.ClaudeOrgDevice
        devices = list(
            db.scalars(
                select(plugin).where(
                    plugin.account_id == account_id,
                    plugin.workstation_fingerprint == fingerprint,
                    plugin.runner_id.is_not(None),
                )
            )
        )
        candidate = models.DiscoveredAgentCandidate
        rank = {"new": 0, "ignored": 1, CANDIDATE_STATUS_ONBOARDED: 2}
        plugin_hashes = {d.user_ref for d in devices}
        for device in devices:
            if reporting_device is not None and device.id != reporting_device.id:
                continue
            self._drop_plugin_observations(db, device=device)
            rows = list(
                db.scalars(
                    select(candidate).where(
                        candidate.account_id == account_id,
                        candidate.workstation_fingerprint == fingerprint,
                        candidate.agent_kind == "claude_code",
                    )
                )
            )
            mine = [r for r in rows if r.config_path_hash == device.user_ref]
            others = [r for r in rows if r.config_path_hash not in plugin_hashes]
            if reporting_device is not None and device.enrollment_os_user:
                others = [r for r in others if r.os_user == device.enrollment_os_user]
            if len(others) != 1:
                continue
            if len(mine) != 1:
                self._adopt_enrollment(db, device=device, candidate=others[0])
                continue
            old, held = mine[0], others[0]
            if rank.get(old.status, 0) > rank.get(held.status, 0):
                held.status = old.status
            held.managed_agent_id = held.managed_agent_id or old.managed_agent_id
            if old.first_seen_at and (
                held.first_seen_at is None or old.first_seen_at < held.first_seen_at
            ):
                held.first_seen_at = old.first_seen_at
            db.delete(old)
            db.flush()
            self._adopt_enrollment(db, device=device, candidate=held)
        db.flush()
        return bool(devices)

    def _adopt_enrollment(
        self,
        db: Session,
        *,
        device: models.ClaudeOrgDevice,
        candidate: models.DiscoveredAgentCandidate,
    ) -> None:
        """Credit a bootstrapped machine's Claude Code to its seat's owner.

        An earlier attended onboarding on the same machine may still hold the
        row; its owner would otherwise stay credited for a seat that now
        reports through the organization. A rejected seat takes nothing.

        Args:
            db: Active report transaction.
            device: The enrolled organization device on this fingerprint.
            candidate: The machine's single Claude Code row.
        """
        if device.identity_state == "rejected" or device.bootstrap_state != (
            "enrolled"
        ):
            return
        from preloop.models.crud.claude_org_seat import link_reported_agent

        link_reported_agent(db, device, candidate, replace_enrollment=True)

    def _move_candidates(
        self,
        db: Session,
        *,
        account_id: UUID,
        replaced: str,
        current: str,
        profile: tuple[str, str] | None = None,
    ) -> None:
        """Move candidates to ``current``, merging into a row that exists there."""
        candidate = models.DiscoveredAgentCandidate
        rank = {"new": 0, "ignored": 1, CANDIDATE_STATUS_ONBOARDED: 2}
        query = select(candidate).where(
            candidate.account_id == account_id,
            candidate.workstation_fingerprint == replaced,
        )
        if profile is not None:
            kind, config_hash = profile
            query = query.where(
                candidate.agent_kind == kind, candidate.config_path_hash == config_hash
            )
        for old in list(db.scalars(query)):
            held = db.scalar(
                select(candidate).where(
                    candidate.account_id == account_id,
                    candidate.workstation_fingerprint == current,
                    candidate.agent_kind == old.agent_kind,
                    candidate.config_path_hash == old.config_path_hash,
                )
            )
            if held is None:
                old.workstation_fingerprint = current
                db.flush()
                continue
            if rank.get(old.status, 0) > rank.get(held.status, 0):
                held.status = old.status
            held.managed_agent_id = held.managed_agent_id or old.managed_agent_id
            if old.first_seen_at and (
                held.first_seen_at is None or old.first_seen_at < held.first_seen_at
            ):
                held.first_seen_at = old.first_seen_at
            db.delete(old)
            db.flush()

    def _fold_expectations(
        self,
        db: Session,
        *,
        account_id: UUID,
        replaced: str,
        current: str,
        now: datetime,
    ) -> None:
        """Retire bundle expectations of ``replaced``; move manual ones."""
        expectation = models.ControlExpectation
        rows = list(
            db.scalars(
                select(expectation).where(
                    expectation.account_id == account_id,
                    expectation.workstation_fingerprint == replaced,
                    expectation.retired_at.is_(None),
                )
            )
        )
        for row in rows:
            clash = None
            if row.origin == "manual":
                clash = db.scalar(
                    select(expectation.id).where(
                        expectation.account_id == account_id,
                        expectation.origin == row.origin,
                        expectation.source_ref == row.source_ref,
                        expectation.workstation_fingerprint == current,
                        expectation.agent_kind == row.agent_kind,
                        expectation.config_path_hash == row.config_path_hash,
                        expectation.axis == row.axis,
                        expectation.policy_revision_hash == row.policy_revision_hash,
                    )
                )
            if row.origin == "manual" and clash is None:
                row.workstation_fingerprint = current
            else:
                row.retired_at = now
        db.flush()

    def _row(
        self, db: Session, *, account_id: UUID, fingerprint: str
    ) -> models.DiscoveryDevice | None:
        model = models.DiscoveryDevice
        return db.scalar(
            select(model).where(
                model.account_id == account_id,
                model.workstation_fingerprint == fingerprint,
            )
        )

    def reported_by(
        self, db: Session, *, account_id: UUID, fingerprint: str
    ) -> UUID | None:
        """The user whose credential sent the device's latest report.

        Args:
            db: Active session.
            account_id: Account to read.
            fingerprint: Device fingerprint.

        Returns:
            The reporting user's id, or None when unknown or not a person.
        """
        row = self._row(db, account_id=account_id, fingerprint=fingerprint)
        return row.reported_by_user_id if row is not None else None

    def record_report(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str,
        device: dict[str, Any] | None,
        cli_version: str | None,
        reported_by_user_id: UUID | None,
        reported_by_org_device_id: UUID | None = None,
        now: datetime | None = None,
    ) -> None:
        """Keep the latest machine details a report carried; caller commits.

        A report without a ``device`` block (older CLIs) only refreshes the
        CLI version and reporter, so known details are not erased.

        Args:
            db: Active session.
            account_id: Reporting account.
            fingerprint: Device fingerprint.
            device: The validated ``device`` block, or None.
            cli_version: CLI version from the report.
            reported_by_user_id: User whose credential sent it; None for
                runner reports.
            now: Report time; defaults to the current time.
        """
        if reported_by_user_id is not None:
            member = db.scalar(
                select(models.User.id).where(
                    models.User.id == reported_by_user_id,
                    models.User.account_id == account_id,
                )
            )
            reported_by_user_id = member
        row = self._row(db, account_id=account_id, fingerprint=fingerprint)
        if row is None:
            row = models.DiscoveryDevice(
                account_id=account_id, workstation_fingerprint=fingerprint
            )
            db.add(row)
        if device:
            for field, width in DEVICE_FIELD_LENGTHS.items():
                value = device.get(field)
                setattr(row, field, str(value)[:width] if value else None)
        if cli_version:
            row.cli_version = cli_version[:64]
        row.reported_by_org_device_id = reported_by_org_device_id
        if reported_by_user_id is not None or reported_by_org_device_id is not None:
            row.reported_by_user_id = reported_by_user_id
        row.reported_at = now or datetime.now(UTC)
        db.flush()

    def set_label(
        self,
        db: Session,
        *,
        account_id: UUID,
        fingerprint: str,
        label: str | None,
        user_id: UUID | None,
    ) -> tuple[str | None, str | None]:
        """Set or clear a device's admin label; the caller commits.

        Args:
            db: Active session.
            account_id: Account the device belongs to.
            fingerprint: Device fingerprint.
            label: New label; blank or None removes it.
            user_id: The admin making the change.

        Returns:
            The previous and the new label.
        """
        row = self._row(db, account_id=account_id, fingerprint=fingerprint)
        previous = row.label if row is not None else None
        clean = (label or "").strip()[:DEVICE_LABEL_MAX_LENGTH] or None
        if row is None:
            if clean is None:
                return previous, None
            row = models.DiscoveryDevice(
                account_id=account_id, workstation_fingerprint=fingerprint
            )
            db.add(row)
        row.label = clean
        row.label_updated_by_user_id = user_id
        db.flush()
        return previous, clean

    def _clear_reported(self, db: Session, *filters: Any) -> int:
        """Erase reported machine details; drop rows left with no label."""
        model = models.DiscoveryDevice
        # Delete first: the update clears the columns the filters may match.
        deleted = db.execute(delete(model).where(*filters, model.label.is_(None)))
        cleared = db.execute(
            update(model)
            .where(*filters)
            .values(
                **{field: None for field in REPORTED_FIELDS},
                cli_version=None,
                reported_by_user_id=None,
                reported_at=None,
            )
        )
        return sum(int(getattr(r, "rowcount", 0) or 0) for r in (deleted, cleared))

    def purge_all_expired(self, db: Session, *, now: datetime | None = None) -> int:
        """Erase machine details not reported within the discovery window.

        Runs in the always-on discovery sweeper with observations and
        candidates. An admin label is kept: it is the account's own name for
        the device, not data collected from it. The caller commits.

        Args:
            db: Active session.
            now: Current time; defaults to now.

        Returns:
            Device rows whose details were erased.
        """
        from preloop.models.crud.discovered_agent_candidate import (
            CANDIDATE_RETENTION_DAYS,
        )

        cutoff = (now or datetime.now(UTC)) - timedelta(days=CANDIDATE_RETENTION_DAYS)
        model = models.DiscoveryDevice
        return self._clear_reported(
            db, model.reported_at.is_not(None), model.reported_at < cutoff
        )

    def report_sources(self, db: Session, *, account_id: UUID) -> list[str]:
        """Name what sent the latest discovery report of each device.

        A report sent for a Claude organization device came from the Claude
        Code plugin; every other report came from the Preloop CLI (run by
        hand or by a runner).

        Args:
            db: Active session.
            account_id: Account to read.

        Returns:
            ``"cli"`` and/or ``"claude_code_plugin"``, sorted; empty when no
            device has reported.
        """
        record = models.DiscoveryDevice
        plugin = record.reported_by_org_device_id.is_not(None)
        sources: set[str] = set()
        for from_plugin in db.scalars(
            select(plugin)
            .where(record.account_id == account_id, record.reported_at.is_not(None))
            .distinct()
        ):
            sources.add("claude_code_plugin" if from_plugin else "cli")
        return sorted(sources)

    def clear_reported_for_account(self, db: Session, *, account_id: UUID) -> int:
        """Erase every reported machine detail of an account; caller commits.

        Used when the account turns inventory collection off: the hostname,
        OS user and serial number go at once instead of at the end of the
        retention window. Labels are kept.

        Args:
            db: Active session.
            account_id: Account whose details to erase.

        Returns:
            Device rows whose details were erased.
        """
        candidate = models.DiscoveredAgentCandidate
        db.execute(
            update(candidate)
            .where(candidate.account_id == account_id)
            .values(display_name=None, hostname=None, os_user=None)
        )
        device = models.ClaudeOrgDevice
        db.execute(
            update(device)
            .where(device.account_id == account_id)
            .values(enrollment_hostname=None, enrollment_os_user=None)
        )
        return self._clear_reported(db, models.DiscoveryDevice.account_id == account_id)

    def people(
        self, db: Session, *, account_id: UUID, user_ids: list[UUID]
    ) -> dict[UUID, dict[str, Any]]:
        """Display fields for account members, keyed by id.

        Args:
            db: Active session.
            account_id: Account the users must belong to.
            user_ids: Users to read.

        Returns:
            :func:`person_view` dicts for the users found in the account.
        """
        if not user_ids:
            return {}
        user = models.User
        return {
            u.id: person_view(u)
            for u in db.scalars(
                named_users([account_id]).where(
                    user.id.in_(set(user_ids)), user.account_id == account_id
                )
            )
        }


crud_discovery_device = CRUDDiscoveryDevice()
