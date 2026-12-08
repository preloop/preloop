"""Guards for the release workflow: Windows signing, publication and rehearsal.

The release may publish unsigned Windows binaries only while the repository
variable ``SIGNPATH_SIGNING_REQUIRED`` is not ``true``. These tests pin the
workflow wiring: the check step reads the variable and the missing-credential
branch can fail the release, so signing cannot silently regress once it is
required.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
IMAGE_JOBS = ("build-backend", "build-frontend")


def _signpath_check_step() -> Dict:
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text())
    for job in workflow["jobs"].values():
        for step in job.get("steps") or []:
            if step.get("id") == "signpath-check":
                return step
    raise AssertionError("release.yml has no signpath-check step")


def test_signing_required_variable_is_wired() -> None:
    """The check step reads SIGNPATH_SIGNING_REQUIRED from repo variables."""
    step = _signpath_check_step()
    assert step["env"]["REQUIRED"] == "${{ vars.SIGNPATH_SIGNING_REQUIRED }}"


def test_missing_credentials_fail_when_signing_is_required() -> None:
    """The required-but-unconfigured branch exits nonzero, failing release."""
    step = _signpath_check_step()
    script = step["run"]
    required_branch = script.split('[ "$required" = "true" ]', 1)
    assert len(required_branch) == 2, "no required branch in signpath-check"
    assert "exit 1" in required_branch[1].split("else", 1)[0]


def test_signing_required_value_is_case_normalized() -> None:
    """TRUE/True/1 count as required; the check lowercases before matching."""
    script = _signpath_check_step()["run"]
    assert "tr '[:upper:]' '[:lower:]'" in script
    assert '[ "$required" = "1" ]' in script


def test_optional_mode_still_publishes_unsigned() -> None:
    """Without the variable, the step keeps the enabled=false fallback."""
    step = _signpath_check_step()
    assert "enabled=false" in step["run"]


def _workflow() -> Dict[str, Any]:
    loaded = yaml.safe_load(RELEASE_WORKFLOW.read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_release_pins_installers_before_checksumming_and_attesting() -> None:
    """Version-query downloads must install the selected rc, not latest stable."""
    steps = _workflow()["jobs"]["create-release"]["steps"]
    prepare = next(
        step for step in steps if step.get("name") == "Prepare release assets"
    )
    script = prepare["run"]
    pin = 'scripts/release_assets.py installers release-assets --version "${GITHUB_REF_NAME#v}"'
    assert pin in script
    assert script.index(pin) < script.index("scripts/release_assets.py checksum")
    attest = next(
        step
        for step in steps
        if step.get("name") == "Attest build provenance for release assets"
    )
    assert steps.index(prepare) < steps.index(attest)


def _trigger(workflow: Dict[str, Any]) -> Dict[str, Any]:
    """Return the ``on:`` mapping.

    PyYAML 1.1 reads a bare ``on`` key as boolean ``True``.
    """
    trigger = workflow.get("on", workflow.get(True))
    assert isinstance(trigger, dict)
    return trigger


REHEARSAL_EVENTS = (
    "(github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch')"
)
NOT_REHEARSAL = "env.REHEARSAL != 'true'"
PUBLISHING_ACTIONS = (
    "docker/login-action",
    "actions/attest-build-provenance",
    "peter-evans/dockerhub-description",
)


def test_images_publish_only_on_version_tags() -> None:
    """GHCR and Docker Hub move only for a ``v*`` tag, never main or a rehearsal.

    A tag push publishes, and a release published from that tag does too.
    Pull requests that touch the release pipeline and manual runs are
    rehearsals: ``REHEARSAL`` is true for exactly those events, and every
    login, push, attestation and Docker Hub step is skipped for them.
    ``latest`` is a stable tag only: a pre-release suffix (a hyphen in the
    tag name) does not move it. Version tags come from the semver patterns,
    not from the branch name.
    """
    workflow = _workflow()
    trigger = _trigger(workflow)
    assert trigger["push"]["branches"] == ["main"]
    assert trigger["push"]["tags"] == ["v*"]
    assert trigger["release"]["types"] == ["published"]
    assert set(trigger["workflow_dispatch"]["inputs"]) == {"rehearsal_tag"}
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["env"]["REHEARSAL"] == "${{ " + REHEARSAL_EVENTS + " }}"

    tag_or_rehearsal = "startsWith(github.ref, 'refs/tags/v') || " + REHEARSAL_EVENTS
    # The backend image waits for cli-manifest. A failed manifest stops a
    # release; a rehearsal renders nothing and the image is still built.
    backend_if = (
        "${{ !cancelled() && needs.cli-manifest.result == 'success'\n"
        "    && (startsWith(github.ref, 'refs/tags/v') || "
        "github.event_name == 'pull_request'\n"
        "        || github.event_name == 'workflow_dispatch') }}"
    )
    for job_id in IMAGE_JOBS:
        job = workflow["jobs"][job_id]
        expected = backend_if if job_id == "build-backend" else tag_or_rehearsal
        assert job["if"] == expected, job_id
        assert job["permissions"] == {
            "contents": "read",
            "packages": "write",
            "id-token": "write",
            "attestations": "write",
        }, job_id
        login = next(
            step for step in job["steps"] if step.get("name") == "Log in to Docker Hub"
        )
        assert login["if"] == NOT_REHEARSAL + " && vars.PUSH_TO_DOCKERHUB == 'true'"
        meta = next(
            step for step in job["steps"] if step.get("name") == "Extract metadata"
        )
        tags = meta["with"]["tags"]
        assert "type=semver,pattern={{version}}" in tags
        assert "type=semver,pattern={{major}}.{{minor}}" in tags
        assert (
            "type=raw,value=latest,enable=${{ !contains(github.ref_name, '-') }}"
            in tags
        )
        assert "type=ref,event=branch" not in tags
        assert "type=ref,event=pr" not in tags
        assert "enable={{is_default_branch}}" not in tags
        push = next(
            step for step in job["steps"] if step.get("name") == "Build and push"
        )
        assert push["with"]["push"] is True
        for step in job["steps"]:
            publishes = step.get("with", {}).get("push") is True or any(
                action in step.get("uses", "") for action in PUBLISHING_ACTIONS
            )
            if publishes:
                assert step["if"].startswith(NOT_REHEARSAL), (job_id, step)
        rehearsal = next(
            step
            for step in job["steps"]
            if step.get("name") == "Build rehearsal image without pushing"
        )
        assert rehearsal["if"] == "env.REHEARSAL == 'true'"
        assert rehearsal["with"]["push"] is False
        assert rehearsal["with"]["outputs"].startswith("type=oci,dest=")
        assert "cache-to" not in rehearsal["with"]
        assert rehearsal["with"]["sbom"] == push["with"]["sbom"]
        assert rehearsal["with"]["platforms"] == push["with"]["platforms"]


def test_other_publishing_jobs_never_run_on_rehearsals() -> None:
    """Only the image, SBOM and audit jobs run for a PR or a manual run.

    cli-manifest (#2867) also starts on a rehearsal because build-backend
    needs it, but every step is gated on RENDER, which is true only for a
    tag that is not a manual run: on a rehearsal it downloads, renders and
    uploads nothing (test_cli_manifest_job_is_inert_on_rehearsals).
    """
    jobs = _workflow()["jobs"]
    for job_id, job in jobs.items():
        if job_id in (*IMAGE_JOBS, "release-audit", "sbom", "cli-manifest"):
            continue
        condition = job["if"]
        assert "startsWith(github.ref, 'refs/tags/v')" in condition, job_id
        assert (
            "github.event_name != 'workflow_dispatch'" in condition
            or "github.event_name == 'push'" in condition
        ), job_id
    attest = next(
        step
        for step in jobs["sbom"]["steps"]
        if step.get("name") == "Attest SBOM build provenance"
    )
    assert attest["if"] == NOT_REHEARSAL


def test_every_release_image_gets_signed_provenance() -> None:
    """Each image digest is attested and the attestation pushed to GHCR."""
    jobs = _workflow()["jobs"]
    for job_id, image in (
        ("build-backend", "IMAGE_NAME_BACKEND"),
        ("build-frontend", "IMAGE_NAME_FRONTEND"),
    ):
        attest = next(
            s
            for s in jobs[job_id]["steps"]
            if "actions/attest-build-provenance" in s.get("uses", "")
        )
        assert attest["with"]["subject-name"] == (
            "${{ env.REGISTRY }}/${{ env." + image + " }}"
        )
        assert attest["with"]["subject-digest"] == "${{ steps.image.outputs.digest }}"
        assert attest["with"]["push-to-registry"] is True
    for name in ("publish-scanner-image.yml", "publish-universal-image.yml"):
        workflow = yaml.safe_load((REPO_ROOT / ".github/workflows" / name).read_text())
        job = workflow["jobs"]["publish"]
        assert job["permissions"]["id-token"] == "write", name
        assert job["permissions"]["attestations"] == "write", name
        attest = next(
            s
            for s in job["steps"]
            if "actions/attest-build-provenance" in s.get("uses", "")
        )
        assert attest["with"]["subject-name"] == "${{ env.IMAGE }}", name
        assert attest["with"]["subject-digest"] == ("${{ steps.index.outputs.digest }}")
        assert attest["with"]["push-to-registry"] is True, name


def test_release_publication_requires_complete_tag_audit() -> None:
    jobs = _workflow()["jobs"]
    for job_id in ("create-release", "publish-pypi"):
        assert "release-audit" in jobs[job_id]["needs"]
    audit = jobs["release-audit"]
    # A final tag also waits for the Windows CLI scan. A rehearsal or a
    # prerelease tag (a hyphen in the name) may proceed without it.
    assert set(audit["needs"]) == {
        "build-backend",
        "build-frontend",
        "sbom",
        "validate-windows-cli",
    }
    assert audit["if"] == (
        "${{ !cancelled()\n"
        "    && needs.build-backend.result == 'success'\n"
        "    && needs.build-frontend.result == 'success'\n"
        "    && needs.sbom.result == 'success'\n"
        "    && (github.event_name == 'pull_request' || "
        "github.event_name == 'workflow_dispatch'\n"
        "        || (startsWith(github.ref, 'refs/tags/v')\n"
        "            && (contains(github.ref_name, '-') || "
        "needs.validate-windows-cli.result == 'success'))) }}"
    )
    for step in audit["steps"]:
        assert not step.get("continue-on-error")
    commands = "\n".join(step.get("run", "") for step in audit["steps"])
    assert "release_audit.py collect" in commands
    assert "--verify-registry --require-workflows --verify-provenance" in commands
    assert '--tag "$GITHUB_REF_NAME" --source-sha "$GITHUB_SHA"' in commands
    tag_steps = [s for s in audit["steps"] if "release_audit.py" in s.get("run", "")]
    for step in tag_steps:
        if "--images" in step["run"]:
            assert step["if"] == "env.REHEARSAL == 'true'"
            assert "--verify-registry" not in step["run"]
        else:
            assert step["if"] == NOT_REHEARSAL
    prepare = next(
        s
        for s in jobs["create-release"]["steps"]
        if s.get("name") == "Prepare release assets"
    )
    assert (
        "release_audit.py validate --directory artifacts/audited-sbom" in prepare["run"]
    )
    assert "cp artifacts/audited-sbom/*.json release-assets/" in prepare["run"]
    assert prepare["run"].index("release_audit.py validate") < prepare["run"].index(
        "release_assets.py checksum"
    )


def test_published_backend_console_have_digest_bound_sboms() -> None:
    jobs = _workflow()["jobs"]
    for job_id in IMAGE_JOBS:
        steps = jobs[job_id]["steps"]
        build = next(s for s in steps if s.get("id") == "image")
        assert "@sha256:" in build["with"]["sbom"]
        assert build["with"]["platforms"] == "linux/amd64,linux/arm64"
        export = next(
            s for s in steps if s.get("name") == "Verify and export image SBOMs"
        )
        assert export["env"]["IMAGE_REF"].endswith("@${{ steps.image.outputs.digest }}")
        assert "image_sbom.py" in export["run"]
        upload = next(s for s in steps if s.get("name") == "Upload image SBOM evidence")
        assert upload["with"]["if-no-files-found"] == "error"


def test_codeql_runs_on_release_tags_for_the_audit_gate() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/codeql.yml").read_text())
    assert _trigger(workflow)["push"]["tags"] == ["v*"]


def test_manual_validation_cannot_publish_images_or_releases() -> None:
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/release-validation.yml").read_text()
    )
    assert "workflow_dispatch" in _trigger(workflow)
    assert workflow["permissions"] == {"contents": "read"}
    for step in workflow["jobs"]["validate"]["steps"]:
        command = step.get("run", "")
        assert "--push" not in command
        assert "docker push" not in command
        assert "gh release" not in command
        assert "docker/login-action" not in step.get("uses", "")


def test_manual_remote_audit_is_read_only_and_runs_the_full_gate() -> None:
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/release-validation.yml").read_text()
    )
    job = workflow["jobs"]["remote-audit"]
    assert "workflow_dispatch" in job["if"]
    assert set(job["permissions"].values()) == {"read"}
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "release_audit.py collect" in commands
    assert "--verify-registry --require-workflows --verify-provenance" in commands
    for forbidden in ("--push", "docker push", "gh release", "secrets."):
        assert forbidden not in commands
    for step in job["steps"]:
        assert "docker/login-action" not in step.get("uses", "")
        assert "${{" not in step.get("run", "")


def test_every_image_evidence_job_checks_out_its_validator() -> None:
    for filename in (
        "release.yml",
        "publish-scanner-image.yml",
        "publish-universal-image.yml",
    ):
        workflow = yaml.safe_load(
            (REPO_ROOT / ".github/workflows" / filename).read_text()
        )
        for job in workflow["jobs"].values():
            checked_out = False
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("actions/checkout@"):
                    checked_out = True
                if "scripts/image_sbom.py" in step.get("run", ""):
                    assert checked_out, (filename, job["name"])


def test_universal_exports_attestations_for_the_smoked_image() -> None:
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/publish-universal-image.yml").read_text()
    )
    steps = workflow["jobs"]["image"]["steps"]
    publish = next(s for s in steps if s.get("name") == "Push smoked amd64 image")
    assert "--sbom=generator=" in publish["run"]
    assert (
        publish["env"]["SMOKED_MANIFEST"] == "${{ steps.smoke_build.outputs.digest }}"
    )
    assert '[ "$platform_digest" != "$SMOKED_MANIFEST" ]' in publish["run"]
    for step in steps[: steps.index(publish)]:
        if "buildx prune" in step.get("run", ""):
            assert "needs.gate.outputs.publish != 'true'" in step["if"]
    arm = next(s for s in steps if s.get("name") == "Build and push arm64")
    assert "@sha256:" in arm["with"]["sbom"]


def test_virustotal_cannot_modify_release_contents() -> None:
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text())
    job = workflow["jobs"]["virustotal-windows-cli"]
    assert job["permissions"] == {"contents": "read"}
    scan = next(step for step in job["steps"] if "virustotal@" in step.get("uses", ""))
    assert scan["with"]["update_release_body"] is False
    assert "github_token" not in scan["with"]


def _steps_using(action: str) -> list[Dict[str, Any]]:
    return [
        step
        for job in _workflow()["jobs"].values()
        for step in job.get("steps") or []
        if str(step.get("uses", "")).startswith(action)
    ]


def test_dockerhub_description_cannot_fail_the_release() -> None:
    """The Docker Hub description sync is cosmetic and must not block a tag."""
    steps = _steps_using("peter-evans/dockerhub-description")
    assert len(steps) == 2
    for step in steps:
        assert step.get("continue-on-error") is True


def test_artifact_uploads_replace_earlier_attempts() -> None:
    """Re-run jobs replace same-named artifacts instead of adding duplicates.

    Artifacts are scoped to the run, not the attempt. Without ``overwrite``
    a "re-run failed jobs" leaves two ``image-sbom-*`` artifacts per name and
    the audit can verify the previous attempt's digest. With ``overwrite`` a
    full re-run, a partial re-run, and an audit-only re-run all see exactly
    the latest upload.
    """
    steps = _steps_using("actions/upload-artifact")
    assert steps
    for step in steps:
        assert step["with"].get("overwrite") is True, step.get("name")


def test_cli_manifest_job_is_inert_on_rehearsals() -> None:
    """protects=the CLI manifest job does nothing on a PR or manual run and
    renders, for a tag, before the backend image is built; create-release
    checks the baked manifest against SHA256SUMS (#2867);
    fails_when=a step runs ungated, RENDER admits a rehearsal, build-backend
    stops waiting for the manifest, or the SHA256SUMS check disappears;
    no_claim=GitHub's evaluation of the expressions is not run here."""
    jobs = _workflow()["jobs"]
    job = jobs["cli-manifest"]
    assert job["permissions"] == {"contents": "read"}
    assert job["env"]["RENDER"] == (
        "${{ startsWith(github.ref, 'refs/tags/v') && "
        "github.event_name != 'workflow_dispatch' }}"
    )
    assert set(job["needs"]) == {"build-cli", "sign-windows-cli"}
    for step in job["steps"]:
        assert step.get("if") == "env.RENDER == 'true'", step
    assert "cli-manifest" in jobs["build-backend"]["needs"]
    downloads = [
        s
        for s in jobs["build-backend"]["steps"]
        if s.get("name") == "Download the CLI manifest"
    ]
    assert downloads[0]["if"] == "needs.cli-manifest.outputs.rendered == 'true'"
    check = next(
        s
        for s in jobs["create-release"]["steps"]
        if s.get("name") == "Check the image's CLI manifest against SHA256SUMS"
    )
    assert "render-cli-manifest.sh --check" in check["run"]
