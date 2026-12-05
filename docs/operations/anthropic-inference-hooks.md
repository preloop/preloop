# Set up Anthropic Enterprise inference hooks

Editions: Preloop Enterprise and eligible Preloop Cloud deployments. Experimental and off by default.

!!! note "Not part of the open source code"
    The inference hook backend (its API routes, callback handler and settings)
    is a commercial plugin. It is not in this repository. The open source
    Preloop only contains the console settings page and its API client, and
    reports the `anthropic_inference_hooks` capability as off unless the plugin
    turns it on. The plugin's own release notes and OpenAPI contract are the
    reference for its configuration.

Last vendor review: 2026-10-10. No real Enterprise tenant or application
enforcement has been verified for this integration.

An *inference hook* is a callback that Anthropic makes to your endpoint before
it answers a covered Claude request. Your endpoint returns allow or deny. This
works even when the client does not route through a workstation gateway.

Inference hooks need a separate Anthropic Enterprise organization entitlement
and vendor settings. A personal Pro or Max subscription, a Team subscription or
a Console API key does not give you Enterprise hook coverage.

## Before you start

You need:

- An authorized Anthropic Enterprise test organization, and an **Owner** or
  **Primary owner** with `organization:manage`. The vendor Admin role is not
  enough.
- A Preloop administrator who may manage integrations, a backend release that
  includes the commercial adapter, and a reviewed policy snapshot that will not
  change.
- A public HTTPS endpoint on port 443. Use the final URL: the vendor does not
  support tunnels or redirects for callbacks.
- Separate secret custody, a change owner, monitoring and a set of harmless
  pilot fixtures. Do not use employee prompts or production credentials.

Record the exact core, commercial backend, frontend and app versions in the
[acceptance record](anthropic-acceptance.md) before you deploy. A merged change
or a passing connection probe does not prove a released or deployed
integration.

The commercial plugin turns the `anthropic_inference_hooks` capability on. When
the capability is off, the console hides the settings page. Each integration
also starts disabled. The console calls the integration API under
`/api/v1/anthropic/inference-hooks`. Use the deployed OpenAPI contract when
you script against it. Do not guess CLI commands; there are none for this
feature.

### Use the console settings page

When the server reports the capability, the console shows **Settings >
Inference hooks** at `/console/settings/inference-hooks`. The page needs the
`manage_policies` permission. On this page you can:

- create a disabled integration bound to an expected tenant and an existing
  policy snapshot,
- update the full declared configuration, including an evaluation budget of
  100 to 2000 ms (default 2000),
- disable an integration,
- rotate its signing secret with an overlap of 0 to 300 seconds.

The page does not list integrations. Open an existing one by its UUID.

The signing secret field is write-only. It is cleared after every submit,
rotation, error and page exit. No administrative read returns it.

The health panel always shows **Coverage unverified** and **Pilot pending**.
It shows **Vendor settings** as *unknown* or *declared*. The callback and
unsupported-event counters count activity only, without content. They do not
show that vendor settings are in effect or that an application was blocked.

## Configure and tune in a test organization

