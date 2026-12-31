# Frontend Architecture

Editions: Preloop (open source). Contributor documentation for this repository.

The Preloop Console lives in `frontend`. This chapter covers the Lit/Vite/TypeScript stack, directory layout, and the tracker, tools, and cost views.

```mermaid
graph TD
    subgraph "Browser"
        direction LR
        WebApp["Lit Web Application"]
        Shoelace["Shoelace Web Components"]
        WebApp -- Uses --> Shoelace
    end

    subgraph "Build & Dev Tools"
        direction LR
        Vite["Vite"]
        TypeScript["TypeScript"]
        WTR["Web Test Runner"]
    end

    subgraph "Backend"
        PreloopAPI["Preloop REST API"]
    end

    WebApp -- Bundled by --> Vite
    TypeScript -- Transpiled by --> Vite
    WebApp -- Makes API Calls to --> PreloopAPI
    WTR -- Runs Tests on --> WebApp

    style WebApp fill:#aef,stroke:#333,stroke-width:2px
```

## Technology stack

*   **Framework:** [Lit](https://lit.dev/) - A simple library for building fast, lightweight web components. It provides reactive state, scoped styles, and a declarative templating system.
*   **Build Tool:** [Vite](https://vitejs.dev/) - A modern frontend build tool that provides an extremely fast development experience with features like Hot Module Replacement (HMR) and optimized production builds.
*   **Language:** [TypeScript](https://www.typescriptlang.org/) - A statically typed superset of JavaScript that enhances code quality and maintainability.
*   **UI Components:** [Shoelace](https://shoelace.style/) - A set of high-quality, standards-based web components.

Shoelace's theme stylesheets, autoloader, lazily loaded components and icon set are served from the console's own origin under `/vendor/shoelace/`, copied from the installed package by `vite-plugin-shoelace-vendor.ts` (a dev-server middleware plus a copy into `dist/` at build time). Nothing is fetched from a CDN, so air-gapped and egress-restricted installs render fully and the themed components always match the version in `package.json`.

Every module that renders a console custom element imports it. `scripts/check-custom-element-imports.mjs` (run by `npm test`) fails when a Lit template renders an element from `src/components` without importing its module: otherwise the page works only when an earlier route happened to register the element, and a deep link renders it as an unknown tag.
*   **Testing:** [Web Test Runner](https://modern-web.dev/docs/test-runner/overview/) - A tool for testing web applications in a real browser, ensuring that components behave as expected in a live environment. The fleet map also has a Vitest browser suite (`npm run test:fleet-map`).

## Structure

The `Preloop Console` application is structured around a component-based architecture.

*   **`src/views/`**: Route-level views; signed-in console pages are under `src/views/authed/`.
*   **`src/router/`**: Client-side routing (see [Route loading and refreshes](#route-loading-and-refreshes)).
*   **`src/components/`**: This directory contains all the custom Lit components that make up the application. Each component is typically defined in its own file (e.g., `tracker-list.ts`) and may have a corresponding test file (e.g., `tracker-list.test.ts`).
*   **`src/table/`**: The console's list system: the headless `ListTable` model (`@tanstack/table-core`), the `<data-table>` wrapper, and the shared toolbar, pagination and empty/error primitives. See `frontend/src/table/README.md`.
*   **`src/api.ts`**: A dedicated module for handling communication with the Preloop REST API. It encapsulates fetch logic, authentication, and data transformation.
*   **`index.html`**: The main entry point for the application.
*   **`vite.config.ts`**: Configuration for the Vite build tool.
*   **`package.json`**: Defines project metadata, dependencies, and scripts for development, building, and testing.

### Find and Add

The console shell waits for the personal frame choice, membership and navigation
permissions before loading `GET /api/v1/actions`. Add and Find intersect this
catalogue with the forms available in the current navigation. The server supplies
titles, phrases and permitted aliases. The console owns the links. Selecting a
form opens its page and the domain handler checks permission again on save.

A member without directory access can open personal sign-in from Home, Add
or Find. The form reads the member's own connections and available tool sets.
Opening it creates no credential. When the management form is available, the
catalogue shows a single Connect action.

Find sends name searches in the body of `POST /api/v1/console/search`.
The invitation form keeps any draft address in memory until the form closes.
Find sends session searches in the body of `POST /api/v1/sessions/query` and
requests up to eight matches without transcript excerpts. A hosted result opens
its conversation. A runtime result opens its exact session. Switching back,
signing out or changing scope clears the launcher data and cancels pending reads.

The [management bridge](mcp.md#management-bridge) reviews API operations
independently of these menu entries.

### Drafts of open forms

`services/form-drafts.ts` stores what a person typed in `sessionStorage`, so a
draft lives in one browser tab. `controllers/form-draft.ts` connects a form to
it: `begin(target)` returns a kept draft, every update saves the fields that
`read()` names, `setAside()` keeps the draft on close and `finish()` deletes it
after Cancel or a save. New create and edit forms should use this controller.

- A draft names its person, account and the operator acting for them. Nobody
  else reads it. Signing in as another person removes foreign drafts and
  signing out removes all of them. Credentials that cannot name a person store
  nothing.
- A form lists the fields it keeps and leaves its secret fields out. The store
  also drops fields with secret names and replaces values that look like a key,
  token or webhook address. In a condition it blanks what an argument with a
  secret name is compared with. Addresses that carry a query, fragment or user
  information are not kept.
- When a session ends, `signOut()` asks the open form for its address, so
  sign-in returns there. `services/session-end-notice.ts` keeps the reason.
- The flow form and the full rule editor keep their own storage keys. They
  share the owner note, the secret filter and the return address.

`utils/save-failure.ts` holds the sentences for a save without an answer. It
says "Nothing was saved" only when no request can have reached the server.

### Route loading and refreshes

The console uses the in-house router in `src/router` rather than
`@vaadin/router`. `lit-app.ts` keeps public pages available for prerendered
content and loads console components through `console-route-loaders.ts` only
when their routes match. `withLazyRoutes` attaches a `Route.load()` to each
lazy console view so the router fetches the chunk before creating the
element. While that promise is outstanding the loading renderer shows a
pending state; if the chunk fails it shows a failed state with a reload
rather than a blank outlet. New console routes should add their dynamic
import to this registry instead of adding an eager view import.

Overview keeps its initial refresh guard through the deferred data wave while
rendering the first results as before. Realtime refreshes retain at most one
pending follow-up per resource, and background refreshes skip runs while other
refreshes are active.
Overview consolidates its initial reads into two server-owned manifests:
`GET /overview/shell` and `GET /overview/bootstrap`. The latter accepts typed
window boundaries, including a shared instant for the attention rules' rolling
seven- and thirty-day windows. The gateway refresh phase uses a separate fixed four-read subset of the same
bootstrap, without reloading inventory or attention inputs. Neither endpoint accepts caller-selected paths
or methods. Results stream independently as NDJSON, so an available usage
headline does not wait for slower analytics. The browser preserves each input's
HTTP status and runs its existing error handling.

The server dispatches these reads in-process through their ordinary ASGI routes,
with the original caller's authentication and client address. Existing route
permissions, tenant filters and CRUD queries remain authoritative. A shared
per-application semaphore permits at most four internal reads at a time. Each stream admits at most four
reads lazily, so one user does not enqueue the entire page ahead of others;
at most 64 reads may be active or queued across all streams. A thirty-second
deadline includes queue time, and saturation returns an unavailable field.
Disconnection cancels and awaits pending work. This reduces browser round trips,
not database query count. The browser resolver belongs to the current Overview
load and token, is cleared on completion/disconnect, and does not persist data.
Other routes, range changes and requests with custom headers or cancellation
signals keep their normal request path. Older deployments or interrupted
streams fall back to individual reads. Overview also starts the bounded first
news slice alongside the activity feed's newest-day query. This removes the
quiet-account/busy-gateway fallback round trip, at the cost of one speculative
read when the newest day already fills the feed; subsequent pagination keeps
its existing bounds.

The Models catalogue paints independently of request, session, and spend
analytics. Its list request skips executor eligibility, which pickers still
receive. Models and Cost use compact localStorage snapshots keyed by the
verified account, user, permissions, and applicable time window. A refresh
status stays visible until fresh figures arrive. Sign-out clears snapshots.

Agent detail reads identity, session pages and spend independently through
`GET /agents/{id}?lightweight=true`. `include=` returns enriched identity and
recency without historical usage totals (`agent.usage_computed=false`);
`include=sessions` reads the session page without unrelated credentials,
enrollments, identity enrichment or agent usage aggregates. `include=aggregate`
reads one requested-window aggregate. Legacy callers retain the full response.
Identity recency follows the same principal/session attribution as usage totals,
using latest-row reads even while stored-counter backfill is incomplete.

Spend range changes refresh only spend and visible model usage, keeping the
identity and session observer mounted. Resource-scoped realtime invalidations
coalesce while reads are pending; hidden details reconcile when visible. The
session observer owns session interaction loading; the parent supplies its
already loaded session list.

Talk requests `history=delta&history_window=40` for initial and older gateway
event pages. Transcript reads serialize within the selected session, a burst
queues one trailing refresh, and session changes abort the old event request
and ignore stale results. Live refreshes retain already displayed older rows;
pagination resumes from the server offset, never the number of retained rows.
Full event drill-in remains available from the existing detail endpoint.

The Requests transcript retains all loaded events, but renders at most 100 rows
at a time. First/previous/next/last controls navigate that history; search and
copy operate on all matching loaded rows. Focus and recording-follow jumps
reveal their target window. Historical windows retain their first row when
live or older events arrive, and turn derivation is shared only within a render
so detail, activity and optimization changes cannot reuse stale derived data.

The Agents deployment dialog mounts its editor only when opened.
The list retains each agent's last complete subscription estimate during
refreshes and partial reads, visibly marked "previous". It keeps the complete
calculation rather than mixing old subscription pricing with new metered spend.
A computed null subscription block means no subscription traffic; an omitted
block is unavailable. Fresh zero or unpriced results replace the previous value.
These view-local snapshots clear on account cache invalidation and disposal.

#### Reads refused by a busy server

`fetchWithAuth` asks again for a `GET` or `HEAD` that got `503` with
`Preloop-Refusal: dashboard-read` (`src/utils/read-retry.ts`). The server did not
start that read. Other errors and all writes go to the caller at once.

- At most four retries, never sooner than `Retry-After`, with a random spread
  that doubles each time.
- The retry is part of the read. A second caller joins it, and
  `ActivityRefresh` starts nothing until it settles. A passive read that cannot
  join gives way to one already waiting.
- A read with a signal ends with its signal. Any other read ends when its page is
  left, unless it sets `outlivesPage` because it serves the console frame. Signing
  out or switching account ends all of them.

#### Live updates

A live message says that something changed, usually elsewhere. It must never
abort a read in flight. Every page that reads again because of a message uses
one `ActivityRefresh` (`src/utils/activity-refresh.ts`):

- `request()` is for passive activity: at most one read every 30 seconds.
- `prompt()` is for news somebody waits for, such as an approval: at most one
  read every five seconds. Totals and statistics (`totals()`) still wait for
  30 seconds.
- `run()` wraps every read of the list, so messages wait until it has settled
  and a slow server rests for as long as the read took.

A person's own change calls the read directly. Use `ConsolePager.revalidate`
and `ConsoleReadCache.expire` for live messages, and `refresh` and
`invalidate`, which abort, only for a person's change. When a message carries
the new state, patch the row (`ConsolePager.patch`) instead of reading it.
`src/test-helpers/live-reads.ts` checks these bounds for each such page; add
new pages there.

A main page paints its last answer from `ConsoleReadCache` at once and
refreshes behind it. Its first page can also be read ahead of the visit
(`src/console-warm.ts`):

- Resting on a menu link for 80 ms starts the read. Each reader checks the
  page's permission and uses the page's own cache key, so the visit paints
  from the cache or joins the read.
- One read runs at a time. Only the latest link waits, and leaving it, resting
  on another link or changing the scope drops it.
- A refused read ahead does not end the scope. A page that joined it asks
  again and handles its own 403.
- Page modules load while the browser is idle. Data is never read on idle.

Models and Flows show names first: `CursorSource.preview` asks their list with
`include_usage=false`, which the page replaces in place. It is never cached.
The Models endpoint refuses `include_usage=false` with a 422 when the sort,
filter, grouping or count needs usage.

`src/console-repeat-visit.test.ts` checks each main page; add new pages there.

Shell reads that nothing on screen waits for go through `whenQuiet`, after the
page's own reads. `console-reload-notice` offers a reload when the server
serves a newer build than the tab runs. It never reloads by itself.

#### Motion and following

`src/console-motion.ts` holds the one motion for things that open, close or
switch. Its duration and easing are `MOTION` in `src/motion-tokens.ts`, with the
same values as CSS variables in `console-surfaces.css`.

- Render content that opens with `disclose(open, () => html...)`. It leaves the
  page once closed.
- The shell calls `installConsoleMotion()` once. It covers `<details>`, tabs,
  Shoelace overlays, and panels named by a toggle's `aria-controls`.
- Only a person's click or key moves anything. It is instant with reduced
  motion, in Classic, and when the list or table around a row has more than
  2,000 elements.
- Before scrolling to something just opened, wait for `motionSettled(element)`.

`src/controllers/follow-latest.ts` keeps a live log or transcript at its newest
item. Only the reader pauses it. Scrolling back to the end resumes.

### Capability-gated account views (`src/capabilities.ts`, `src/components/capability-extension.ts`)

Views served by an extension plugin (account switcher, subaccounts, access
grants, sharing, tags, usage by subaccount, access rules) are gated on the
`multi_account`, `account_hierarchy` and `abac_rules` keys of `/features`.
Their routes are added to the router only after `/features` reports the
capability (`CAPABILITY_ROUTES` in `lazy-routes.ts`), and pieces of existing
pages mount through `<capability-extension name=...>`, which downloads nothing
without the capability. The client for their endpoints is
`src/hierarchy-api.ts`: a 404 on a collection is "capability off" and hides the
view without a toast, and a 404 on one item is "not found". The endpoint
contract is in `docs/guide/accounts-and-profiles.md`.

### Tracker Detail Page (`src/views/authed/tracker-detail-view.ts`)

The Tracker Detail page is the entry point for issue analytics. Clicking a tracker card in the Trackers list navigates to `/console/trackers/:trackerId`, which shows:

*   **Tracker metadata:** Name, type, connection status, creation/update dates, URL, and scope rules.
*   **Issue Analytics cards:** Conditional links to Similarity, Compliance, and Dependencies views, gated by feature flags (`issue_duplicates`, `issue_compliance`, `issue_dependencies`). Each link pre-filters to projects belonging to that tracker via `?projects=` query parameters.
*   **Projects list:** All projects synced under this tracker.
*   **Issues tab:** Open issues for a selected project, with search and Run implementer on GitHub and GitLab.
*   **Pull requests tab:** Open pull requests (GitHub) or merge requests (GitLab), hidden for Jira. The list is live from the tracker (about a one-minute cache) with Run reviewer, using the same create-from-preset path as the issue implementer.

Issue analytics features are no longer accessible from the main sidebar, they are scoped to individual trackers via this detail page.

### Overview and Attention (`src/views/authed/dashboard-control-plane-view.ts`, `attention-view.ts`)

The Overview (`/console`) leads with five current-state counts (agents, flows, models, tools, need attention), the two gateway endpoints (model gateway and tool firewall), a Usage card (tokens or estimated dollars over one page-wide time range, with global budget rows and the limits dialog), and activity cards. "Need attention" links to `/console/attention`, which lists pending approvals, agents with setup or live-check problems, flows with failed runs, models with gateway failures, budgets over their soft or hard limit, and a stale price catalog. Both views derive their items with `utils/attention.ts` (`deriveAttentionItems`, pure) from the same inputs fetched by `utils/attention-data.ts` (`loadAttentionInputs`), so the hero count and the page agree. Any row except a pending approval can be dismissed ("expected", "snoozed for N days", or "fixed"), and a dismissal is stored server-side against the item's fingerprint: the client's summary of why the item is showing (the latest failed run id, the agent's onboarding, validation and latest-session failure state, the sorted list of unpriced aliases), so the item stays hidden only while that reason is unchanged and comes back by itself when it is not. One marker is deliberately stable: a model with no price at all can be marked unpriced-by-design from the Models list or the model detail page, which stores `model-unpriced:<alias>` against the fingerprint `unpriced:<alias>`. It carries no timestamp, so another unpriced request does not resurface the model; the Models count and badge, and the inbox's "N models unpriced" item, all leave it out until somebody restores it or the model gets a price (which stops the item being derived at all). The dismissals live behind `GET/PUT/DELETE /api/v1/attention/dismissals[/{item_id}]`: reading is open to any account member so the inbox renders the same for everyone, writing takes `manage_agents`, and the console hides the Dismiss/Restore controls (rather than showing buttons that 403) from members without it or against a server that predates the endpoint.

The top of the Attention page is a "Needs you" card (`deriveNeedsYou` in `utils/attention.ts`), cut from the same attention items, so pending approvals no longer have a card of their own (the `#approvals` anchor now points at "Needs you"). It has four lanes, each drawing five rows and counting the rest:

*   **Waiting now:** pending approvals, unchanged rows with their one-tap actions, and human items (approval requests with an `item_kind`) whose asking agent is still waiting (`effective_urgency` `now`).
*   **Decisions:** `decide` items, answered with option buttons or free text. The suggested default is labelled inside its option; when it applies is in the row's meta line. Sorted by due date, then by what the item blocks.
*   **To do:** `act` items (Done, Skip) and `provide` items (a value field).
*   **Answered, not picked up:** approved or declined human items the backend still owes to a later session (the console mirrors the backend's `answer_is_owed`: a `resume` continuation, any applied default, or a `waiting` one whose caller stopped or that the CLI bridge showed in a dialog) and that nobody has picked up. Each row shows the answer, who gave it (`answered_by`, "answered in terminal, unverified", or "default applied …") and the agent's brief, labelled as written by the agent. A row flagged `delivery_stale` can be dismissed through the attention dismissals endpoint.

The card's count covers the first three lanes only: answered items leave a person nothing to do. Approvals keep their red dot; human items use the amber warning dot. When somebody answered first, the row shows the recorded answer instead of an error and keeps it across refreshes until the page is left.

### Sessions list and detail

The Sessions page owns filters, server pagination and the `sessionId`, `sort`,
`q`, `turn` and `artifact` URL parameters. At desktop widths, the observer keeps
its list beside the detail; below 950px, the URL selects either the list or the
detail, with a Back to sessions link. The list footer is slotted into the
observer's scrolling sidebar. The detail header states the session identity,
started time, status and copyable id above the tokens and estimated-cost strip.

Session rows are links with roving focus (Up/Down, Home/End, then Enter).
A skip link focuses the detail heading, and `/` focuses search outside editable
controls. The server orders all matching sessions before paging by last activity,
started time, estimated cost or requests; ranked content search keeps relevance
order. Counts distinguish loaded rows from the matched total, and a pinned deep
link does not inflate that total.

The Sessions page opts into the observer's `serverOrdered` and
`mobileListDetail` properties. Other hosts retain activity ordering and stacked
phone panes. Toolbar actions use a separate slot from the live result count.

In the new console, the session case keeps Live, Replay and Optimize in one
view. Opening Optimize reads the retained turns, prior results and applied
changes. Only Generate starts an analysis. The server scopes each job to the
reader, frozen turn selection and model. Apply rebuilds the proposed settings
and tool access samples under current permissions before accepting the review.
Verification separately requires one-use consent to send the selected recorded
request again. Playback of recorded events makes no model calls.

A hosted conversation opens in Live. The server identifies built-in agent
threads after checking the member and account. Only these threads can mount
the enabled agent panel's activity and dictation controls. Session windows
exchange revision hints and reread the authorized thread. Held calls, reviewed
examples and Undo receipts come from the server. Dictation fills a draft
that the person can edit before sending.

The box at the end of Start hands a person's own words to the panel with
`askPreloopAgent({ fresh: true, send: true })`, the only Ask that is sent
without a second press. Focusing the box or the panel's field also asks the
server for a workspace (`prepareAgent()`), which carries no words. From Send to
the last word the panel shows one line with the server's current step. It
announces the step without the seconds and at most every four seconds, and
reads a streamed answer to assistive technology once, when it is complete.

A held card names who proposed the change and what the agent had read, both
as the server recorded them when it froze the request. It names the first
eight reads and folds the rest. Under
the latest turn the panel also offers the forms the server recorded for a
change the agent may not make. A form offer names a destination from the same
fixed list, the reviewed name of the operation and the kinds of value the
person types. It carries no value and opens through the same checked path as
a suggestion.

The panel can suggest one page or one prefilled draft under the latest
answered turn (`src/components/agent-suggestion.ts`,
`backend/preloop/services/agent_suggestions.py`). The server derives it from
the person's own words, never from the reply, and only when the person holds
the destination's permissions. A suggestion names a destination from a fixed
list and only that form's non-sensitive fields; it carries no address,
identifier, role or credential, and the console resolves the route itself.
Supported today: Home, Inbox, Approvals, Sessions, Audit log, Agents, Flows,
Rules, Models, Tools and People; an invitation with the email filled in (role
left for the person); and Set up review with the repository search and the
trigger filled in (no repository, tracker or model is selected). Opening needs
a press. The panel rereads the conversation and requires the same suggestion
for the same access revision, the shell rereads navigation and the Add
catalogue, an open dialog or form page is replaced only when the person chooses
it in the panel, and the draft is handed over once, in the same session scope. Navigation adds a history entry,
so Back returns. Opening writes nothing; the form's own Save, Send or Enable
and every approval gate stay as they were. Other Add forms, model and server
drafts, and suggestions from the reply itself are not supported. Set up
review is offered for the imperative ("Set up code review for example-org/web
on every update") and for the plain question ("How do I set up code
review?"); any extra word, role, URL or path makes the request unsupported.

An Ask from Find or Start starts a new conversation. Unsent words already in
the field are set aside in memory, newest first, with the conversation they
belong to (at most five; at the limit a new Ask is refused with a notice
instead of replacing anything). Put them back restores the words and their
conversation and sets the current words aside, so it can be undone; Discard
drops one set on request. Asks made before the panel mounts wait in a small
queue, so Asks in the same tick all arrive. Nothing is stored or sent, and a
change of account or person clears the list.

### Console surfaces (`src/styles/console-surfaces.css`, `console-styles.css`)

Every console background comes from one surface ladder declared per theme at document level: `--console-page`, `--console-surface`, `--console-surface-raised`, and `--console-hairline`. Declaring them on the document matters because Shoelace's dark theme is a class on `<html>` that shadow-scoped CSS cannot select, while custom properties inherit into every shadow root. In dark mode the ladder gets lighter with elevation (cards carry no border or shadow; the lightness step is the elevation); in light mode cards keep a hairline and the smallest shadow. Two rules follow from it and are enforced across the views: a depth limit of two (page, then surface: nothing inside a card gets a filled box of its own; rows separate by hairline), and states are tints, not paint (status chips are a 16% tint of their tone with dark ink; solid fills survive only on section count badges and the danger pill of a failed run). Link text and meta text are tested for WCAG AA contrast on all three rungs in both themes (`console-surfaces.test.ts`).

### Page frame of the new console (`src/styles/page-frame.ts`)

Every new-console page opens with one block: breadcrumb (detail pages only),
title and state sentence, actions, tabs, then a `.page-bar` with search, filters
and count. `pageFrameStyles` holds the positions and the one control height;
`view-header` and `console-route-skeleton` draw the same block, so nothing moves
when a page replaces its placeholder. `page-crumb.ts` renders the breadcrumb,
`page-filters.ts` folds filters and sort behind one button on a phone, and
`explained-value.ts` puts the reason for an incomplete figure on the figure.
Links to related pages go in the header's More menu. A new page adds the styles
last in `static styles`. `tests/csp/page-frame.spec.ts` walks the routes at 1440
and 390 pixels and fails when a page leaves the frame.

From 768 pixels up the shell's `.frame-nav-toggle`, the first item of the top
bar, hides and shows the sidebar or the rail. `utils/console-nav-choice.ts` keeps the choice in this browser, and
the shell reads it before its first render. A hidden navigation is inert, has no
width and sets `--console-main-offset` to 0; the page keeps its maximum width and
stays centred. The width moves only after a click, with the console motion
tokens.

### New console frame (`src/views/authed/console-shell.ts`, `src/utils/console-preferences.ts`)

New identities start in New on every installation, including Cloud. The
server saves that preference when creating the person. Joining an account
keeps the existing preference, including an unset choice that opens Classic.
People can switch either way from the person menu (`console-frame-switch`).
The router and shell share one in-memory read of the choice, profile and
features. Only a verified member using New starts the navigation and account
label reads. The opening page can reuse a matching account response once.

After the server confirms the new console, the browser keeps a small hint for
that person and account (`preloop.console.frame`). The next visit opens the
new frame from the hint and confirms it in the background. An answer never
swaps the frame on screen: a saved Classic applies at the next navigation.
Sign-out, another person or account, impersonation and an account without the
new frame ignore or clear the hint, and `ui=classic` always wins. Without a
hint the console waits up to ten seconds, then offers either frame for the
visit. A server that does not offer the choice opens Classic. While the frame
is being selected,
the console shows a neutral loading header. This matters on a direct link to
`/console/sessions`, which opens runtime sessions in the new frame and
conversations in the previous one. Explicit `view=continue`, `view=all` and
session links keep their meaning in either frame.
Switching back from Start or Rollout plan returns to the classic dashboard.

- **Review Inbox** in the person menu (Alt+I) opens pending requests, notices
  and active runs over the current page. Help is in the same menu.
  `GET /api/v1/console/inbox/count` returns a scoped waiting total, the
  decision preview subtotal and the next deadline. The server counts each
  routed source once. The preview uses `inbox=true` to exclude expired
  requests and prior votes. A member can still decline a desktop request
  in Inbox when only another administrator can approve it.
- **Find** (Cmd/Ctrl+K) searches permitted pages, tabs, previous names and Add
  actions locally. It looks up permitted agent, flow, server, model and member
  names and session titles. Selecting a session focuses its title.
  Selecting an action opens its destination for review.
- `GET /api/v1/console/me` reads the frame choice, the revealed sidebar
  entries, the entries moved to More (`hidden`) and Show everything.
  `PATCH /api/v1/console/me` saves sparse changes. **Edit sidebar** in More
  moves a shown entry to More; Pin brings it back. Home, Inbox and Audit log
  always stay. Writes made while impersonating are refused, and those changes
  last only for the session.
- `GET /api/v1/console/me/agent-work` counts the person's own open built-in
  agent conversations and unapplied changes in all their accounts. A switch to
  Classic ends them, so the switch asks first when there are any, or when this
  read fails.
- `GET /api/v1/console/navigation` returns the permitted destinations,
  content indicators, saved account outcomes and a `basis`. A person who can
  set the account up reads `account` evidence; anyone else reads `personal`
  evidence (their own devices, flows, runs and deliveries) and starts with
  Agents, Tools and Sessions. The default approval route every account
  gets does not count as rules. The sidebar can reveal a destination for a
  saved outcome only when the membership can open it. When the Flows page
  is visible, the sidebar also shows Models if permitted, without adding it
  to `revealed`. A group limited to trackers or runners cannot trigger this.
  Moving either entry to More keeps it there until pinned. Show everything
  temporarily displays hidden entries without changing that choice.
  Opening a group's page leaves the group closed. An open group marks the
  current sub-page.
- Settings lists Single sign-on when the plugin is on and the person can
  manage the account. Find also answers to common names for security
  settings (SSO, SAML, 2FA, MFA, passkey, API key, token).
- Start saves choices through `PUT /api/v1/console/outcomes`. Home and
  Rollout plan share `GET /api/v1/console/plan`. A handoff to a new person
  requires a separate invitation and a revision-checked assignment to the
  returned invitation ID. A tab can resume the confirmation using that ID
  and step revision within its original membership and permission scope.
  Acceptance checks the recipient again before changing ownership.
  Handing a step over never grants access: the people search marks who
  lacks it, and a member reading the plan receives only the number and
  title of steps they do not own. The owner can hand a step back to the
  person who gave it, with a reason, from the plan or the Inbox.
  The handoff picker marks the signed-in member, and the member receipt
  shows the current owner from the saved plan. The Audit log resolves
  recorded step and outcome identifiers to their display names.
- Start reads `GET /api/v1/console/plan/preview` (admins only) to show what
  is already in place before anything is chosen. The preview derives
  states and writes nothing; Start gives up after five seconds and offers
  a retry. `DELETE /api/v1/console/outcomes/{choice}?revision=` stops
  tracking one outcome. Nothing set up changes, and owners and skip
  reasons return if the outcome is chosen again.
- On Home, each setup rail can select an existing resource from
  `GET /api/v1/console/plan/targets/{choice}`. The server filters and pages
  choices, then rechecks the resource on save and on every read. Outcome
  selections merge, while changing a target requires the current revision.
  Personal Home uses the signed-in membership for its provider connections,
  assigned tool sets and effective-access examples.
- A plan step opens its dialog on the page that owns it, with
  `plan=<outcome>` in the address (`src/utils/plan-return.ts`). The dialog's
  receipt leads to the next open step or back to the plan. Provider sign-in
  leaves the page, so the outcome is also kept in session storage.
- A finished step stays finished: the plan reads lasting, account-scoped
  evidence (a scanned server, a recorded sign-in). A revoked agent does not
  count.
- `/api/v1/server-requests` holds the servers members ask for
  (`server_request` table). A member reads and withdraws their own requests.
  Deciding needs `create_mcp_servers`. The Inbox shows one row per server.
- The server list is `backend/preloop/catalog/mcp_servers.yaml`. Every entry
  names its publisher, sign-in type, main tools and the day they were checked
  against the vendor's own documentation.
- The Inbox, Home and navigation badge share the routed waiting count.
  `GET /api/v1/console/inbox/count` reports a partial result when a bounded
  source has more rows. Direct links to server findings also work on
  installations that expose them through the optional findings API.
  A plan step handed to a person has its own kind, `steps`, and stands with the
  requests; notices about hand-offs stay `assignments`.
- Dismiss, on each row of the Inbox and Home, under `E` and in bulk, calls
  `POST /api/v1/console/inbox/dismiss` (`src/console-inbox-dismiss.ts`) for rows
  with `can_dismiss`. Rows with `settled` stay out of the shared count and stand
  under "Earlier" (`inbox-earlier`). See
  [agent control](agent-control.md#subsession-supervision).
- A decision the server refused is kept in `src/console-refusals.ts` and shown
  above every page by `refused-decisions` until the person puts it away.
- The router asks the shell through `beforePage` before it builds another page,
  so that the page matches the person's current access.
- Home reads its rows, the notices behind them and the count with
  `GET /api/v1/console/inbox/home`: one evaluation, the same rights and order
  as the Inbox. A part that fails is null and named, and Home asks for it
  alone. With an older server Home uses the separate requests.
- The first Inbox count of a visit waits for the page's own reads
  (`src/utils/after-page-reads.ts`): 150 ms without a request, two seconds at
  most. Until then the badge shows the last known number of this person and
  account. A decision or opening the review reads the count at once. Runner
  notices do not wait.
- `ConsoleReadCache.begin` starts a read for a part that mounts a moment
  later. The part's own `read` joins it or takes its answer.
- Home reads three live sessions once for its "working now" line
  (`src/components/working-now.ts`) and again only when the person returns to
  the page after a minute. It needs `view_runtime_sessions`.
- **All runs** (`/console/runs?group=all`, `src/views/authed/all-runs.ts`)
  pages every run newest first. Sorting by another column orders the loaded
  rows only, and the page says so.
- Emergency stop compares example requests before a resume as evidence. The
  comparison never blocks the resume; the page and the confirmation name what
  was not checked.
- Old addresses keep working. The route table selects the Inbox, Home and
  Sessions views for the active frame before applying aliases.

- In the new frame the shell publishes a `ConsoleSession`
  (`src/console-session.ts`) with a `ConsoleReadCache` scoped to the person,
  account, scope, impersonation and permissions. Changing any of these
  replaces the cache. A token refresh only drops its saved reads. Sign-out or
  a new identity disposes it.
- On Flows the new frame keeps the full table (search, type, status, range,
  sorting, columns, density, cards, selection) and adds a grouping choice
  (`src/views/authed/grouped-flows.ts`). Grouped by preset, tracker, runner
  pool or state, groups start closed with counts from `/flows/groups` and
  `/flows/count`, and open in place with their own cursor. Retired flows are
  listed only when the Retired status is chosen. Pausing, resuming, retiring
  or restoring many flows goes through a work selection
  (`src/components/work-selection.ts`). The server freezes the exact list
  and reports one receipt per flow. Group counts, member pages and selection
  previews share the search, type, status and statistics window. Apply
  rechecks the original group and filters for each batch of frozen IDs.
  Saved presets and shared flows count in the catalogue. The review explains
  why they cannot be paused, resumed or retired.
  The grouped view leaves the flat list idle.
- Flow detail reads the first run, lifetime totals and one page of recent
  cases independently. An individual case can retain a saved estimate even
  when there is no metered flow total. The review cost view only reports a
  per-review average for complete pricing and a nonzero posted count.
- A flow edit previews the proposed configuration against the execution
  owner and tool limits. Review refreshes before the conditional save. The
  server checks the current editor and revision again under the write lock.
- Home keeps outcome targets and personal views within the current membership.
  The six Briefing reads under `/api/v1/console/briefing` return only permitted
  data with explicit units. Inventory pages use the same scope as their counts.

### Tools Page (`src/views/authed/tools-view.ts`)

The Tools page has three tabs. MCP and Native use a summary strip of filterable counts and the shared `list-toolbar`.

*   **Tabs:** MCP (proxied and built-in tools) is the default, restored from `?tab=` or `localStorage`. Native is the agent-source catalogue (Bash, Edit, Write, and others), grouped by agent adapter, with the same sort, ranked search, filter chips and URL state as MCP, below the Native defaults card. Connected clients shows apps using the gateway. The Approval routes link opens the same editor as the links on rules. In Classic, open Audit → Approvals → Approval routes. In the new console, open Inbox → Approval routes. Bookmarks for the old Tools tab and Rules path redirect to `/console/inbox/approval-routes`.
*   **Summary strip:** Clickable counts (total, "N of M enabled", with rules, require approval, unavailable). Each button is `aria-pressed` and toggles a single filter. The count slot is `aria-live="polite"`. Unavailable reasons stay in the tool-row tooltip. "Enabled" means enabled and available on this instance, and the strip and every server header use the same `countTools` helper (`src/utils/tools-organisation.ts`), so the headers add up to the strip.
*   **Servers are the unit:** `tools-editor-component.ts` renders one collapsible section per server. The Tools directory starts with compact server cards, including a link to the connection at `/console/tools?server=<id>`. The detail shows connection status, the creator from the account’s creation audit event when available, the creation date and tool search. Returning to the directory restores its filters. A separate disclosure previews tools inline and remembers the choice for the signed-in user. The Actions menu holds the server commands. Each header shows where the server came from when recorded, its connection state, "N of M enabled" and its rule totals. Your own servers come first (newest first, then by name), then imported ones, then Built-in, which starts collapsed when another section exists. Imported servers are matched through each agent's `managed_mcp_servers`. Those with a placeholder URL, or a loopback URL while the console is served from a public host, are grouped under their agent as unreachable, with one "Remove all". In scoped embeds (flow, API key, agent) the header totals and ordering use the scope's own rules.
*   **Connect a server:** The searchable picker reads the remote server catalog from `backend/preloop/catalog/mcp_servers.yaml`. A successful connection opens a persistent tool-access choice. A server with enabled tools and no active rules continues to show its effective account default. Saving an explicit allow or approval choice writes rules for the displayed tools through the existing bulk rule endpoint.
*   **Inside a section:** Tools are sorted Rules first (default), Name (natural order) or Most used (30-day calls). Unavailable tools fold under one line, and a section lists 25 tools before "Show all N". For longer lists, Show all opens a scrollable window that mounts rows as they approach the viewport. The server list pages 40 servers at a time only above 40 (`SERVER_PAGE_THRESHOLD`, measured at 4× CPU throttle).
*   **Search:** Ranks name prefix, then name substring, then section name, then description. Description-only hits are marked "mentioned in description", matches are highlighted, and sections with a match open (even if closed on an earlier visit).
*   **Toolbar:** Search plus Status, Server, Rules, Route and Sort on `list-toolbar` (behind "Filters" at every viewport width). Active filters also show as removable chips with "Clear all". `/` focuses search, and the arrow keys move between rows. The List/Cards toggle is hidden (`views=['cards']`) until the flat table lands, so a stored view choice cannot change the page.
*   **URL state:** `mcp_q`, `mcp_status`, `mcp_server`, `mcp_rule`, `mcp_workflow`, `mcp_sort`, `mcp_open` and `mcp_closed` (and the `native_*` equivalents) keep search, filters, sort and open sections across reloads and shared links.
*   **Import/Export:** Full configuration export/import as YAML.
*   **Key components:**
    *   `tool-list-item.ts` expands a tool and shows its enabled state and rule summary.
    *   `tool-rule-ladder.ts` shows first-match order and the fallback. Drag a rule or use Alt + Up or Down to change priority.
    *   `views/authed/tool-rule-page.ts` shares scope, conditions, decision and review across Tools, Policies, approvals and Fleet activity. Each step has a URL. Breadcrumbs and browser history keep the draft. Scoped overrides use the same component inside the owning form.
    *   `rule-call-preview.ts` replays recorded calls against a draft when policy simulation is enabled and the viewer has `view_policies`. For multiple tools, only the expanded tool runs a preview.
    *   `approval-workflow-dialog.ts`: Dialog for creating/editing approval routes.
*   **Access rule UI semantics:** Actions use semantic icons and colors, Deny (red, `x-octagon-fill`), Require Approval (blue/primary, `shield-lock-fill`), Allow (green, `check-circle-fill`).

### Cost Analytics Area (`src/views/authed/cost-*`)

The Console exposes a dedicated Cost section (`cost-view.ts`, sidebar "Cost") rather than scattering spend data across gateway, sessions, and settings pages. The shared frontend renders both OSS and Enterprise panels, gated by feature flags returned by the API (`billing`, `model_price_overrides`, `session_optimization`).

Core open-source subviews:

*   **Overview:** Date-range spend, token volume, request count, budget utilization, and budget-health cards, with sortable Agents / Tools / Sessions / Users tabs.
*   **Breakdown:** Groupable tables and charts by model, provider, managed agent, runtime session, flow, API key, and user, backed by `/api/v1/cost/*` and `GET /api/v1/tools/stats` (per-tool call counts, schema-injection token estimates, and spend attribution).
*   **Budgets:** OSS surfaces account/flow gateway limits and burn-rate health; budget policies support notification recipients (`notification_user_ids`, `notification_team_ids`). Enterprise billing plugin owns scoped budget policy CRUD, enforcement, and notification workflows.

Preloop Enterprise feature-flagged subviews (supplied by the Enterprise billing plugin, not part of this repository):

*   **Pricing:** Per-account model price overrides for input/output/cache tokens, fixed request costs, currency, effective date, and provider-specific metadata.
*   **Session Value:** LLM-generated summaries that explain what happened in a session, whether the outcome appears worth the spend, and which expensive attempts failed or retried.
*   **Optimization:** Recommendations for cheaper model routing, prompt compaction, caching, batching, retry suppression, or policy changes.
*   **Forecasting & Anomalies:** Burn-rate forecasts, unusual spend detection, alerts, chargeback/showback, and export workflows.

## Live session supervision

Live session supervision uses shared Lit state and tool/approval cards across
Talk, Conversation and Transcript. Gateway starts and accounting completions
share a per-request identity; captured OpenAI, Responses and Anthropic tool
metadata has a 64 KiB aggregate bound and follows capture/redaction policy.
Agent detail uses independent identity, session-page and spend reads; Talk uses
bounded delta history and coalesced refreshes. Sidecars stream the open turn's
reply as numbered `session_progress` deltas (merged to four a second, throttled
per session on the server, scoped to the owning account and runtime session);
Talk appends them to a live bubble and re-reads the thread only on a sequence
gap or turn end. Sidecars that send no deltas keep the refresh path. See [frontend read contracts](#route-loading-and-refreshes).
Approval REST queries combine account and runtime-session scope, and websocket
approval payloads pass the same permission boundary before delivery. See
[Runtime sessions](../guide/concepts/runtime-sessions.md#following-live-work-and-decisions).

## Console edit permissions

Edit controls use the cached user profile with three distinct states: a null
permission list means no access control applies (core, or disabled checks),
an RBAC list grants only named actions,
and an unresolved or failed profile disables edits. Budget components also accept
`readOnly` to display limits without add/edit/delete actions. Models use separate
create/edit/delete grants; user actions use `manage_users`, invitations use
`invite_users`, and team actions mirror the endpoint's create/edit/delete/manage
permissions. Backend authorization remains the enforcement boundary.

## Console list defaults

At 1440x900, the default content of the five remaining list pages in #1585
fits within three viewports. Audit requests 25 events per page, retaining
explicit URL and saved size choices. Tools shows ten tool rows or collapsed/empty server
headers per page across MCP and native groups. New Flow shows five catalog
presets and ten searchable allowed tools per page, preserving selections
across pages. Its allowed-tool section starts closed. Gateway session usage,
provider headroom snapshots, and the Plan feature comparison open on request;
the Gateway and Plan disclosures remember the reader's choice.

## Console list filter URLs

Sessions, Audit, Approvals, and Tools apply filter changes as they are committed;
text searches debounce typing. Filters use `replaceState` while preserving
unrelated deep-link parameters and the URL hash. Sessions stores `source_type`,
`status`, `has_artifacts`, `range`, `from`, and `to` beside its existing search
and session selection fields. Audit repeats `event_type`/`outcome` for multiple
values and stores tool/date/cost fields under their API names. Approvals stores
`status`, `tool`, and `q`, retaining its latest-100 browser filtering model.
Date strings from shared links are validated before timestamp conversion.

Tools stores independent MCP filters as repeated `mcp_status`, `mcp_server`,
`mcp_rule`, `mcp_workflow` plus `mcp_q`, and native filters as `native_agent`,
`native_rule`, `native_q`. The `tab` parameter selects the visible tab without
discarding either filter set. Successful initial loads, including empty catalogs,
retain mounted content during subsequent background refreshes.

## Console accessibility

Console metadata uses the shared `--console-meta-color` token, whose contrast
against the console surfaces is tested in both themes. The frontend test command
checks source text colors and programmatic names on native and Shoelace controls.
Placeholder text alone does not name an input.

The console sidebar uses native navigation lists, links with `aria-current`, and
expandable `details` groups. After a successful route change, the shell focuses
the new view heading and announces its title; initial page load does not move
focus. The shared `ConsoleStatus` controller supplies hidden polite status regions
for asynchronous authenticated views, and the approvals view announces new live
requests without moving keyboard focus. Empty capability-gated views stay silent.

Resource detail headers use the shared `resource-access-panel` for compact Access
and Tags controls. Sharing requires the server's `resource_sharing` capability
and a supported model, MCP server, or managed-agent kind; hierarchy alone never
advertises sharing. Flows, policy baselines, and runner pools retain independent
`abac_rules` tag controls. Editors use persisted drafts with explicit Save/Cancel,
an anchored desktop popover in the browser top layer, and a phone dialog. Model
metadata controls mount only after ownership is known; global provider models
without an account do not expose unsupported Access or Tags endpoints. Account defaults describe policy
configuration, and sharing summaries describe intent rather than effective access.
Sharing targets reference existing sharing permits. The independent
`resource_access` capability adds People & teams, applied-rule provenance and
conditional explanations on supported resources, including accounts without
subaccounts. Local action gates and their designated UUID-targeted permits use
server preview tokens and document versions before Save; drafts survive conflicts
and rebase only on an explicit reload. Sharing saves remain a separate operation.
The shared visual rule form preserves advanced selectors/conditions as complete
YAML and keeps inherited rules read-only. The account-wide builder uses per-rule
versions and distinguishes additive permits from restrictive gates; account-mode
changes use their separate policy-only preview API. Explanations identify RBAC
and runtime ceilings rather than promising final effective access.


The optional ticket-readiness observer uses account-scoped immutable policy and gate-evidence records, historical first-ready series, durable per-PR leases and round-robin reconciliation. Its credentialed fetch and offline object-only Git probe run in separate constrained containers. Reporting labels configured-policy coverage explicitly and preserves existing cycle-time intervals; see [sampled ticket readiness](../guide/ticket-readiness.md).
