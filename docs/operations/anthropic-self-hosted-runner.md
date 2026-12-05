# Plan Claude Code self-hosted runner identity

Editions: Preloop Enterprise and eligible Preloop Cloud deployments. Experimental and off by default.

!!! note "Not part of the open source code"
    The self-hosted runner identity feature (its capability flag, binding API,
    token verifier and reference session wrapper) is in the commercial backend
    and is still under review. It is not in this repository and has not been
    released or deployed. Names on this page, such as the capability
    `anthropic_self_hosted_identity`, the route
    `/api/v1/anthropic-self-hosted/bindings` and the opt-in variable
    `PRELOOP_ANTHROPIC_SELF_HOSTED_IDENTITY`, are planned contracts. Confirm
    them against the released commercial backend and its OpenAPI schema before
    you rely on them.

Last vendor review: 2026-10-10. Passing synthetic identity checks does not
authorize a live runner or prove application control.

A *self-hosted runner* is a machine your organization runs that executes
Claude Code remote sessions for the vendor. This page explains how to bind
those sessions to Preloop authority and how to test the boundary.

## Choose where sessions run

| Surface | Who controls it | Identity and remaining boundary |
| --- | --- | --- |
| Local Claude Code terminal | Device user and endpoint administrator | Local hooks or gateway enrollment. Local administrators can change local software. |
| Claude Code remote cloud session | Vendor cloud service and your organization | Remote session policy must be tested. An endpoint hook alone does not govern the cloud session. |
| Self-hosted runner in a VM you control | Your runner operator | Session identity issued by the vendor, plus compute, resources and network that you isolate separately |

A VM counts as yours only when your organization controls its host policy,
network and credential delivery. Moving a session onto a VM does not prove
what is running and does not stop someone replaying a token from another host.

This integration cannot force every local terminal session into remote
execution. What you can enforce is access to protected resources: deny an
unbound or unauthorized session at Preloop and at the resource or network
layer. Do not rely on every client choosing the remote route.

## Check prerequisites

The vendor's [configuration guide](https://code.claude.com/docs/en/self-hosted-environments-configuration)
describes self-hosted environments as a **Team and Enterprise beta** that an
owner must enable. This is a different entitlement from Enterprise inference
hooks. Confirm availability with your account team and use a designated test
tenant.

None of these prove that this seat-based remote session path is enabled:

- a Console API key,
- API Workload Identity Federation (a separate entitlement and billing path),
- a personal Pro or Max subscription.

