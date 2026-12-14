"""Keep local review captures out of Git without excluding shipped imagery."""

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_review_capture_paths() -> None:
    """Check that ordinary adds are ignored and forced adds meet a failing hook."""
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hook = next(
        entry
        for repo in config["repos"]
        for entry in repo["hooks"]
        if entry["id"] == "forbid-review-media"
    )
    assert hook["language"] == "fail"
    pattern = re.compile(hook["files"])
    review = [
        "docs/pr-screenshots/123/after.png",
        "docs/pr-screenshots/123/before.txt",
        "runtime-plugins/docs/pr-screenshots/change/replay.webm",
        ".github/pr-assets/sample.mov",
        "frontend/docs/ux-round-2027-01-02/after/browse.webp",
        "docs/ux-review-2027-01-02/confirmation.gif",
        "frontend/docs/ux-study-2027-01-02/desktop/list.mp4",
        "docs/images/studies/2026-11-operator/before.png",
        "docs/assets/reviews/example/after.jpeg",
        "docs/assets/validation/provider-discovery-feedback/after.png",
        "docs/assets/screenshots/request-window/before.png",
        "frontend/docs/mobile-lists-2026-11-04/view.png",
        "frontend/docs/overview-side-stack-gap-2026-11-30/detail.png",
        "backend/tests/integration/screenshots/failure.png",
    ]
    shipped = [
        "docs/assets/screenshots/guide/sessions.png",
        "docs/assets/screenshots/sessions/live-session-after-desktop.png",
        "docs/assets/animations/slack/add-to-slack.mp4",
        "frontend/tests/visual/home.spec.ts-snapshots/desktop.png",
        "frontend/src/components/fixtures/recording-10s.webm",
        "frontend/public/images/feature1.jpg",
    ]
    for path in review:
        assert pattern.search(path), path
    for path in [*shipped, "docs/pr-screenshots/example/README.md"]:
        assert not pattern.search(path), path

    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin"],
        input="\n".join(review + shipped),
        cwd=ROOT,
        check=True,
        text=True,
        capture_output=True,
    )
    assert ignored.stdout.splitlines() == review
