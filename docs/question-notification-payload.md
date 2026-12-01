# Request notifications

APNs custom fields are at the root and mirrored in `data` for FCM. FCM
encodes arrays and objects as JSON strings and scalar values as strings.
Boolean readers accept native booleans and case-insensitive strings. New
question messages are data-only on FCM so the app can add the actual choices.

- `type` identifies the event. New requests use `question` or
  `new_approval_request` for compatibility with existing clients.
- `approval_request_id` is the canonical request ID. `request_path` is
  `/console/approval/<id>` on the sending instance. Native apps should open
  the request by ID against their configured instance.
- `account_id`, when present, is the request's account. A native client
  checks it against its signed-in account before displaying or submitting
  a decision. Older notifications can omit it. The API still authorizes reads
  and decisions.
- `request_kind` is `question` or `approval`. Legacy clients can use
  `is_question` and `tool_name` (`ask_user`).
- Question pushes carry `question`, the ordered `question_options`
  and `allow_free_text`. Options included in the payload are exact decision
  values. If the list cannot fit, it is omitted and `requires_open` is set.
- `has_answer_form` identifies requests with an input schema.
  `requires_open` is set for forms so clients open the request instead of
  offering one-step decisions. Read `question_items` and `question_schema`
  on the authenticated request. Form data does not travel in push.
- APNs question alerts use the base category `QUESTION_REQUEST` (Answer).
  The expanded notification can supply option actions on platforms
  that support per-notification actions. Clients should use the locally supported action count and
  open the request when the full set cannot be offered.
- Taps fetch `GET /api/v1/approval-requests/<id>` even when the request is
  already cached. Use the same authenticated resource for pending, answered,
  declined and expired requests. The detail includes `structured_answer` and
  `approver_comment`. The `/history` subresource records actors, times and
  decision channels.
- The existing approval resolution realtime events identify the request by
  ID. Clients can remove matching delivered and pending request notifications
  when the event reaches them, and reconcile when they next become active.
