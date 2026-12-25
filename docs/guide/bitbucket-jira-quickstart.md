# Jira and Bitbucket Cloud pilot

Use Jira Cloud for tickets and Bitbucket Cloud for code. In this pilot,
Preloop triages a Jira issue, implements it after you label it, opens a
Bitbucket pull request, and reviews the result. A trusted reviewer's feedback
can start a repair on the same branch. A person approves and merges.

You need a running Preloop instance, a Jira project, a Bitbucket repository
with a default branch, and an AI model with working credentials for the
presets. Use a project and repository reserved for the pilot.

## 1. Sign in and check the instance

On a fresh self-hosted installation, sign in with the first user created by
the installer or create it using the printed setup link. The setup link grants
instance administrator access to the first owner. Sign in and add a model in
**Settings > AI Models** before cloning presets.

- **API.** To claim with the setup token, send `username`, `email`, `password`
  and `bootstrap_token` to `POST /api/v1/auth/register`. Use an alphanumeric
  username. For authenticated steps below, send a Preloop API key as
  `Authorization: Bearer <preloop-api-key>`. Use `POST /api/v1/ai-models`
  to add a model through the API.
- **Licence.** On a licensed self-hosted installation, check
  `GET /api/v1/licence/status` using an administrator's credentials. If an
  existing self-hosted owner receives 403, the server operator can run
  `docker compose exec api python scripts/manage_superusers.py promote <username>`
  from the installation directory. For a native install, run the Python
  script directly in the server environment.
