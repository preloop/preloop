"""Linking an interactive session to the pull request of its pushed branch."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from preloop.services.fleet_work_refs import (
    PushedRef,
    classify_push,
)

REMOTE = "bitbucket.org/Example-Team/storefront"
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.mark.parametrize(
    ("command", "current", "branch"),
    [
        ("git push -u origin feature/APP-12-cart", None, "feature/APP-12-cart"),
        ("git push", "feature/APP-12-cart", "feature/APP-12-cart"),
        ("git push origin HEAD 2>&1 | tail -5", "fix/total", "fix/total"),
        ("git push origin HEAD:refs/heads/fix/total", "tmp", "fix/total"),
        ("git push --force-with-lease origin +fix/total", None, "fix/total"),
        ('git add -A && git commit -m "push it" && git push', "fix/total", "fix/total"),
        ("git checkout -b fix/total && git push -u origin HEAD", "main", "fix/total"),
        ("GIT_TRACE=1 git -c push.default=current push", "fix/total", "fix/total"),
        ("git push origin $(git branch --show-current)", "fix/total", "fix/total"),
        # Another checkout: only a branch the command names is trusted.
        ("git -C ../other push", "fix/total", None),
        ("cd ../other && git push origin fix/total", "other", "fix/total"),
        ("git push origin main", None, None),
        ("git push", None, None),
        ("git push upstream fix/total", None, None),
        ("git push origin --delete fix/total", None, None),
        ("git push origin :fix/total", None, None),
        ("git push --tags", "fix/total", None),
        ("git push --dry-run", "fix/total", None),
        ("git push origin refs/tags/v1.2.0", None, None),
        ("git stash push", "fix/total", None),
        ("npm run push-git", "fix/total", None),
    ],
)
def test_classify_push(command: str, current: str | None, branch: str | None) -> None:
    """Only a real branch push to the work tree's own remote is read."""
    found = classify_push(command, remote=REMOTE, current_branch=current)
    expected = PushedRef("bitbucket.org", "example-team/storefront", branch or "")
    assert found == (expected if branch else None)
