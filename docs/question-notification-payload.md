# Push notification payload for questions and approvals

This page is for authors of mobile clients and push proxies. It describes the fields in push notifications for approval requests and questions (requests created by the `ask_user` tool).

APNs custom fields are at the root and mirrored in `data` for FCM. FCM
encodes arrays and objects as JSON strings and scalar values as strings.
Boolean readers accept native booleans and case-insensitive strings. New
question and approval messages are data-only on FCM, sent with high priority, so
the app can add the choices or Approve and Decline.

- `type` identifies the event. New requests use `question` or
  `new_approval_request` for compatibility with existing clients.
- `approval_request_id` is the canonical request ID. Requests decided in
  Preloop carry `request_path` (`/console/approval/<id>`). Native apps open
  such requests by ID against their configured instance. When
  `external_decision` is true, the app opens `external_url` when present and
  suppresses local decision actions. These pushes omit `request_path`.
- `account_id`, when present, is the request's account. A native client
  checks it against its signed-in account before displaying or submitting
  a decision. Older notifications can omit it. The API still authorizes reads
  and decisions.
- `request_kind` is `question` or `approval`. Legacy clients can use
  `is_question` and `tool_name` (`ask_user`).
- Question pushes carry `question`, the ordered `question_options`,
  `allow_free_text` and `free_text_only`. Option values travel unchanged.
- `free_text_only: true` means the question has zero choices, allows free
  text and has no form, question items or external decision route. Present
  an inline Reply action and submit its value as `answer_text`.
  `question_options` is `[]` and `requires_open` is false in this case.
- For a locally decided question, `requires_open` is true for forms or
  question items, for more than four choices on APNs or three on Android,
  or when the choices could not fit in the payload. Open the authenticated
  request for these questions and fetch its `question_items` and
  `question_schema`. `has_answer_form` identifies an input schema. If the
  list exceeds the payload budget, `question_options` is omitted and
  `free_text_only` is false, even when `allow_free_text` is true.
- When `requires_open` is false, a nonempty `question_options` list can
  provide inline choices. If there are zero choices and free text is
  disabled, offer no notification decision actions. For legacy payloads
  without `free_text_only`, infer reply-only from an explicit empty options
  list, `allow_free_text: true`, and no open-required, form or external
  flag. Missing options do not imply reply-only.
- APNs question alerts use the base category `QUESTION_REQUEST` (Answer).
  Short lists of two to four exact options keep the legacy
  `QUESTION_<n>_OPTIONS` category so installed clients can still resolve
  positional quick actions. Expanded notifications can display the actual
  option labels. Forms and lists dropped for size use the base category.
- For an approval, `requires_open: false` means the client may offer Approve
  and Decline whatever the `risk_level`. Require an unlocked device, and check
  the current request before submitting. `requires_open: true` means the server
  masked or kept back part of the call, an answer form is needed, or an external
  service decides. Offer only to open the request.
- `shows_whole_call` is on every approval push. It is true only when the title,
  subtitle and body as sent name the tool and hold every argument whole and
  unchanged, with hidden characters written out. Otherwise the first line of
  the body is exactly `Summary only. Open for the full call.`, also in
  `data.body`. A client that writes this line itself checks for it first. The
  field helps to draw the notification. It doesn't replace comparing the
  text with the current request before an approval is sent. Older servers omit
  it, and pushes for external decisions carry false without the line.
- APNs approval categories are `APPROVAL_REQUEST` and, for read-only tools,
  `LOW_RISK_APPROVAL`: register Approve, Decline and Details for both.
  `REVIEW_APPROVAL` and `EXTERNAL_APPROVAL` only open the request.
- Every APNs push with an alert carries `mutable-content: 1`, so an app's
  notification service extension can change the text before it is drawn. A push
  without an alert doesn't.
- The push proxy gets the title, body, `data`, category and thread, not a ready
  `aps`. It builds `aps` itself and has to set `mutable-content: 1` on it.
- The push proxy receives `data_only: true` for requests destined for Android
  and the APNs `category` and `thread_id` for iOS. The proxy must preserve the
  data fields and use the requested delivery mode, category and thread.
- For a failed Android send the push proxy may answer `should_prune: true` when
  the device token is dead. The server then removes the token. Without the
  field, the token is kept.
- For Preloop decisions, taps fetch `GET /api/v1/approval-requests/<id>` even
  when the request is already cached. Use the same authenticated resource
  for pending, answered, declined and expired requests. The detail includes
  `structured_answer` and `approver_comment`. The `/history` subresource
  records actors, times and decision channels.
- The existing approval resolution realtime events identify the request by
  ID. Clients can remove matching delivered and pending request notifications
  when the event reaches them, and reconcile when they next become active.
