# Tool sets

A tool set groups tools from selected servers and can add its own rules.
Your assignments limit what you can call through every endpoint.
A support set might allow reading issues and posting replies. An
investigation set might allow read-only searches across several servers.

## Choose a tool set

In the New UI, open **Tools → Tool sets**. Choose **Create tool set** or
open a saved selection by name. Use **Who uses this tool set** to review
an assignment. **Open Tool sets** in Connection setup leads to this directory.
Choose **Continue connection setup** to return to the same service. This
guide offers enabled sets of individual tools from that service. It excludes
whole servers and built-in tools. Expand an enabled set to copy its
endpoint or choose **Connect an agent**. Turn on
[Discovery mode](external-mcp.md#discovery-mode-for-agents) to use the
same limit with on-demand tool search. In either interface, selecting
**Custom agent or any MCP client** starts [managed registration](framework-agent.md)
with the chosen set. An account administrator must confirm the assignment.

Check the selected endpoint and **Your connections** before copying the
instructions. Direct and team assignments still limit which tools you can use.
If the selection disappears or access changes, refresh and choose the intended
set again.

In the Classic UI, use the tool set switcher.

1. Open **Tools**. The **Tool set** switcher starts at **All tools**, the account endpoint.
2. Choose **+ New tool set**. Enter a name, optionally select **Read-only**, and pick individual tools or whole servers. The name supplies an endpoint slug, which you can edit under **Tool set settings**.
3. Review the count and expand **Excluded tools** to see why a selection is unavailable. Choose **Create tool set**.
4. Choose **Connect an agent** to copy the selected tool set’s setup command or URL. For example, the Support tool set is available at `https://example.com/mcp/v1/sets/support`.

The [built-in tool prefix](external-mcp.md#prefix-built-in-tools) changes
the names clients see on set endpoints. Membership and rules continue to
use the original tool names.

## Add rules to a tool set

**Read-only** requires a positive server read-only hint. A search tool without
one is excluded. On an execute tool with a configured inspection profile,
Preloop checks the submitted code before each call. Only verified reads pass.
Writes and uncertain code are refused even if an account rule would ask for
approval. A later scan updates the selection.

**Reads run, changes need approval** allows hinted reads and verified code
reads through the set. Other calls need approval, including newly discovered
tools on a selected server. For an individual execute tool, you can also deny
deletes and require approval for other writes. Without an inspection profile,
conditional presets require approval for every call.

Account rules still apply. A set uses the default route when there is no
stricter account rule. Without a route, a call that needs approval is blocked.
Every enabled set includes `get_approval_status` for the caller’s own held calls.
It checks ownership before returning status or results and rechecks access
before replay. Starting a new request with `ask_user` or `request_approval`
requires access to that tool. When a rule asks for approval of one of these two,
the person gets the question itself, not a request to allow it first. It goes to
the route named in `approval_route`, else to the account's default route. A deny
rule still refuses the call.

## See your assignments

In New, open **Tools → Tool sets** to see direct and team assignments.
In Classic, open **Tools** and look under **Your tool sets**.

### What you can call

In New, open **What you can call** from Tools or Connection setup. In Classic,
the Tools list starts on this view. Only tools shared by all your assigned
sets appear.
**View full account catalogue** shows the other tools your role can see.
**Connect an agent** includes the selected endpoint. When several sets apply,
using any one of their URLs still enforces the intersection. In the New UI,
open **Agents → Connections** to check member, team and client limits.
In Classic, open **Connected clients**.

Policy YAML includes the `tool_sets` section. Members and rules refer to
servers by name and tools by upstream name. Import updates matching slugs
and preserves their assignments.

## Give access

In the New UI, choose **Tools → Tool sets → Give access**, search for
**Give access**, or open `/console/tools?setup=access`. An account administrator
can choose a person or agent and an existing set or individual tools. For a new
set, **Create tool set** saves the selection without assigning it. Review the
proposed changes and **What this allows** for an existing caller or invitee.
A new agent has no effective-access result until it exists.

**Apply** confirms the reviewed plan. An invitation grants nothing while
pending. The selected tool set takes effect on acceptance. Each person still
connects their own account to each upstream server. An agent receives a
dedicated credential limited to the selected set. Copy it from the result.

After a partial failure, review the current limits again before retrying.
**Revoke** removes the added role, invitation or credential. The current tool
limit stays in place. Use **Review previous assignment** to check an earlier
limit before restoring it.

### Classic UI

On **Tools**, choose **Grant access**, or open `/console/tools?setup=access`. Pick a person or an agent, then an existing tool set or individual tools for a new one. For a new tool set you choose between strict read-only and reads allowed with changes requiring approval, which covers built-in tools too. Whole servers and built-in tools need their own checkbox. Before anything changes, the wizard lists every step and shows which tools are included or excluded, and why.

- **Person**: pick a member or invite an email address with an explicit role and an optional team. An invitation stays pending and grants nothing until it is accepted. Assign the tool set after the person joins. Everyone on the tool set shares its policy, while each person connects their own account to each upstream server.
- **Agent**: pick an agent or register one. The wizard creates a dedicated credential, limits it to the tool set and shows the credential once, along with the endpoint. If the credential cannot be limited, it is revoked and not shown. No model configuration is needed.

A failed step can be retried without repeating the steps that already succeeded. **Revoke** removes what the grant added: the credential, the invitation or a newly added role. If the grant replaced an earlier tool set assignment, the plan says so and **Revoke** restores it. Otherwise the new assignment is kept, because removing it would widen access.

## Enforce the limit for a caller

Open **Who uses this tool set** to assign an API key, sign-in client, member, team,
or agent. Member assignments apply to their clients and team assignments follow
current membership. When several assignments apply, each must permit the call.
A [custom agent](framework-agent.md) can receive its assignment during creation. Its **Agent credentials** card also lets administrators assign a tool set to an individual agent key.

In New, open **Agents → Connections** and choose **Change tool set** on the
key or signed-in app. In Classic, choose the key's **Tool set** under
**Settings → API keys**. For a signed-in client, use **Tools → All tools →
Connected clients**. A connection belongs to one signed-in member and client
registration. Its binding survives token refresh and signing in again.
Consent through a tool set URL selects only the endpoint. An administrator
assigns the binding separately.

A bound key is a tool credential. Use it with MCP or with `POST /api/v1/tools/{tool_name}/exec`, which accepts the tool arguments as a JSON object and returns the MCP response envelope. Use your console login for account administration. The CLI’s `preloop tools exec` uses MCP directly.

A bound key or sign-in client sees the same tool set at the account endpoint. Selecting another tool set returns a “Tool set unavailable” error. A refused call appears in the audit timeline with reason `tool_set_denied`. Remove an assignment to release its limit. Other assignments continue to apply.

## See what happens when an agent calls a tool

In the new console, open **Tools**, then a server. Each tool shows what the
account's rules do before you choose a caller:

| Outcome | Meaning |
|---------|---------|
| Allowed | Every call goes through. |
| Needs approval | Every call waits for a person. The approval route is named. |
| Blocked | No call goes through. |
| Depends | A condition, or a rule for some callers, decides. The sentence says which, and **Open rule** shows it. |

Tools are grouped as Reads, Changes and Not marked from the hints the server
sends. Preloop does not check those hints.

### Treat as read

When you add an agent under **Agents → Add an agent**, a tool that is not marked
waits for approval on every call. If you know that it only reads, choose it under
**Treat as read**. The agent then runs it without approval. No tool is chosen
for you, and the choice applies to this agent only.

The choice ends when the server later marks the tool as a change: its calls
are then refused. If a mark changes while you are adding the agent, the tool is no longer chosen
and the dialog names it.

**Allow**, **Ask** and **Block** change one tool after you confirm, with
**Undo** beside it. On a group they first list every tool that changes. A tool
whose rules are conditional, or that has more than one rule, is left as it is:
open its rule instead. Changing needs the same permission as saving a rule.
With only **View policies** and **View tools** the change becomes a proposal
for review, for up to 100 tools at a time.

A tool set or an agent's own settings can still narrow a call. **Test a call**
opens the preview below with the tool filled in. Nothing runs.

## Preview effective access

In New, open **Agents → Connections** at `/console/agents/connections`.
For administrators, **Test a call** shows what the
MCP endpoint would decide for one member, agent or sign-in client calling one
tool with sample arguments. **Test a call** on a client row selects that client.
The result is **Allowed**, **Held**, **Refused** or **Cannot tell yet**.
It names the controlling check, the tool set assignments (including sets a
client inherits from its member or teams when it has no binding of its own),
the Preloop and upstream credential type, and the approval route a held call
would use.

The preview runs the runtime checks in order: membership or agent state, the
tool and its server, the intersected tool sets, tool enablement, upstream
connection selection, sensitive-data rules and access rules, including
agent and signed-in client restrictions. It never calls the upstream tool, records an audit event,
starts an approval or returns argument values or credentials. A rule that cannot
read the arguments it needs makes the result **Cannot tell yet**, never
**Allowed**.

Only account administrators can preview, and every member, agent, server and
tool set must belong to the same account.

A screen that edits a tool set can preview unsaved settings through
`POST /api/v1/effective-access/preview`. A proposed set applies the same
server-ownership and inventory checks as saving it, and replaces that set's
saved settings for the preview only. With `assign`, the preview treats the
subject as directly assigned to the set in place of its current direct
assignment. A proposed result is labelled **Proposed change, not saved**.

The preview cannot know what the upstream service will allow. Upstream
permissions, OAuth scopes and grant introspection are checked only when a call
runs. Sensitive-data rules that need a classifier show **Cannot tell yet**,
because the preview does not run the classifier. Servers shared from another account, and their owner's rules, are not
previewed.

## Change or retire a tool set

Disabling a tool set leaves its callers bound and gives them an empty tool list. A newly discovered tool joins a whole-server selection automatically. Removing a server removes its memberships. A successful rescan removes individual selections for tools that vanished. To delete a tool set, remove all its assignments first.

## Policy assistant

See [Manage policy over remote MCP](management.md) for all six opt-in management tools, credential binding, audit search, simulation and human review.

## Who signs in to an upstream server?

With **Shared connection**, members with access use the account’s saved
credential. The server form shows which account shares it. With **Each member
signs in**, the discovery connection lists the tools and members connect
separately to call them. Both modes enforce each caller’s permissions, tool
sets and approval rules.
