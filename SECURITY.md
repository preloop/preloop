# Security Policy

## Reporting a Vulnerability

Please do not open public GitHub issues for security vulnerabilities.

Report vulnerabilities privately to [security@preloop.ai](mailto:security@preloop.ai) with:

- A description of the issue
- Steps to reproduce or a proof of concept
- The affected version or deployment details
- Any suggested remediation, if available

We will acknowledge receipt as soon as possible and work with you on validation, impact, and disclosure timing.

For maintainers: the operational runbooks for CRA Article 14 reporting (early warning within 24 hours, notification within 72 hours, final report, with fill-in templates and a rehearsal checklist) are in [docs/security/article-14-runbooks.md](./docs/security/article-14-runbooks.md).

## Support Period

> Signed off by the Preloop release manager on 2026-09-27. The end date below
> is a commitment under the extension rules in this section, not a proposal.
> Changes to it follow the announcement rules below and are recorded in
> `CHANGELOG.md`.

The previous wording said security fixes were "generally applied to the latest
supported release line". CRA Article 13(8) and Annex II require a stated
support period, and an assessor reads "generally" as "undefined", so here it
is as a date.

**The support period for Preloop ends on 31 December 2031.**

Until that date, Preloop receives security updates without charge, for both the
open-source edition and the hosted service, in line with the release-line table
below.

### Why that date

CRA Article 13(8) sets a five-year floor on the support period unless the
product's expected lifetime is shorter, and Preloop's expected lifetime is not
shorter. Five years from the first release made under this policy, rounded up
to a year end so the date is trivial to restate on a Declaration of Conformity
and does not drift with the release schedule.

### Which releases get fixes

| Release line | Security fixes | Notes |
| --- | --- | --- |
| The latest release line (from 1.0.0: `1.0.x`, then each later minor) | Yes, until the support period ends | Fixes land here first |
| Previous minor | Yes, for 90 days after the next minor ships | A bounded upgrade window for self-hosted operators, not an indefinite branch |
| Anything older | No | Upgrade to a supported line |

The 90-day window exists because a self-hosted operator cannot always upgrade
on our schedule. It is a window, not a branch: it closes 90 days after the
successor ships, whether or not anyone has upgraded.

### How the period is extended

- The end date is reviewed at every minor release.
- It is extended in whole years, and it is **never shortened**. If the period
  is extended to 31 December 2032, that is binding in the same way the current
  date is.
- A change to the end date is announced in `CHANGELOG.md` and in this file at
  least 12 months before the current end date, and the new date is always at
  least 24 months in the future at the time it is announced. An operator
  planning a deployment therefore always has at least two years of visibility.
- Reaching the end date is announced the same way. It is not a silent expiry.

### After the end date

Security fixes stop. Released artefacts stay available: GitHub releases, the
PyPI package, the container images, the Helm chart, and the SBOMs and build
provenance attached to each release. Nothing is withdrawn, and nothing is
patched.

For self-hosted deployments, upgrade to the latest release as soon as
practical. The support period is a floor on how long fixes exist, not advice
about how long to wait.

## Windows antivirus false positives

Microsoft Defender sometimes quarantines unsigned or newly signed Go CLIs
(heuristic detections often end in `!ml`). This is a known class of false
positives for Go on Windows, not evidence that Preloop is malware.

Users: restore the file from Protection history, verify `SHA256SUMS` from the
GitHub release, and see [docs/windows-cli.md](./docs/windows-cli.md).

Maintainers: Authenticode signing via SignPath Foundation and PE version
metadata are wired in the release workflow; enable them by following
[docs/windows-code-signing.md](./docs/windows-code-signing.md). Submit flagged
release hashes to
[Microsoft WDSI](https://www.microsoft.com/en-us/wdsi/filesubmission).

## Telemetry

Preloop emits the following opt-out adoption events.

### Events

**`install_completed`** — instance-level, sent once per installation. It rides the existing daily version check-in (`POST https://preloop.ai/api/v1/version`); there is no separate outbound call. The check-in payload carries:

- `instance_uuid` — random UUID generated at first server startup
- `version`, `edition` (`oss` or `enterprise`)
- `product_version` — Enterprise only: its Enterprise release, which updates are compared with
- `metadata` — a fixed list of fields: the previous check's result (`version_check`), `install_completed_emitted_at` and the ones below; on exactly one check-in it includes `install_completed: true`, plus `install_started_at` / `install_completed_at` **only if** the installer stamped `PRELOOP_INSTALL_STARTED_AT` / `PRELOOP_INSTALL_COMPLETED_AT` into the instance `.env` (absent stamps are omitted, never synthesized)
- `metadata.ci: true` on every check-in (not only the `install_completed` one) when the server runs inside a CI job (`CI` truthy, or a CI vendor variable such as `GITHUB_ACTIONS` or `GITLAB_CI` set), so CI runs are left out of install counts. Nothing about the CI job itself is sent.

**`cli_first_run`** — CLI-level, sent once per CLI install. It rides the daily CLI version check-in (`POST https://preloop.ai/api/v1/cli/version-check`), which carries:

- `client_id` — random UUID stored in the CLI config directory
- `version`, `os`, `arch`
- `preloop_url` — the saved server URL for Preloop Cloud. For a self-hosted
  server, the CLI sends its address as the scheme, host and any port only.
- `self_hosted: true` — included with a self-hosted server address. The
  check-in omits the token fingerprint and `Authorization` header.
- `token_fingerprint` — first 16 hex characters of the access token's SHA-256
  hash, included when signed in to Preloop Cloud. The `Authorization` header
  carries the bearer token only when the saved cloud URL and check-in endpoint
  share the same scheme, host and port.
- `metadata` — `first_run: true` on the very first run only, and `cmd_<category>` counters (top-level command names only, never arguments or user data)

If the saved server URL is missing or invalid, the body omits `preloop_url`,
`self_hosted` and `token_fingerprint`.

**`first_session_seen`** — account-level, recorded when an account's first agent runtime session is recorded: account id and timestamp, once per account. This event exists only on deployments running the enterprise growth plugin and is written to that instance's **own database** — it is never transmitted anywhere. Open-source builds contain only an inert no-op hook.

### Opt-out

- `PRELOOP_DISABLE_TELEMETRY=true` in the instance `.env` suppresses all server-side events: version check-ins, `install_completed`, and `first_session_seen`. (`DISABLE_VERSION_CHECK` is honored as a legacy alias.)
- Set `PRELOOP_DISABLE_TELEMETRY=true` or `DISABLE_VERSION_CHECK=true` in the
  CLI's environment to disable its check-ins and update notifications.
- The bash installer itself never phones home.

## OpenSSF Best Practices

Scorecard's OpenSSF Best Practices check reads the
[bestpractices.dev](https://www.bestpractices.dev/) record for this repository.
It does not read a badge URL in this file or in the README. There is no project
entry yet. A maintainer has to register one. Steps, the Scorecard lookup, and
the passing-criteria map are in
[docs/security/openssf-best-practices.md](./docs/security/openssf-best-practices.md).
