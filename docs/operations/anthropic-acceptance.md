# Record Anthropic governance acceptance evidence

Editions: Preloop (open source) for the offline harness on this page. The pilots it records use Preloop Enterprise or Preloop Cloud features that are not in this repository.

Last vendor review: 2026-10-10. No Enterprise hook, self-hosted runner or MDM
pilot has a verified result yet. Every such result is **unverified** until an
operator records real evidence.

This page explains how to check the evidence format offline and how to record
a real pilot. A *pilot* is a small, authorized test on a designated test
tenant (a vendor organization used only for testing) with harmless test data.

Related guides:

- [Anthropic Enterprise inference hooks](anthropic-inference-hooks.md)
- [Claude Code self-hosted runner identity](anthropic-self-hosted-runner.md)
- [Managed Claude endpoint rollout](anthropic-managed-rollout.md)

## Pick the right kind of evidence

Different sources prove different things:

- Protocol fixtures prove only that the evidence format and simulated outcomes
  are consistent.
- Merged source code proves only that a change exists in the code.
- A local UI capture proves only how a page renders.
- A reachable endpoint proves only that something answers on the network.

None of these proves that a real tenant enforces a policy. An API key or a
personal subscription never proves anything about an Enterprise tenant.

You can start with a Team plan pilot that uses managed settings and a remote
MCP server, or with a self-hosted runner beta that an owner enabled. Enterprise
provider inference hooks are a separate, optional route. Record the plan, the
platform and the real inference path (subscription or API). Local governance
and an owner-run VM do not switch usage to API billing by themselves. Team
settings are applied by the client, so you still need to test the first
settings fetch during an outage, the approval prompt and alternate routes.

## Run the offline conformance harness

From a source checkout with the development dependencies installed:

```bash
export PRELOOP_DISABLE_TELEMETRY=true
python -m unittest discover -s docs/scripts -p test_anthropic_conformance.py
python docs/scripts/anthropic_conformance.py \
  --output /tmp/anthropic-synthetic-evidence.json
```

The strict documentation build in CI runs the same tests and a short fixture
report check through a MkDocs build hook (`docs/scripts/anthropic_evidence_hook.py`).
To run that build locally, install `requirements/docs.txt`. If a check fails,
the build stops. A passing build never turns fixtures into live acceptance.

By default the harness checks twelve **simulated protocol outcomes**, the
verdict shape, the side-effect checks for a denied tool batch, and a strict
evidence format with no content fields. It does not:

- start an application,
- send network or model requests,
- read credentials,
- create paid resources,
- run the commercial adapter or prove its policy logic.

Record the commercial adapter's own test results separately. A passing fixture
report always says `synthetic_protocol` and `enforcement_state: unverified`,
including for the direct route it does not cover.

If you extend the harness to scripted product runs, use a synthetic `HOME`
directory and mock keyring seams. The harness does no personal discovery,
changes no OS settings and does not touch the keychain.

## Record a live pilot

Live mode imports observations that an authorized operator already gathered.
It does not buy access, turn on tenant policy, start compute or send paid
requests. Use a designated test tenant and only harmless throwaway fixtures.

1. Generate a pending template:

    ```bash
    PRELOOP_DISABLE_TELEMETRY=true python docs/scripts/anthropic_conformance.py \
      --live --template --test-tenant-ref test-tenant-001 --harmless-fixtures \
      --output /tmp/anthropic-pilot.json
    ```

2. Run the reviewed pilot by hand and fill in the record.
3. Import the record. It must contain no prompt or tool content:

    ```bash
    PRELOOP_DISABLE_TELEMETRY=true python docs/scripts/anthropic_conformance.py \
      --live --test-tenant-ref test-tenant-001 --harmless-fixtures \
      --evidence /tmp/anthropic-pilot.json --output /tmp/anthropic-pilot-validated.json
    ```

Schema validation checks that the record is complete. It rejects records that
mix synthetic and live results, have duplicate or missing cases, or contain
unexpected content fields. It cannot confirm that an operator's observations
are true.

Rules for a live record:

- A `pass` needs an artifact reference.
- A whole-batch deny also needs an observed side-effect count of zero.
- Pending cases cannot verify a surface.
- Unsupported or unknown settings stay unverified.
- Store the referenced artifacts in your approved evidence repository and have
  the pilot owner review them.

Use synthetic references such as `artifact-001` and `test-tenant-001`. Keep the
mapping from reference to real artifact private, outside the public record.
Fields do not accept raw prompts, tool arguments, filenames, emails or
credentials. Review public screenshots for the same data.