Follow the vendor's current
[configuration instructions](https://platform.claude.com/docs/en/manage-claude/inference-hooks-configuration)
and [hook overview](https://platform.claude.com/docs/en/manage-claude/inference-hooks).
The settings below were reviewed on 2026-10-10. They have not been checked in a
real tenant UI yet.

1. Create a disabled Preloop integration bound to a specific tenant and policy
   snapshot. A source label or bearer credential does not prove which program
   is calling. A request cannot choose its own scope or tenant.
2. In the Anthropic organization, use **Data/privacy > Allow for your
   organization** to unlock hook settings. This turns **Enforce verdicts** off
   at first. Enter the final public callback URL for the integration.
3. The first save shows a signing secret once. Copy it straight into the
   integration's encrypted secret reference. Never put it in scripts, images,
   source, tickets or a fleet package. The callback checks signatures over the
   raw bytes it receives.
4. Use **Test connection**. The vendor sends a signed synthetic request and
   accepts a valid allow or deny reply. Record this as a connection test only,
   not as an application or policy test.
5. Start in **Shadow mode** and compare allow and deny results against harmless
   cases. Shadow verdicts never block. Check latency and unknown events. Keep
   reason codes without content rather than transcripts.
6. For the enforced pilot, set **Requests inspected (%)** to **100**, leave
   **Exclusions** empty, turn **Validate tool calls** on, and choose **Block
   the request** for failure handling. Requests that are not sampled go
   through, and excluded custom roles are not covered. Tool validation does
   nothing while **Enforce verdicts** is off.
7. Set the vendor **Prompt verdict timeout (ms)** higher than the Preloop
   evaluation budget plus network time. The vendor allows 1 to 10000 ms, with
   a default of 5000 ms. Measure the full callback path before you turn on
   enforcement.
8. Only after the pilot checklist passes, enable the integration and turn on
   **Enforce verdicts**. Capture each vendor setting that is in effect
   separately from the declared Preloop configuration. Do not turn on a
   customer organization as part of a local test.

**The vendor's default after the first save is "Allow the request".** That
fails open on errors. A policy deny is not the same as an endpoint failure: for
a policy rejection the adapter returns a successful callback response with
`action: deny`. Tests for an unknown source, event or identity must show an
explicit deny, unless an administrator deliberately chose a path that is not
inspected. Such a path never counts as governed. Actions that need approval are
denied with a pointer to a separately approved route. The hook does not create
approval grants.

## Coverage and evidence

| Surface or signal | Control you need | Current evidence |
| --- | --- | --- |
| Eligible corporate Claude request covered by the vendor hook | Enterprise organization, full inspection, enforcement in effect | Vendor protocol reviewed; real application pending |
| Tool-use batch in a covered request | Tool validation in effect, and all-or-nothing deny before execution | Synthetic adapter tests must be recorded; application side effects pending |
| Another eligible corporate client | Vendor confirms the client is covered; repeat the pilot | Pending for each client and version |
| Excluded role, request not sampled, or shadow verdict | None; nothing is blocked | Outside any enforcement claim |
| Personal subscription or unrelated API organization | A separate vendor or route control | This integration proves nothing about it |
| Direct model route outside the covered vendor surface | Network or resource control and a test for that route | No general detection or prevention claim |
| Callback received or connection test passed | Health and protocol observation | Does not prove full coverage or effective vendor settings |

The vendor [availability overview](https://platform.claude.com/docs/en/manage-claude/inference-hooks)
was reviewed on 2026-10-10. Conversation coverage and tool limits are listed
separately. None of these surfaces has a verified pilot result here:

| Vendor surface | Published scope | Pilot state |
| --- | --- | --- |
| claude.ai on desktop, mobile and web | Eligible Enterprise conversation requests | Pending per client and version |
| Cowork | Eligible Enterprise conversation requests; the tool gaps below still apply | Pending |
| Claude Code CLI | Eligible Enterprise conversation requests, including user fix and plugin sessions and local `/code-review` | Pending; source strings do not prove which program or host |
| Claude Tag in Slack | Eligible conversation requests; measurement after the reply is excluded | Pending |
| Platform and API organizations | Outside this organization hook | Excluded |
| Amazon Bedrock and Google Cloud routes | Hook not available | Excluded |
| Title generation | Outside conversation enforcement | Excluded |
| Hosted Claude Security scans, hosted Code Review and smart reports | Outside this hook | Excluded; not the same as user fix or local review sessions |

**Tool validation does not cover every tool action.** The vendor overview
says a small share of voice tool calls may be missed. Native connector, plugin,
skills, research, search, model-switch, end-chat, time and past-chat memory
tools may skip tool-call validation and show up only in the next prompt.
Seeing that next prompt cannot undo a side effect that already happened. Use
separate resource authorization for those paths and record the gaps in the
pilot. Do not claim full tool interception from 100% prompt inspection.

Health stays **Coverage unverified** and **Pilot pending**, and vendor settings
stay *unknown* or *declared*, until real evidence is recorded. A healthy
endpoint is never a verified-enforcement badge. See the vendor's
[endpoint protocol](https://platform.claude.com/docs/en/manage-claude/inference-hooks-endpoint)
for request limits and event meanings. Proxy and worker limits must match the
tested backend. Do not accept unbounded payloads.

## Rotate the secret and handle outages

Use the integration's rotate action to install a new signing secret with an
overlap of at most 300 seconds. Coordinate the vendor change. Record:

- a signed delivery that uses the new secret,
- rejection of the old secret after the overlap,
- an unchanged tenant and policy binding.

A rotated secret must not reopen disabled or revoked authority.

The vendor circuit breaker stops calling a failing endpoint and applies the
configured failure mode. Reviewed behavior: recovery probes start after ten
minutes and repeat about once a minute. A valid allow **or deny** resets the
breaker. Changing settings after a trip cancels automatic recovery.

During an outage, check the error the real application shows and confirm no
forbidden side effect happened. After recovery, check a denied request, the
failure mode in effect and the policy snapshot again. A connection probe does
not prove that normal traffic has resumed.

## Roll back

Before you turn anything on:

- Export the reviewed settings and policy reference, without secrets.
- Name the change owner.
- Choose a safe failure mode.

If a pilot fails, stop expanding it. Remove resource access or stop affected
sessions where needed. If you disable the Preloop integration while the vendor
still fails closed, covered traffic can be blocked, so change both sides
together. Turning off vendor enforcement lets traffic through. Record that as a
policy exception, not as a safe fallback.

Restore only this integration's previous settings. Revoke its signing secret
when you retire it. Run the rollback case again with harmless fixtures. Leave
unrelated organization policies alone.

## Screenshots and next steps

The captures below are **local synthetic UI captures**. The console ran in a
local browser and every API response was a synthetic fixture. They show the
page only, not a deployed backend, a tenant or vendor behavior. The source
commit, fixture and image hashes, browser version and capture time are in
[local-captures.json](../assets/screenshots/anthropic/local-captures.json).

![Inference hook setup form with disabled defaults, an empty write-only signing secret field and links to vendor and acceptance instructions](../assets/screenshots/anthropic/preloop-inference-hook-setup.png)

![A loaded synthetic integration with its configuration and health badges reading Coverage unverified, Pilot pending and Vendor settings unknown](../assets/screenshots/anthropic/preloop-inference-hook-health.png)

No vendor screenshot exists yet. It needs a designated Enterprise sandbox or an
agreed pilot. During an authorized pilot, capture: the endpoint in effect, 100%
inspection, empty exclusions, tool validation, enforcement, failure mode, a
denied application action and the outage and recovery state. Redact secrets
and organization identifiers.

Next:

- [Record acceptance evidence](anthropic-acceptance.md)
- [Claude Code self-hosted runner identity](anthropic-self-hosted-runner.md)
- [Managed Claude endpoint rollout](anthropic-managed-rollout.md)
