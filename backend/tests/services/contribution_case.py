"""A scripted GitHub, a fake runner and one account for contribution tests.

No test reaches GitHub, a model or a provider. The answers have the shapes
GitHub documents for the device flow, issues, pull requests, Git data and
app installations. Every request is recorded with whether it carried a
person's authorisation.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import pytest

from preloop.api.endpoints import contribution, contribution_status
from preloop.models.crud import console_inbox, contribution as journal
from preloop.services import (
    contribution_app,
    contribution_github,
    contribution_publisher as public,
)
from preloop.services.contribution_adapters import (
    Access,
    Adapters,
    Inclusion,
    Running,
    Upstream,
)
from preloop.services.contribution_run import Resources
from preloop.services.contribution_status import Delivery
from tests.services.test_agent_injection import Fixture

BASE = "/api/v1/contribution"
LOGIN = "octo-person"
# What the person's open tab holds. Random in the console, fixed here.
SECRET = "k" * 43
WORDS = dict(
    title="Send weekly reports to Teams",
    description="Choose Teams.\r\nSend a weekly summary.",
)
FILE = "frontend/src/report.ts"
HEAD = "c" * 40
TREE = "d" * 40
API = "api.github.com"


@dataclass
class Call:
    """One request the server made."""

    method: str
    host: str
    path: str
    authorized: bool
    # Whether it carried the operator's read-only token, not a person's.
    reading: bool = False


class GitHub:
    """GitHub as far as a contribution needs it, with every call recorded."""

    def __init__(self) -> None:
        self.repository = public.REPOSITORY
        self.app_id = contribution_app.DEFAULT_APP_ID
        self.calls: list[Call] = []
        self.token = "ghu_" + "Zq7" * 12
        self.refresh = "ghr_" + "Xk3" * 25
        self.device = "device-" + "9f" * 20
        self.code = "WDJB-MJHT"
        self.entered = False
        self.answer: str | None = None
        self.used = False
        self.user = {"id": 4242, "login": LOGIN}
        # A read-only token the operator set for public data.
        self.read_token: str | None = None
        # GitHub's clock, which may differ from this server's.
        self.clock = timedelta(0)
        # GitHub brings a title to its own form before it stores it.
        self.trim_titles = False
        # Raised instead of an answer, to see what an error report holds.
        self.crash: set[str] = set()
        # Called on every request, with the whole way there still on the stack.
        self.probe: Any = None
        # Where the app is installed and what it can act on.
        self.on_destination = True
        self.fork: str | None = "octo-person/preloop"
        self.on_fork = True
        self.fork_has_commit = True
        self.other_app = False
        self.client_header: str | None = None
        self.source: dict[str, str] = {FILE: "export const total = 0\n"}
        self.issues: dict[int, dict[str, Any]] = {}
        self.pulls: dict[int, dict[str, Any]] = {}
        self.refs: dict[str, str] = {}
        self.commits: dict[str, dict[str, Any]] = {}
        self.trees: dict[str, dict[str, str]] = {}
        # Lose the answer to a write after it happened.
        self.lose: set[str] = set()
        # What GitHub stores instead of what was sent.
        self.store_body: str | None = None
        self.store_blob: str | None = None
        self.limited = False

    # -- helpers -------------------------------------------------------------

    def client(self) -> httpx.Client:
        """Return a connection that only this fake answers."""
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def device_codes(self) -> list[Call]:
        """List the times a code was asked for or answered."""
        return [call for call in self.calls if call.host == "github.com"]

    def writes(self) -> list[Call]:
        """List the requests that changed something on GitHub."""
        return [
            call
            for call in self.calls
            if call.method != "GET" and call.host == API and "/login/" not in call.path
        ]

    def _number(self) -> int:
        return 101 + len(self.issues) + len(self.pulls)

    def now(self) -> str:
        """Tell the time the way GitHub writes it, on GitHub's own clock."""
        return (datetime.now(UTC) + self.clock).strftime("%Y-%m-%dT%H:%M:%SZ")

    def touch(self, number: int, **changes: Any) -> None:
        """Change an issue or a pull request the way someone on GitHub would."""
        row = self.issues.get(number) or self.pulls[number]
        row.update(changes, updated_at=self.now())

    def reads(self) -> list[Call]:
        """List the reads of public data that carried no person's token."""
        return [
            call
            for call in self.calls
            if call.host == API and call.method == "GET" and not call.authorized
        ]

    @staticmethod
    def _json(status: int, data: Any, **headers: str) -> httpx.Response:
        return httpx.Response(status, json=data, headers=headers)

    def _repositories(self) -> list[dict[str, Any]]:
        if not self.fork or not self.on_fork:
            return []
        return [
            {
                "full_name": self.fork,
                "fork": True,
                "owner": {"id": self.user["id"], "login": self.user["login"]},
            }
        ]

    # -- routes --------------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request the way GitHub would."""
        if self.probe:
            self.probe()
        host, path = request.url.host, request.url.path
        token = request.headers.get("authorization", "")
        reading = bool(self.read_token) and token == "Bearer " + str(self.read_token)
        self.calls.append(
            Call(request.method, host, path, bool(token) and not reading, reading)
        )
        if any(mark in f"{request.method} {host}{path}" for mark in self.crash):
            raise RuntimeError("an unexpected failure inside the connection")
        if host == "github.com":
            return self._login(request, path)
        if host == "raw.githubusercontent.com":
            name = path.split("/", 4)[4]
            if name in self.source:
                return httpx.Response(200, text=self.source[name])
            return httpx.Response(404)
        assert host == API, host
        if token and not reading and token != "Bearer " + self.token:
            return self._json(401, {"message": "Bad credentials"})
        if (not token or reading) and self.limited:
            return self._json(403, {"message": "API rate limit exceeded"})
        body = json.loads(request.content) if request.content else {}
        return self._api(request, path, bool(token) and not reading, body)

    def _login(self, request: httpx.Request, path: str) -> httpx.Response:
        sent = parse_qs(request.content.decode())
        assert sent["client_id"] == [contribution_app.DEFAULT_CLIENT_ID]
        if path == "/login/device/code":
            return self._json(
                200,
                {
                    "device_code": self.device,
                    "user_code": self.code,
                    "verification_uri": "https://github.com/login/device",
                    "expires_in": 900,
                    "interval": 5,
                },
            )
        assert path == "/login/oauth/access_token"
        assert sent["device_code"] == [self.device]
        if self.answer:
            return self._json(200, {"error": self.answer})
        if not self.entered:
            return self._json(200, {"error": "authorization_pending"})
        if self.used:
            return self._json(200, {"error": "incorrect_device_code"})
        self.used = True
        # The six fields GitHub returns for an app with expiring user tokens.
        return self._json(
            200,
            {
                "access_token": self.token,
                "expires_in": 28800,
                "refresh_token": self.refresh,
                "refresh_token_expires_in": 15724800,
                "scope": "",
                "token_type": "bearer",
            },
        )

    def _api(
        self, request: httpx.Request, path: str, signed: bool, body: dict[str, Any]
    ) -> httpx.Response:
        method = request.method
        target = f"/repos/{self.repository}"
        fork = f"/repos/{self.fork}"
        if path == "/user":
            headers = (
                {"x-oauth-client-id": self.client_header} if self.client_header else {}
            )
            return self._json(200, dict(self.user), **headers)
        if path == "/user/installations":
            rows = []
            if self.fork and self.on_fork:
                rows.append({"id": 7, "app_id": self.app_id})
            if self.other_app:
                rows.append({"id": 8, "app_id": 1})
            return self._json(200, {"total_count": len(rows), "installations": rows})
        if path.startswith("/user/installations/"):
            rows = self._repositories()
            return self._json(200, {"total_count": len(rows), "repositories": rows})
        if path == target and method == "GET":
            return self._json(
                200,
                {"full_name": self.repository, "fork": False, "default_branch": "main"},
            )
        if path == f"{target}/commits/HEAD":
            return self._json(200, {"sha": HEAD})
        if self.fork and path == fork and method == "GET":
            return self._json(
                200,
                {
                    "full_name": self.fork,
                    "fork": True,
                    "parent": {"full_name": self.repository},
                },
            )
        if path.startswith(target + "/issues"):
            return self._issues(request, path, signed, body)
        if path.startswith(target + "/pulls"):
            return self._pulls(request, path, signed, body)
        if self.fork and path.startswith(fork + "/git/"):
            return self._git(method, path[len(fork) + 5 :], signed, body)
        return self._json(404, {"message": "Not Found"})

    def _lost(self, key: str) -> None:
        if key in self.lose:
            self.lose.discard(key)
            raise httpx.ReadTimeout("lost")

    def _issues(
        self, request: httpx.Request, path: str, signed: bool, body: dict[str, Any]
    ) -> httpx.Response:
        if request.method == "POST":
            if not signed or not self.on_destination:
                return self._json(
                    403, {"message": "Resource not accessible by integration"}
                )
            number = self._number()
            self.issues[number] = {
                "number": number,
                "created_at": self.now(),
                "updated_at": self.now(),
                "title": " ".join(body["title"].split())
                if self.trim_titles
                else body["title"],
                "body": self.store_body
                if self.store_body is not None
                else body["body"],
                "state": "open",
                "state_reason": None,
                "user": dict(self.user),
                "performed_via_github_app": {
                    "id": self.app_id,
                    "slug": contribution_app.DEFAULT_APP_SLUG,
                },
            }
            self._lost("issue")
            return self._json(201, self.issues[number])
        tail = path.rsplit("/", 1)[1]
        if tail.isdigit():
            if signed:
                self._lost("issue_read")
            found = self.issues.get(int(tail))
            return self._json(200, found) if found else self._json(404, {})
        # GitHub lists issues and pull requests together here.
        creator = request.url.params.get("creator")
        since = request.url.params.get("since") or ""
        rows = [
            *self.issues.values(),
            *({**row, "pull_request": {}} for row in self.pulls.values()),
        ]
        return self._json(
            200,
            [
                row
                for row in rows
                if (not creator or row["user"]["login"] == creator)
                and row["updated_at"] >= since
            ],
        )

    def _pulls(
        self, request: httpx.Request, path: str, signed: bool, body: dict[str, Any]
    ) -> httpx.Response:
        if request.method == "POST":
            if not signed or not self.on_destination:
                return self._json(
                    403, {"message": "Resource not accessible by integration"}
                )
            branch = body["head"].split(":")[1]
            if any(row["head"]["ref"] == branch for row in self.pulls.values()):
                return self._json(422, {"message": "A pull request already exists"})
            number = self._number()
            self.pulls[number] = {
                "number": number,
                "created_at": self.now(),
                "updated_at": self.now(),
                "title": body["title"],
                "body": self.store_body
                if self.store_body is not None
                else body["body"],
                "state": "open",
                "merged_at": None,
                "merge_commit_sha": None,
                "user": dict(self.user),
                "head": {
                    "ref": branch,
                    "sha": self.refs[branch],
                    "repo": {"full_name": self.fork, "owner": dict(self.user)},
                },
                "base": {"ref": body["base"], "repo": {"full_name": self.repository}},
            }
            self._lost("pull")
            return self._json(201, self.pulls[number])
        parts = path.split("/pulls")[1].strip("/").split("/")
        if parts == [""]:
            head = request.url.params.get("head", "")
            return self._json(
                200,
                [
                    row
                    for row in self.pulls.values()
                    if f"{row['user']['login']}:{row['head']['ref']}" == head
                ],
            )
        found = self.pulls.get(int(parts[0]))
        if not found:
            return self._json(404, {})
        if signed:
            self._lost("pull_read")
        if parts[1:] == ["files"]:
            # Only the files that differ from the starting commit, as GitHub
            # lists them.
            tree = self.trees[self.commits[found["head"]["sha"]]["tree"]["sha"]]
            return self._json(
                200,
                [
                    {"filename": name, "sha": self.store_blob or sha}
                    for name, sha in tree.items()
                    if name not in self.source
                    or public.blob_id(self.source[name]) != sha
                ],
            )
        return self._json(200, found)

    def _git(
        self, method: str, path: str, signed: bool, body: dict[str, Any]
    ) -> httpx.Response:
        if method != "GET" and (not signed or not self.on_fork):
            return self._json(
                403, {"message": "Resource not accessible by integration"}
            )
        if path.startswith("commits/") and method == "GET":
            sha = path.split("/")[1]
            if sha == HEAD:
                if not self.fork_has_commit:
                    return self._json(404, {"message": "Not Found"})
                return self._json(
                    200, {"sha": HEAD, "tree": {"sha": TREE}, "parents": []}
                )
            found = self.commits.get(sha)
            return self._json(200, found) if found else self._json(404, {})
        if path == "trees":
            assert body["base_tree"] == TREE
            files = {
                item["path"]: public.blob_id(item["content"]) for item in body["tree"]
            }
            same = all(
                self.source.get(item["path"]) == item["content"]
                for item in body["tree"]
            )
            sha = (
                TREE
                if same
                else hashlib.sha1(  # noqa: S324
                    json.dumps(files, sort_keys=True).encode(), usedforsecurity=False
                ).hexdigest()
            )
            self.trees[sha] = files
            return self._json(201, {"sha": sha})
        if path == "commits":
            assert "author" not in body and "committer" not in body
            sha = hashlib.sha1(  # noqa: S324
                (body["tree"] + body["message"]).encode(), usedforsecurity=False
            ).hexdigest()
            self.commits[sha] = {
                "sha": sha,
                "tree": {"sha": body["tree"]},
                "parents": [{"sha": parent} for parent in body["parents"]],
            }
            return self._json(201, {"sha": sha})
        if path.startswith("ref/heads/"):
            sha = self.refs.get(path[len("ref/heads/") :])
            return (
                self._json(200, {"object": {"sha": sha}})
                if sha
                else self._json(404, {})
            )
        if path == "refs":
            branch = body["ref"].removeprefix("refs/heads/")
            if branch in self.refs:
                return self._json(422, {"message": "Reference already exists"})
            self.refs[branch] = body["sha"]
            return self._json(201, {"ref": body["ref"]})
        return self._json(404, {})


