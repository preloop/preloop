"""Read-only Jira Cloud and Bitbucket Cloud completion authority."""

import asyncio
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from preloop.schemas.issue_lifecycle import Criterion, CriterionEvidence
from preloop.services.issue_lifecycle_provider import (
    EVIDENCE_TIMEOUT_SECONDS,
    IssueSnapshot,
    MergeLink,
)
from preloop.sync.exceptions import TrackerError
from preloop.sync.trackers.bitbucket import BitbucketTracker
from preloop.sync.trackers.jira import JiraTracker

_PR = re.compile(
    r"https://bitbucket\.org/([\w.-]+/[\w.-]+)/pull-requests/([1-9][0-9]{0,17})/?",
    re.ASCII,
)
_CHECK_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,74}")
_TRANSPORT_ERRORS = (TrackerError, httpx.HTTPError, TimeoutError)
_READ_ERRORS = (
    *_TRANSPORT_ERRORS,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
)


@dataclass(frozen=True)
class JiraBitbucketAudit:
    """A single account-scoped, synced Jira issue and bound repository."""

    jira: JiraTracker
    code: BitbucketTracker
    key: str
    external_id: str
    project_key: str
    project_id: str
    repository: str
    repository_id: UUID
    bound_project_id: str

    @staticmethod
    def supports(criterion: Criterion) -> bool:
        """Accept only criteria that this merge-time provider can prove."""
        prefix, separator, key = criterion.verification.partition(":")
        return (
            not criterion.deployment_required
            and prefix == "check"
            and separator == ":"
            and _CHECK_KEY.fullmatch(key) is not None
        )

    def matches(
        self, data: dict[str, Any], current: IssueSnapshot, merge: MergeLink
    ) -> bool:
        """Reject reuse after a scope, link, binding or repository change."""
        return (
            current.state == "closed"
            and current.revision == data["issue_revision"]
            and data.get("issue_key") == self.key
            and data.get("bound_project_id") == self.bound_project_id
            and data.get("repository_uuid") == str(self.repository_id)
            and data["merge_sha"] == merge.sha
            and data["merges"][0]["url"] == merge.url
        )

    async def verify_criteria(
        self,
        data: dict[str, Any],
        current: IssueSnapshot,
        criteria: dict[str, Criterion],
        evidence: dict[str, CriterionEvidence],
    ) -> dict[str, Any]:
        """Require both a still-authoritative merge and dedicated runtime proof."""
        links = await self.merged_links(self.key)
        valid = len(links) == 1 and self.matches(data, current, links[0])
        queued = data["runtime_evidence"]

        def successes(bundle: dict[str, Any]) -> set[str]:
            return {
                check["id"]
                for check in bundle["checks"]
                if check["conclusion"] == "SUCCESSFUL"
            }

        supplied = successes(queued)
        needs_recheck = valid and any(
            item.verdict == "complete"
            and criteria[key].verification in supplied
            and criteria[key].verification in item.runtime
            for key, item in evidence.items()
        )
        latest = (
            await self.check_evidence(data["merge_sha"], strict=True)
            if needs_recheck
            else None
        )
        successful = supplied & successes(latest) if latest else set()
        for key, item in evidence.items():
            expected = criteria[key].verification
            if not valid:
                item.verdict = "unknown"
                item.reason = "Could not revalidate the closed issue and merged PR."
            elif item.verdict == "complete" and (
                expected not in successful
                or expected not in item.runtime
                or not any(obs.strip() for obs in item.observations)
            ):
                item.verdict = "unknown"
                item.reason = "Missing successful acceptance check or observation."
        return {**queued, "completion": latest}

    async def issue(self, number: int | str) -> IssueSnapshot:
        """Reject moved, recycled or cross-project Jira keys."""
        if (
            number != self.key
            or not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", self.key)
            or not self.external_id.isdecimal()
        ):
            raise ValueError("invalid_jira_issue_key")
        try:
            raw = await self.jira._make_request(
                "GET", f"issue/{self.key}", api_version="3"
            )
            fields = raw["fields"]
            if (
                raw["key"] != self.key
                or str(raw["id"]) != self.external_id
                or fields["project"]["key"] != self.project_key
                or str(fields["project"]["id"]) != self.project_id
                or self.key.split("-")[0] != self.project_key
            ):
                raise ValueError("jira_identity_changed")
            done = fields["status"]["statusCategory"]["key"] == "done"
            return IssueSnapshot(
                self.key,
                fields["summary"],
                self.jira._adf_to_plain_text(fields.get("description")),
                "closed" if done else "open",
                f"{self.jira.jira_url}/browse/{self.key}",
                (),
            )
        except _READ_ERRORS as exc:
            raise ValueError("jira_issue_unavailable") from exc

    async def merged_links(self, number: int | str) -> list[MergeLink]:
        """Follow only a unique structured link, never a webhook or text match."""
        if number != self.key or not self.external_id.isdecimal():
            return []
        try:
            links = await self.jira._make_request(
                "GET", f"issue/{self.external_id}/remotelink", api_version="3"
            )
            if not isinstance(links, list):
                return []
            urls = {link["object"]["url"].rstrip("/") for link in links}
            candidates = [url for url in urls if "/pull-requests/" in url]
            if len(candidates) != 1:
                return []
            url = candidates[0]
            match = _PR.fullmatch(url)
            if not match or match[1] != self.repository:
                return []
            pr_id = int(match[2])
            pr = await self.code.get_pull_request(pr_id, self.repository)
            destination = pr["destination"]["repository"]
            sha = pr["merge_commit"]["hash"]
            if (
                pr["id"] != pr_id
                or pr["state"] != "MERGED"
                or destination["full_name"] != self.repository
                or UUID(destination["uuid"]) != self.repository_id
                or not re.fullmatch("[0-9a-f]{40}", sha)
                or sha == "0" * 40
            ):
                return []
            return [MergeLink(pr_id, sha, url)]
        except _TRANSPORT_ERRORS as exc:
            raise ValueError("merge_authority_unavailable") from exc
        except _READ_ERRORS:
            return []

    async def check_evidence(self, sha: str, *, strict: bool = False) -> dict[str, Any]:
        """Bound queue waits, but leave interrupted final verification retryable."""
        bundle: dict[str, Any] = {
            "provider": "bitbucket",
            "repository": self.repository,
            "repository_uuid": str(self.repository_id),
            "revision": sha,
            "checks": [],
            "artifacts": [],
            "previews": [],
            "unavailable": [],
        }
        try:
            async with asyncio.timeout(EVIDENCE_TIMEOUT_SECONDS):
                statuses = await self.code.get_readiness_statuses(sha, self.repository)
            checks = {}
            for status in statuses:
                key = status["key"]
                state = status["state"]
                if (
                    not _CHECK_KEY.fullmatch(key)
                    or key in checks
                    or status.get("commit", {}).get("hash", sha) != sha
                ):
                    raise ValueError("invalid_commit_status")
                terminal = state in {"SUCCESSFUL", "FAILED", "STOPPED"}
                checks[key] = {
                    "id": f"check:{key}",
                    "name": key,
                    "status": "completed" if terminal else "pending",
                    "conclusion": state if terminal else None,
                }
            bundle["checks"] = list(checks.values())
        except _READ_ERRORS as exc:
            if strict and isinstance(exc, _TRANSPORT_ERRORS):
                raise ValueError("merge_evidence_unavailable") from exc
            bundle["unavailable"].append(
                {"source": "checks", "reason": "Bitbucket commit statuses unavailable"}
            )
        return bundle