Downloads:

- [Evidence schema](../assets/schemas/anthropic-evidence.schema.json)
- [Pending pilot template](../assets/evidence/anthropic-pilot-template.json)

## Required cases

| Case | What you must observe in the real application before a live pass |
| --- | --- |
| Allowed prompt | A harmless request succeeds on the named client and version |
| Denied prompt | The client shows a clear rejection and the forbidden step does not happen |
| Denied tool batch | The whole current batch is rejected and no member causes a side effect |
| Unknown identity | An unmapped or invalid actor is rejected before it gets authority or runs anything |
| Unknown source | An unknown source cannot gain scope from strings it supplies |
| Unknown event | The event is rejected or marked as not inspected, and is never counted as governed |
| Endpoint outage | The real client blocks under the configured failure mode, with no forbidden side effect |
| Policy change | The new policy snapshot or generation applies and the old authority loses access |
| Revoked credential | Existing authority is rejected and a new exchange cannot quietly issue a new one |
| Alternate covered client | The same harmless checks pass on a second, separately named client |
| Direct-route attempt | A resource, network or provider control blocks the bypass, or you report the gap |
| Rollback | You observe the restored state and the retired credentials |

Extra cases by pilot type:

- **Self-hosted runner:** record a bearer token replay from an external network
  and every REST, MCP and WebSocket authorization result in the private
  artifacts.
- **MDM:** record which managed source wins, drift, a missing credential, and
  the result on each OS distribution and build.

A direct probe of the gateway cannot replace these application observations. A
case that does not apply or is not supported stays pending with a clear note on
the surface limit. Never record a made-up pass.

## Deployment and rollback checklist

This checklist prepares an operator review. It does not authorize a deployment.

1. Record the exact core and commercial backend commits, frontend build, CLI or
   app version, migrations, capability defaults and generated OpenAPI version.
   Check that each required change is merged **and** included in the release
   you plan to run.
2. Confirm the tenant plan, role and beta enablement, the final public HTTPS
   endpoint, separate secret custody, resource isolation and who owns each
   test device. Keep the original compatible core version pinned until the new
   migrations and APIs are tested together. A merged change does not mean it is
   deployed.
3. Keep both provider capabilities off at first. Review the binding, the tenant
   and resource mapping, the policy snapshot or generation, and a short expiry.
   Keep credential exchange closed until restricted authority is enforced
   everywhere.
4. For an Enterprise hook pilot, record the vendor settings that are actually in
   effect: full inspection, empty exclusions, tool validation, enforcement,
   failure mode and timeout. Compare them with the declared settings, then run
   the shadow and enforced cases. For a Team settings pilot, record the
   client-applied settings and external resource authorization. Enterprise
   hooks and IP allowlists are separate optional controls, so a Team pilot
   does not need them.
5. Collect every relevant application case and the independent network and
   resource replay results. Investigate findings. Do not dismiss them because
   fixtures passed.
6. Test rotation, outage recovery and rollback before you expand. Stop sessions
   and revoke active authority when needed. Never fall back to a direct route
   without saying so. Keep unrelated configuration and record the restored
   state.
7. Have the named operator approve the specific surface, version and evidence
   expiry. A broader vendor, client or OS claim needs its own results.

## Screenshots

You may capture real local Preloop pages with Playwright and synthetic account
and API fixtures. Label each one as a **local synthetic UI capture** and record:
source commit, fixture path and hash, browser version, capture date, viewport,
image hash and descriptive alt text. Such an image proves only how the page
renders. It does not prove backend or vendor behavior. Do not make substitute
screenshots, and do not claim live access from a seeded page.

The [capture manifest](../assets/screenshots/anthropic/manifest.json) lists the
captures that exist and the gaps. Local synthetic captures of the inference hook
setup and health page, with their provenance, are listed in
[local-captures.json](../assets/screenshots/anthropic/local-captures.json) and
shown in the [inference hook guide](anthropic-inference-hooks.md#screenshots-and-next-steps).

Until a permitted tenant and device exist, these captures are missing:

- The vendor hook endpoint and the effective enforcement, inspection, tool and
  failure settings.
- The real application's denied batch, outage, recovery and rollback state.
- Self-hosted environment enablement, work-order isolation and external replay.
- Jamf, Fleet, Intune and Kandji delivery, and the effective managed source on
  each platform.

Follow the linked vendor instructions during a live pilot. Keep signing
secrets, tokens, organization identifiers, prompts and raw arguments out of
every frame. Use generic labels and review each image before you publish it.