- **Email.** If the pilot uses email verification, invitations, or approval
  mail, configure SMTP and send a test invitation. A provider rejection is
  shown with the provider's message. For an unverified sender, verify the
  configured `SMTP_FROM` identity with the provider, then use **Resend invitation**.
  Through the API, use `POST /api/v1/invitations` and inspect `email_error`.
  Retry with `POST /api/v1/invitations/{invitation_id}/resend`.
  [SMTP setup](../operations/installation.md#email-smtp)

## 2. Connect Bitbucket Cloud

In **Trackers**, add Bitbucket and select the pilot repository. Use **Connect
Bitbucket** when it is offered. Otherwise, add a Bitbucket API token and
the Atlassian account email. Give the token the repository, pull request,
and webhook scopes in the tracker guide. Wait for sync and confirm the
repository and webhook appear in Preloop. [Bitbucket Cloud tracker](bitbucket-tracker.md)

**API.** Check `GET /api/v1/features`. When `bitbucket_cloud_oauth` is enabled,
use the browser to grant access. To use a token, send the
[Bitbucket tracker body](bitbucket-tracker.md#add-the-tracker) to `POST /api/v1/trackers`.
Save the returned tracker ID.

## 3. Connect Jira Cloud

In **Trackers**, add Jira. Use **Connect Jira** when it is offered and select
the Jira site if prompted. For API token authentication, enter the Jira site
URL and the Atlassian account email. Include the pilot project in the tracker's
scope. A project inclusion also selects its site.

**API.** When `jira_cloud_oauth` is enabled in `GET /api/v1/features`, use the
browser to grant access. For the token path, send the
[Jira tracker body](jira-tracker.md#api-token-auth_type-api_token) to
`POST /api/v1/trackers` with the email in `config.username`. Save the returned
tracker ID.

Both trackers sync after creation. To request another sync, use
`POST /api/v1/trackers/{tracker_id}/sync`. Find each tracker's organization
with `GET /api/v1/organizations` and list the synced projects with
`GET /api/v1/projects?organization_id=<organization-id>`. Keep the Preloop
project IDs for the Jira project and Bitbucket repository. If Jira shows
**Manual webhook required**, use the URL, secret and events in the tracker
details to create the webhook in Jira. The same instructions are available
in `jira_manual_webhook` from `GET /api/v1/trackers/{tracker_id}`.

## 4. Bind the Jira project to the Bitbucket repository

On the Jira tracker's page, open the pilot project's details (**…**), choose
**Repository**, pick the Bitbucket repository and save. The flow editor offers the same choice
for a Jira trigger with git clone turned on.

**API.** Send `PUT /api/v1/projects/{jira_project_id}/repository-binding` with
the body below. Other project settings stay as they are. The repository path
and tracker ID identify the synced Bitbucket repository.
[Repository binding guide](flows/jira-repository-binding.md)

```json
{
  "repository_bindings": [
    {
      "tracker_id": "<bitbucket_tracker_id>",
      "repository": "example-workspace/pilot",
      "base_branch": "main",
      "default": true
    }
  ]
}
```

## 5. Clone the three presets and set their triggers

Open **Flows**, clone the presets, and select the tracker and project for each
one. Clones start disabled. Set the implementation trigger's **Labels**
condition to `agent-ready` and leave its git clone enabled with an empty
repository list so it uses the Jira project binding.

| Preset | Tracker and project | Trigger |
| --- | --- | --- |
| Issue Triage Assistant | Jira pilot project | Issue opened and issue updated |
| Automated Issue Implementation | Jira pilot project | Issue labeled, with `agent-ready` |
| Pull Request Reviewer | Bitbucket pilot repository | Pull request opened |

**API.** List `GET /api/v1/flows/presets` and find slugs
`issue-triage-assistant`, `automated-issue-implementation` and
`pull-request-reviewer`. Clone each with
`POST /api/v1/flows/presets/{preset_id}/clone`. Update each clone with
`PUT /api/v1/flows/{flow_id}`. Use the tracker UUID for
`trigger_event_source`, and the synced Preloop project UUID for
`trigger_project_ids`. For implementation, send:

```json
{
  "trigger_event_source": "<jira_tracker_id>",
  "trigger_project_ids": ["<jira_project_id>"],
  "trigger_event_types": ["issue_labeled"],
  "trigger_config": {"filter_conditions": {"labels": ["agent-ready"]}}
}
```

For triage use `["issue_opened", "issue_updated"]` and the same Jira IDs.
For the reviewer use `["pull_request_opened"]` and the Bitbucket IDs.
You can add `pull_request_updated` to review new commits on existing pull
requests. If a legacy flow used `jira` or `bitbucket` as its source,
`config_warnings` names the IDs you can use.

## 6. Configure verification, review policy and feedback

Before enabling implementation, give it a repository verification profile.
The new flow form asks for a first test or lint command.
Keep verification mode set to `gate`. Start with the preset's profile,
preserve its universal checks, and add path rules and runnable checks for
your repository. For example, a rule with `path_globs: ["src/**"]` might run
`python -m pytest -q` on a Python repository with pytest available in the
runner. Choose the real repository's command and make its dependencies
available to the verifier. Keep the refusal for paths you have yet to cover,
or configure a runnable fallback test suite for them. If a run stops at
`repository-profile-required`, save checks covering its changes and retry it.
[Verification profile fields and example](flows/automated-issue-implementation.md#the-verification-gate)

Add `.preloop/review-policy.md` on the Bitbucket repository's default
branch if you want repository-specific review rules. In the implementation
flow, enable **Continue implementation after PR review or CI failure** and add
a Bitbucket username, account ID, or UUID for a reviewer you trust. If CI
statuses gate the repair loop, set their exact Bitbucket status keys in
`required_checks`. Bitbucket's option to reset approvals controls what
happens to approvals on new commits. The pull request author's approval
cannot satisfy Bitbucket's required approvals. [Durable implementation feedback](flows/durable-implementation-feedback.md)

**API.** Read the clone with `GET /api/v1/flows/{flow_id}`. Send
`PUT /api/v1/flows/{flow_id}` with the complete existing `git_clone_config`
including your changes under `verification.profile`. Send the complete
`agent_config` with `feedback.enabled: true` and the reviewer identities in
`feedback.trusted_reviewer_ids`. The update replaces each nested object you
send. After saving, enable all three flows in the console or send
`{"is_enabled": true}` to each flow's update endpoint.

## 7. Run the first code ticket

1. Create a small Jira issue with acceptance criteria and leave it unlabeled.
   Open the triage execution and check the assessment and readiness on the
   Jira issue.
2. When you're satisfied, add `agent-ready`. On later tickets you can set
   `agent-ready` at issue creation to start implementation immediately.
3. Watch the implementation execution. When verification passes, check the
   Bitbucket pull request and the comment and remote link on the Jira issue.
4. Check the reviewer verdict, inline comments and any configured build
   status. From a trusted reviewer's separate account, comment or request
   changes to confirm a continuation pushes to the same branch.
5. Approve and merge in Bitbucket.

**API.** Create the ticket with Jira's `POST /rest/api/3/issue`. Find a valid
issue type ID with `GET /rest/api/3/issue/createmeta/PILOT/issuetypes`. Include
the acceptance criteria in the issue description and fill any additional
fields required by your Jira project.

```json
{
  "fields": {
    "project": {"key": "PILOT"},
    "issuetype": {"id": "<jira_issue_type_id>"},
    "summary": "Validate the export format"
  }
}
```

Add the label with `PUT /rest/api/3/issue/{issueKey}` and
`{"update":{"labels":[{"add":"agent-ready"}]}}`. To start implementation on
creation, include `"labels": ["agent-ready"]` inside `fields`. In Preloop, check
`GET /api/v1/flows/executions?flow_id=<flow_id>` and open
`GET /api/v1/flows/executions/{execution_id}` for the status and error
details. Both Jira and Bitbucket provider events must reach the instance.
The console's API endpoints are under `/api/v1`.

## 8. Optionally connect Claude Code

Run `preloop login --url https://preloop.example.com` and
`preloop agents onboard "Claude Code"`. On a fresh installation, onboarding
creates `~/.claude/settings.json`. To use the API from an IDE without CLI
onboarding, configure the [MCP endpoint](getting-started/connect-mcp-client.md) with a Preloop API key.
The `create_pull_request` tool accepts a synced Bitbucket repository URL or
`workspace/repo`, a title, and the names of two existing remote branches.