class Worker:
    """Receive only a frozen request in the fake public workspace."""

    def __init__(self) -> None:
        self.jobs: list[public.PublicRequest] = []
        self.started: list[dict[str, Any]] = []
        self.timeout = False
        self.isolation = public.Isolation(inputs=public.INPUTS)
        self.result = public.RunReceipt(
            "", "ready", ((FILE, "export const total = 1\n"),), True
        )

    def start(
        self,
        request: public.PublicRequest,
        *,
        ceiling: Decimal,
        egress: tuple[str, ...],
    ) -> public.RunReceipt:
        """Simulate a lost response after the first start."""
        self.jobs.append(request)
        self.started.append({"ceiling": ceiling, "egress": egress})
        if self.timeout:
            raise TimeoutError
        return self.lookup(request.key)

    def lookup(self, key: str) -> public.RunReceipt:
        """Read an existing job without restarting it."""
        job = next(job for job in self.jobs if job.key == key)
        return replace(
            self.result, key=key, commit=job.commit, isolation=self.isolation
        )


class Case:
    """Real handlers and PostgreSQL, a fake runner and a scripted GitHub."""

    def __init__(self, fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fx = fx
        self.client = fx.client
        self.github = GitHub()
        monkeypatch.setenv(contribution_app.SWITCH, "true")
        monkeypatch.setattr(contribution_app, "client", self.github.client)
        monkeypatch.setattr(contribution_github, "_quiet_until", 0.0)
        monkeypatch.setattr(contribution_github, "_listing", None)
        monkeypatch.setattr(contribution_github, "_read_token_refused", False)
        monkeypatch.delenv(contribution_app.READ_TOKEN, raising=False)
        self.monkeypatch = monkeypatch
        assert fx.save(publish=True).status_code == 200
        self.thread = fx.start()
        # The key this person's open tab holds. Another tab has another one.
        self.secret: str | None = SECRET
        self.worker = Worker()
        self.reserved: list[tuple[UUID, Decimal]] = []
        self.settled: list[tuple[UUID, Decimal | None, bool]] = []
        self.room = True
        self.resources = Resources(
            runner=self.worker,
            where="Local runner",
            budget_allowed=True,
            egress=("models.example",),
            reserve=self._reserve,
            settle=lambda key, cost, started: self.settled.append((key, cost, started)),
        )
        self.journal: dict[str, Upstream] = {}
        self.reads: list[str] = []
        self.release: Inclusion | None = None
        self.generation = 0
        self.running: Running | None = None
        self.access: Access | None = None
        self.signing_key = uuid4().bytes + uuid4().bytes
        self.host = Adapters(
            funding=lambda *_: self.resources,
            release=lambda *_: self.release,
            running=lambda _: self.running,
            access=lambda *_: self.access,
            receipt_key=self.signing_key,
        )
        fx.app.state.contribution_adapters = self.host
        for router in (contribution.router, contribution_status.router):
            fx.app.include_router(router, prefix="/api/v1")

    def _reserve(self, user: Any, key: UUID, amount: Decimal) -> bool:
        if self.room:
            self.reserved.append((key, amount))
        return self.room

    # -- the person's steps --------------------------------------------------

    def draft(self, **kwargs: Any) -> dict[str, Any]:
        """Review with synthetic private conversation context."""
        if kwargs.get("via") == "person" or kwargs.get("kind") == "pull":
            kwargs.setdefault("login", LOGIN)
        result = self.client.post(
            BASE + "/drafts",
            json=dict(WORDS, conversation_id=str(self.thread.id), **kwargs),
        )
        assert result.status_code == 200, result.text
        return dict(result.json())

    def edit(self, draft: dict[str, Any], **words: Any) -> dict[str, Any]:
        """Change the reviewed words, which makes a new revision."""
        result = self.client.put(
            BASE + "/drafts/" + draft["id"],
            json=dict(
                dict(
                    WORDS,
                    kind=draft["kind"],
                    via=draft["path"],
                    login=draft.get("publish_as"),
                ),
                revision=draft["revision"],
                **words,
            ),
        )
        assert result.status_code == 200, result.text
        return dict(result.json())

    def confirm(self, draft: dict[str, Any], status: int = 200) -> dict[str, Any]:
        """Use the returned revision and no caller-provided fields."""
        result = self.client.post(
            BASE + "/drafts/" + draft["id"] + "/confirm",
            json={"revision": draft["revision"]},
            headers=self.key(),
        )
        assert result.status_code == status, result.text
        return dict(result.json())

    def key(self) -> dict[str, str]:
        """Send what only this person's open tab holds."""
        return {"X-Contribution-Secret": self.secret} if self.secret else {}

    def read(self, draft: dict[str, Any]) -> dict[str, Any]:
        """Read the proposal as its owner."""
        result = self.client.get(BASE + "/" + draft["id"])
        assert result.status_code == 200, result.text
        return dict(result.json())

    def row(self, draft: dict[str, Any]) -> Any:
        """Read the stored row."""
        row = journal.get(self.fx.db, UUID(draft["id"]), self.fx.user)
        assert row
        return row

    def due(self, draft: dict[str, Any]) -> None:
        """Let the wait between two questions to GitHub pass."""
        row = self.row(draft)
        waiting = row.result.get("grant")
        if waiting:
            past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            row.result = {**row.result, "grant": {**waiting, "next_at": past}}
            journal.save(self.fx.db, row)
            self.fx.db.commit()

    def check(self, draft: dict[str, Any], status: int = 200) -> dict[str, Any]:
        """Run the owner-initiated check, as the console does while it waits."""
        self.due(draft)
        response = self.client.post(
            BASE + "/" + draft["id"] + "/check", headers=self.key()
        )
        assert response.status_code == status, response.text
        return dict(response.json())

    def later(self, view: dict[str, Any]) -> dict[str, Any]:
        """Check again once the last public read is old enough to repeat."""
        self.monkeypatch.setattr(contribution_github, "_quiet_until", 0.0)
        # A listing of what changed is too old by then to answer.
        self.monkeypatch.setattr(contribution_github, "_listing", None)
        row = self.row(view)
        old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        row.result = {
            **row.result,
            **{
                key: old
                for key in ("observed_at", "published_at")
                if row.result.get(key)
            },
        }
        journal.save(self.fx.db, row)
        self.fx.db.commit()
        return self.check(view)

    def enter_code(self, draft: dict[str, Any]) -> dict[str, Any]:
        """The person enters the code on GitHub. The next check publishes."""
        self.github.entered = True
        self.github.used = False
        return self.check(draft)

    def published(self, kind: str = "pull", **words: Any) -> dict[str, Any]:
        """Go from a draft to what is public, with every approval given."""
        draft = self.draft(kind=kind, via="person", **words)
        shown = self.confirm(draft)
        if kind == "pull":
            assert shown["status"] == "change_ready", shown
            shown = self.confirm(shown)
        assert shown["status"] == "authorizing", shown
        return self.enter_code(shown)

    # -- an operator's own journal and release evidence ----------------------

    def follow(self, view: dict[str, Any]) -> None:
        """Install a local journal that starts from what was just published."""
        row = self.row(view)
        key = row.review["key"]
        result = row.result
        request = public.PublicRequest(
            key,
            row.review["kind"],
            row.review["title"],
            row.review["body"],
            row.review["repository"],
            result.get("commit"),
        )
        pull = request.kind == "pull"
        self.journal[key] = Upstream(
            opened=public.Opened(
                request,
                result["number"],
                result.get("fork"),
                request.branch,
                result.get("head"),
                result.get("head"),
                result.get("files_digest"),
            ),
            sequence=result["forge_sequence"],
            state="opened",
            change=result["number"] if pull else None,
        )
        self.last = key
        host = replace(self.host, forge=self._lookup)
        self.host = host
        self.fx.app.state.contribution_adapters = host

    def _lookup(self, request: public.PublicRequest, facts: Any) -> Upstream | None:
        self.reads.append(request.key)
        return self.journal.get(request.key)

    def upstream(self, state: str = "merged", change: int | None = 101) -> None:
        """Advance the local journal independently of any signal."""
        previous = self.journal[self.last]
        post = previous.opened
        self.journal[self.last] = Upstream.model_validate(
            dict(
                opened=post,
                sequence=previous.sequence + 1,
                state=state,
                change=change,
                linked_issue=post.number
                if post.request.kind == "issue" and change
                else None,
                merge_sha="b" * 40 if state == "merged" else None,
                merged_at=datetime.now(UTC) if state == "merged" else None,
            )
        )

    def ship(self, version: str = "v1.0.0") -> None:
        """Record a private synthetic release index entry for the merged commit."""
        self.release = Inclusion(
            repository=public.REPOSITORY,
            change=101,
            merge_sha="b" * 40,
            version=version,
            artifact="c" * 64,
            capability="weekly",
            released_at=datetime.now(UTC),
        )

    def deploy(
        self, *, enabled: bool = True, rollback: bool = False, local: bool = False
    ) -> None:
        """Record deployment and membership-level access as separate observations."""
        assert self.release
        self.generation += 1
        self.running = Running(
            account_id=self.fx.user.account_id,
            mode="self-hosted" if local else "cloud",
            generation=self.generation,
            version=self.release.version,
            artifact=self.release.artifact,
            observed_at=datetime.now(UTC),
            rolled_back=rollback,
        )
        self.access = Access(
            account_id=self.fx.user.account_id,
            user_id=self.fx.user.id,
            artifact=self.release.artifact,
            generation=self.running.generation,
            capability=self.release.capability,
            enabled=enabled,
            observed_at=datetime.now(UTC),
        )

    def observe(
        self, draft: dict[str, Any], sequence: int, code: int = 200, **facts: Any
    ) -> dict[str, Any]:
        """Sign a cumulative snapshot with an isolated reconciler key."""
        import hmac

        event = Delivery.model_validate(
            dict(
                dict(
                    request_id=draft["id"],
                    revision=draft["revision"],
                    sequence=sequence,
                    number=101,
                    change=101,
                    state="merged",
                ),
                **facts,
            )
        )
        signature = hmac.new(
            self.signing_key,
            b"contribution.v1\0" + event.model_dump_json().encode(),
            hashlib.sha256,
        ).hexdigest()
        result = self.client.post(
            BASE + "/receipts",
            json=event.model_dump(mode="json"),
            headers={"signature": signature},
        )
        assert result.status_code == code, result.text
        return dict(self.client.get(BASE + "/" + draft["id"]).json())

    def inbox(self) -> list[str]:
        """Check the same scoped source the console reads."""
        access = console_inbox.InboxAccess(view_sessions=True, view_flows=True)
        rows, _ = console_inbox.read_page(
            self.fx.db, self.fx.user, access, kind="assignments"
        )
        return [
            r["detail"] for r in rows if r["evidence"].get("source") == "contribution"
        ]
