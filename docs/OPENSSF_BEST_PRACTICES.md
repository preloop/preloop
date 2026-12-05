# OpenSSF Best Practices Badge: Readiness Guide

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in the open source Preloop.

!!! note "Superseded"
    This dated review has been merged into
    [OpenSSF Best Practices badge](security/openssf-best-practices.md). Use
    that page. This copy is kept only as a historical record.

The [OpenSSF Best Practices badge](https://www.bestpractices.dev/) is a
maintainer self-assessment against published criteria. It is separate from
[OpenSSF Scorecard](https://scorecard.dev/), which scans repository practices.
A Scorecard result or a signed release does not grant the Best Practices badge.
How Scorecard detects a badge, and the current registration steps, are in
[OpenSSF Best Practices badge](security/openssf-best-practices.md).
Scorecard queries bestpractices.dev by repository URL. A badge image in
README.md does not change that check.

This is a bounded evidence review dated **2026-09-10**, not a completed
questionnaire or a claim of certification. Use the
[official passing criteria and their details](https://www.bestpractices.dev/en/criteria/0?details=true&rationale=true)
as the authority. Criterion identifiers below match that questionnaire.

## How to obtain the badge

1. A maintainer signs in at [bestpractices.dev](https://www.bestpractices.dev/)
   with their own account. Search for an existing Preloop entry before creating
   one; if none exists, [register the project](https://www.bestpractices.dev/en/projects/new)
   with repository URL `https://github.com/preloop/preloop`.
2. Complete the passing questionnaire, attaching public evidence URLs and
   explanations. Review every question, including those not covered here.
   Use the site's allowed N/A answers only when their conditions hold.
3. Confirm the maintainer-only facts below and resolve applicable gaps. Save
   progress while evidence is incomplete; do not select Met to raise a score.
4. Once the site assigns a project ID, the README badge snippet in
   [OpenSSF Best Practices badge](security/openssf-best-practices.md) can be
   filled in. That link is for readers. Scorecard already sees the project
   from the site record. Keep answers current as practices change.

This guide does not register the project, submit answers, or authorize new
security commitments. The support-period section of
[SECURITY.md](https://github.com/preloop/preloop/blob/main/SECURITY.md) was
signed by the release manager on 2026-09-27, after this review. It is a
support commitment for Preloop users, not an answer on the badge form.
Current CodeQL upload behavior and Scorecard detection are on the security
page linked above.

## Evidence already available

“Evidence available” means there is a useful source for an answer, not that
all related criteria have been independently verified.

| Passing criteria | Repository evidence | What to verify when answering |
| --- | --- | --- |
| `description_good`, `interact`, `documentation_basics`, `documentation_interface` | [README](https://github.com/preloop/preloop/blob/main/README.md), [documentation](https://docs.preloop.ai), [OpenAPI schema](https://github.com/preloop/preloop/blob/main/openapi.yaml), [CLI guide](https://github.com/preloop/preloop/blob/main/cli/README.md) | Check that current user-facing interfaces and installation instructions are covered. |
| `contribution`, `contribution_requirements`, `test_policy`, `tests_documented_added` | [CONTRIBUTING.md](https://github.com/preloop/preloop/blob/main/CONTRIBUTING.md) already says new features and bug fixes should include tests when practical, and documents style and PR submission. | No additional tests-for-features policy is needed just to fill these answers. |
| `floss_license`, `floss_license_osi`, `license_location` | Root [Apache-2.0 LICENSE](https://github.com/preloop/preloop/blob/main/LICENSE) | Assess the public OSS project; do not extend its license claim to separate proprietary software. |
| `repo_public`, `repo_track`, `repo_interim`, `repo_distributed`, `discussion`, `report_process`, `report_tracker`, `report_archive` | Public [repository](https://github.com/preloop/preloop), PRs and [issues](https://github.com/preloop/preloop/issues) | An issue tracker provides an archive, but does not prove response-time or response-rate criteria. |
| `version_unique`, `version_semver`, `version_tags`, `release_notes` | [Releases](https://github.com/preloop/preloop/releases), tags, [CHANGELOG](https://github.com/preloop/preloop/blob/main/CHANGELOG.md), [release instructions](https://github.com/preloop/preloop/blob/main/RELEASING.md) | Inspect actual release notes and version identifiers, not only the release scripts. |
| `build`, `build_common_tools`, `build_floss_tools`, `test`, `test_invocation`, `test_continuous_integration`, `warnings` | [CI workflow](https://github.com/preloop/preloop/blob/main/.github/workflows/ci.yml), [TESTING.md](https://github.com/preloop/preloop/blob/main/TESTING.md), pyproject.toml, CLI Makefile, frontend package.json | CI contains Python, browser, runtime-plugin and Go test jobs, linting and builds. Check relevant successful runs for the assessed revision. |
| `vulnerability_report_process`, `vulnerability_report_private` | [SECURITY.md reporting instructions](https://github.com/preloop/preloop/blob/main/SECURITY.md#reporting-a-vulnerability), [private reporting form](https://github.com/preloop/preloop/security/advisories/new) | GitHub API confirmed private vulnerability reporting enabled on 2026-09-10. The published email path also exists. |
| `static_analysis`, `static_analysis_common_vulnerabilities`, `static_analysis_often` | [CodeQL workflow](https://github.com/preloop/preloop/blob/main/.github/workflows/codeql.yml), [CodeQL runs](https://github.com/preloop/preloop/actions/workflows/codeql.yml), Ruff and Go vet in CI | CodeQL already runs on PRs, main pushes and a weekly schedule. PR language jobs are path-filtered; main/scheduled scans cover Go, Python, JS/TS and Actions. Verify analysis of proposed major releases before claiming `static_analysis`. |
| `crypto_password_storage` | [Password hashing implementation](https://github.com/preloop/preloop/blob/main/backend/preloop/api/auth/jwt.py) uses bcrypt with `gensalt()`. | This supports the password-storage answer; it does not establish every cryptographic criterion. |
| `delivery_mitm`, `delivery_unsigned` | HTTPS [GitHub Releases](https://github.com/preloop/preloop/releases), [release verification instructions](release-verification.md) | Inspect real downloads and verification paths. Passing delivery criteria permit HTTPS; Windows Authenticode is not a separate passing requirement. |

## Facts still requiring review or maintainer confirmation

| Passing criteria | Evidence or decision still needed |
| --- | --- |
| `know_secure_design`, `know_common_errors` | A primary developer must truthfully confirm knowledge of the secure-design principles and vulnerability classes listed in the official details, including mitigations. A security product or an architecture document cannot establish an individual's expertise. |
| `vulnerability_report_response` | Review private and public vulnerability reports from the last six months. Every initial response must have been within 14 days. If no reports were received, the official details allow N/A. The current “as soon as possible” wording is neither a 14-day commitment nor proof of actual response times. |
| `report_responses`, `enhancement_responses` | Check acknowledgement/response history over the stated 2-12 month window. Do not infer majority response rates from a few examples. |
| `tests_are_added`, `warnings_fixed`, `test_most` | Link tests added with the most recent major changes and evidence of warning handling. Coverage reports help, but a coverage percentage alone does not prove most branches and functionality are tested. `test_most` is suggested. |
| `release_notes_vulns` | Review actual releases for publicly known runtime vulnerabilities in the project itself that already had a CVE or similar identifier when released. Identify applicable fixes in release notes. The official criterion excludes dependency vulnerabilities and permits N/A if there have been no qualifying vulnerabilities; the maintainer must confirm that history. |
| `vulnerabilities_fixed_60_days`, `vulnerabilities_critical_fixed` | Confirm there are no unpatched medium-or-higher vulnerabilities publicly known for more than 60 days, and review critical-fix timeliness. Use a fresh scan, applicability analysis, advisory dates and the assessed release. An upgrade prepared locally does not establish a released fix. |
| `static_analysis_fixed`, `dynamic_analysis_fixed` | Review confirmed exploitable medium-or-higher findings and remediation timing. Successful scanner jobs alone do not prove these criteria. On 2026-09-10 the CodeQL workflow set `upload: false` because of a default-setup conflict. The workflow now sets `upload: true`. Distinguish analysis execution from finding follow-up. |
| `no_leaked_credentials` | [Secret scanning](https://github.com/preloop/preloop/blob/main/.github/workflows/secret-scan.yml) checks the working tree and history. A maintainer must confirm any previously exposed valid credentials were revoked and scan exceptions are justified. Do not publish credentials as evidence. |
| `crypto_published`, `crypto_call`, `crypto_floss`, `crypto_keylength`, `crypto_working`, `crypto_weaknesses`, `crypto_pfs`, `crypto_random` | Review default cryptographic settings, all relevant call sites and protocol compatibility paths against the exact criteria. Standard libraries are useful evidence, but dependency names do not prove safe parameters, randomness or absence of custom cryptography. |
| `dynamic_analysis`, `dynamic_analysis_unsafe`, `dynamic_analysis_enable_assertions` | Identify actual tools, scope, assertions and release runs. Dynamic analysis is suggested at passing level; ordinary integration tests do not automatically prove fuzzing or memory-safety analysis. Apply the memory-unsafe-language N/A rule only after checking the project's own code. |

The September 2026 dependency review found four actionable npm advisories in
nanoid and Hono. Confirm their repairs have landed and scan the release being
assessed. `GO-2026-5932` concerns `golang.org/x/crypto/openpgp`. The CLI no
longer requires that module: scrypt is in `cli/internal/scrypt`. Retain a
fresh scan of the release being assessed instead of claiming that no
vulnerabilities exist from one clean scan.

## Related improvements are separate evidence

[Release signing and provenance](release-verification.md) helps consumers
verify artifacts and supports Scorecard's Signed-Releases check. Keep it
working for future releases. [Windows Authenticode](windows-code-signing.md)
remains a separate setup task; it is not a prerequisite for starting the
passing questionnaire.

Repository rules were inspected on 2026-09-10: the active `main-pr` ruleset
requires one approving review, but contains no required CI-status rule.
That is review enforcement, not proof that tests must pass before a merge.
Recheck applicable rules and recent runs before making stronger claims.
Neither branch protection nor a higher Scorecard number automatically earns
the Best Practices badge.
