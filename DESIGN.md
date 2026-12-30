# Dedicated keys on a per-member OAuth server

One MCP server owns the tool inventory, rules, approvals and tool sets.
The server’s OAuth grant lists tools. The gateway chooses a credential for
each call after resolving the authenticated principal.

| Caller selection | Credential sent upstream |
| --- | --- |
| Member or interactive client | The member’s OAuth access token |
| Assigned member with consent | The selected member’s OAuth access token |
| Dedicated account | The caller’s confirmed OAuth grant |
| Dedicated API key | The caller’s restricted key in the server’s agent key header |
| Missing, incomplete or rejected grant | No call |

## Storage and replacement

A service assignment without a token starts the existing OAuth flow. With a
token, the CRUD layer encrypts the key on the caller’s connection and sets
`is_service_key`. The flag defaults to false for existing grants. The console
reads the method without opening the encrypted credential. A member cannot
submit a key on an OAuth server.

Replacement deletes the previous assignment, grant and pending authorization
transactions under the server lock. A late OAuth callback cannot replace a key.
Disconnect also removes the caller’s authority. Neither operation revokes a
member’s personal grant.

## Dispatch

`agent_key_header` defaults to `Authorization`, which uses Bearer authentication.
A custom name such as `X-API-Key` sends the raw key. Changing this field advances
the server grant revision so an in-flight call must pass the dispatch check
again. Existing provider connections remain valid.

The gateway uses the selected credential for grant introspection when configured.
Only OAuth grants enter the refresh flow. A rejected key requires replacement.
Tool-call audit metadata records `agent_owned` or `key_owned` and
`credential_kind` of `key`. Policy exports include the header name and exclude
caller credentials.

## Batch amounts at approval

The decision shows the item count, total when safe, highest amount and a
wrapping list of distinct amounts. Equal values share a count. The item link
opens the row containing the highest value. Above 30 distinct values the list
keeps the highest 29 and the lowest, and names the number omitted. The summary
can scroll independently so the decision stays reachable on small screens.

New, Classic, Inbox and session cards use `approval-batches.ts`. Chat cards use
the same rules in `approval_batches.py` after the channel has filtered the
arguments. Chat previews reserve room for the decision and shorten the list
by whole amounts. A withheld request body stays withheld.

Both helpers read decimal strings and numbers without currency conversion.
A total requires a readable amount for every item, a single field and the
same explicit or inherited unit. Minor units keep their field name and scale.
For mixed fields or units, extrema refer to the raw numbers. Unreadable items
are counted separately. Masking an unrelated memo leaves the total available.

## Personal notifications

New and Classic use the same channel controls. Keep the saved switch, the
connection state and the test for that destination together. Test feedback
is text in a live status region and never includes credentials or an address.
For a queued webhook test, link to the delivery log.

The account, route and flow editors share a disclosure for notification
order and timing. A blank time inherits. Zero sends immediately. Name the
inherited scope beside each field and show a warning for disabled categories
even when the disclosure is collapsed. Changing an alert never changes how
long a person can answer or which answer is allowed.

Show receipts below the question or call, before the detailed history.
Use short text labels so a reader can distinguish pending, accepted, failed,
off and disconnected without relying on color. Only the viewer sees their
personal destinations. Account owners can see when nobody was reached.

## Reviewing a note for all agents

In New and Classic, the request page shows the account-wide effect first,
then the agent's reason and both complete notes. The reason and note are
untrusted plain text. The comparison uses the console's line diff and
makes hidden direction controls visible. Removed lines have a minus sign
and inserted lines have a plus sign. Unchanged lines stay in both versions.
An empty replacement says explicitly that it removes the note.

Slack opens both texts and the reason in its approval form. Decline works
directly. Other linked chats keep their usual actions. Summaries link to the
full request. Shared messages without identity and incoming webhooks only
link. A vote requires a routed member who can manage tools.

The server applies the proposal when the last required vote arrives, even
after a disconnect. The account and request locks cover the revision check,
the write, the audit and the stored result. A concurrent change requires a
fresh review, even if the note has since been restored. The reviewer and
agent see the same outcome.