The vendor's [self-hosted environment overview](https://code.claude.com/docs/en/self-hosted-environments)
says self-hosted sessions use the same organization Claude Code usage as hosted
sessions. Moving subscription sessions to your VM does not by itself mean
API-rate billing. Keep the documented subscription route and confirm your
organization's allowance and rate limits. A Console API key route is separate.
For a Team plan pilot with managed settings and MCP, see the
[rollout decision table](anthropic-managed-rollout.md#versions-and-control-ownership).

### Planned release gate

The planned design keeps credential exchange closed until it is safe:

- The capability is off by default.
- Token verification can ship before credential exchange.
- Until the runtime grant system checks policy generation, scope, expiry and
  revocation on every REST, MCP and WebSocket call, the exchange returns
  `503 restricted_runtime_grant_unavailable`.
- Do not replace this gate with a broad API key.

Record the exact backend and core commits and migration versions before you
enable it. The commercial backend's reference files
(`examples/anthropic-self-hosted/session-wrapper.py`, its README and an
operator policy template) are the tested starting point. Use them from the
reviewed commercial release once it is published.

## Bind the environment to Preloop authority

Create an explicit binding owned by your Preloop account. It names:

- the vendor organization,
- the `ccpool_` environment,
- the approved enrollment or managed agent policy,
- the resource scope,
- the policy generation.

An exchange refers to the binding by its ID. A token cannot pick another
tenant by naming an organization or environment string. Use the deployed
OpenAPI schema for binding operations.

The planned verifier accepts the vendor's `sk-ant-cc-` ES256 session token only
against the vendor's fixed JWKS (public key set) origin. Issuer, audience, pool,
organization, `session_worker` role, session and subject, token ID, actor and
expiry must all match. Unknown keys, stale key sets, an unavailable identity
service, the wrong tenant and expired tokens all fail closed. See the vendor's
[identity specification](https://code.claude.com/docs/en/self-hosted-environments-identity).

Session JWTs are **bearer credentials that session code can read**. They prove
that the vendor issued the environment and session identity. They do not prove
which program runs, the host state or the network origin. The vendor publishes
no session revocation feed. Any authority Preloop derives from the token must:

- allow no more than a fixed set of tools and resources,
- expire no later than the earliest of the upstream token, the binding policy
  expiry and a short local lifetime,
- check revocation and policy generation on every use.

A revoked session or policy generation must never quietly get new authority.

## Prepare isolated execution

For each work order, use a fresh VM or container with:

- a non-root session user,
- read-only wrapper and policy files,
- a dedicated throwaway workspace,
- no host or container sockets, cloud credential directories or writable
  authorization policy mounted,
- no ambient cloud identity and no access to the metadata service,
- access only to reviewed private services and a dedicated egress path.

Delete work-order storage and derived credentials after the session. Keep only
redacted evidence.

Keep the environment secret with the orchestrator. The vendor documents this
orchestrator command. It is a vendor command, not a Preloop CLI command:

```bash
claude self-hosted-runner orchestrator \
  --environment-secret-file /etc/claude/environment-secret \
  --hooks-dir /etc/claude/hooks
```

Do not run it until you have an authorized test tenant and isolated compute.

The runner's `--exec-path` flag selects a session wrapper. The wrapper must:

- set up restricted authority before it starts Claude,
- keep stdin, file descriptor 3 and all arguments intact,
- exec the absolute binary given in `CLAUDE_RUNNER_CLAUDE_BIN`.

If binding, verification or setup fails, the session aborts. There is no
fallback to a direct route. Use the checked reference wrapper once it is
published. Do not use a shell snippet that prints tokens or passes them as
process arguments.

Do not override `ANTHROPIC_BASE_URL` for subscription inference. The runner's
short-lived OAuth state rotates through stdin and its control descriptor.
Identity tokens and ingress token refresh work differently. Do not copy
personal OAuth state into a fleet deployment.

## Test network and replay boundaries

An organization IP allowlist is a separate, optional Enterprise control. A Team
pilot does not need it. If you use it, confirm the plan entitlement and account
team enablement: it does **not cover self-hosted runner traffic by default**.
Test the real tenant behavior. An allowlist or source IP does not prove which
program is calling. Private service access and workload controls stay
separate, and you need the external resource replay test on either plan.

Before a pilot, run this plan with throwaway test credentials and harmless
resources, with explicit authorization:

1. Start one isolated work order. Record redacted binding and session IDs,
   versions and the expected tool and resource scope. Confirm an allowed
   harmless action works.
2. Deny a whole tool batch and confirm no file or resource changed for any
   member. Reject an unknown actor, the wrong organization or environment, and
   a request for more scope, before any side effect.
3. Try the same throwaway bearer credential from an external network. Record
   whether the resource rejects it and which network or workload control did
   so. A valid token accepted from off the host is a replay finding, not
   successful host authentication.
4. Revoke the binding or session before and after issuance. Then try a fresh
   exchange and each REST, MCP and WebSocket route with the old authority. No
   route may refresh, reissue or keep access after revocation.
5. Change the policy generation and expiry, cut JWKS or setup connectivity, and
   confirm denial without starting the real executable or falling back.
6. Retire the work order. Confirm the workspace is deleted, resources are
   closed and credentials are retired. Record application observations
   separately from synthetic verifier and gateway checks.

This plan does not create cloud compute, buy a tenant or make paid model
requests. Leave these results pending in the
[acceptance record](anthropic-acceptance.md) until authorized operators run the
plan.

## Roll back and capture screenshots

To roll back:

1. Stop new binding exchanges.
2. Revoke active derived authority and stop affected work orders.
3. Revert the wrapper and configuration.
4. Remove only the dedicated test resources and environment. Keep unrelated
   organization settings.
5. Restore the previous runner executable and wrapper from the recorded
   version and run the harmless rollback case again.

A failed rollback stays an open pilot item.

No vendor environment or session screenshot, and no real runner capture,
exists yet. It needs a designated sandbox or an agreed pilot. Required
captures: enabled entitlement, environment binding, isolated work-order state,
allowed and denied resource access, external replay result, revocation and
retirement. Never capture token files, environment secret contents, prompts or
raw arguments.
