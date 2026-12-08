# XyFlow Browser — 29-tool 0.5.4 catalog

POOL_APPROVAL_PENDING means a current attempt is waiting for Chrome Allow. CONNECTION_STARTING reports a connection in progress. An explicit connection refusal reports the connection's own error. A page refusal is returned for that operation. Historical gate events remain inspectable without blocking allocation.

Product name: **XyFlow Browser**. Author: **James Dye**. The public installer registers `xyflow-browser-public` by default to avoid replacing an existing private `xyflow-browser` registration. Tool namespace prefixes depend on the host/client registration; the tool names below remain stable.

These are the custom controller's tools. Chrome and the pinned Chrome DevTools MCP backend remain upstream dependencies.

### Explicit pending-connection cancellation

`browser_cancel_connection(worker_id, expected_epoch, expected_helper_instance, expected_attempt_id, request_id)` cancels only the specified pending requester, after explicit user authorization. Copy the worker's epoch and full helper/attempt UUIDs from fresh `browser_pool_status`; do not use a window title or guessed PID. UUIDs use lowercase hexadecimal 8-4-4-4-12 form. The worker must have no live lease, active handler, or uncertain action. It reserves cancellation inside that exact helper, verifies owned-helper exit and final reader drain, and returns a durable canceled ticket. Repeating the identical request or reading its receipt does not terminate again. It does not close Chrome, grant consent, start replacement, prove prompt disappearance, or clear any protected stop. Cancellation remains fenced after broker restart. See [connection reuse](docs/CONNECTION-REUSE.md).


Start with [UPDATES.md](UPDATES.md) and [CURRENT-RELEASE.json](CURRENT-RELEASE.json). `browser_status` exposes running/on-disk versions, capabilities, guide paths and `product.release.latest_verified`. For public records, `validation_scope="source_release"` means matching source/version evidence, not a verified current Chrome connection. Inspect live connection state separately. New adapters identify `adapter.version` and schema revision. An older conversation's cached catalog is not evidence that the broker lacks a feature; use supported catalog refresh or a fresh client for missing arguments.

| Tool | Purpose |
| --- | --- |
| `browser_status` | Check connection, active leases, unresolved actions and running source identity. Does not start a new Chrome connection. |
| `browser_pool_status` | Inspect bounded worker capacity and this actor's assignment without starting a connection. |
| `browser_cancel_connection` | Cancel one explicitly authorized pending connection by exact worker, epoch, helper and attempt; verify helper exit while preserving Chrome and other connections. |
| `browser_workspace` | Reuse the actor's worker, optionally create an owned task window or replace an unhealthy assignment; durable allocation receipt and bounded capacity. |
| `browser_repair_connection` | Explicitly retire a failed owned helper after exit proof and restore observation; keep Chrome open and preserve every uncertain action. |
| `browser_recovery_status` | Read this actor's durable recovery incidents and current shared blockers; no browser connection, replay, or new retry allowance. |
| `browser_recovery_plan` | Produce an advisory next step from an incident and current fences/budget; never executes it. |
| `browser_report_feedback` | Record a sanitized failure, limitation, recovery or idea in the shared local backlog. No browser/OS changes. |
| `browser_feedback_list` | Read paginated shared reports and a bounded tail of native incidents; action receipts remain actor-owned. |
| `browser_feedback_update` | Append triage/resolution evidence and update backlog state while retaining the original report. |
| `browser_list_pages` | List tabs visible to this controller. |
| `browser_observe` | Read a fresh bounded page snapshot and stable identity; obtain an observation token. Select snapshot-only, element-only, a subtree, or text-match context and paginate the result. |
| `browser_open_page` | Open an authorized HTTP(S) page with a durable action receipt. |
| `browser_navigate` | Navigate a tab after validating its lease and fresh observation. |
| `browser_click` | Click one exact role/name element; use an optional observation-bound `uid` to distinguish duplicate labels. Declare an intended tab closure with `expect: {"tab_closed": true}`. |
| `browser_press_key` | Send one supported key/chord to the current page focus with the same lease, identity fences and receipt as other mutations. |
| `browser_drag` | Drag exact accessible `source` onto exact `target`, optionally disambiguated by their observed UIDs and resolved in the same fresh document. |
| `browser_fill` | Fill an authorized ordinary web field; typed values are not written to the broker journal. This is not password-vault access. |
| `browser_upload` | Upload the explicitly selected local file to an observed input or chooser button. With owner-selected-file mode, its folder needs no separate enrollment. Optional enrolled-folder and disabled modes remain available; inspect current status and [upload settings](docs/UPLOAD-SETTINGS.md). |
| `browser_screenshot` | Capture a browser page, not the Windows desktop. |
| `browser_acquire` | Obtain an exclusive lease for 1–120 seconds (default 60); return remaining expiry. |
| `browser_renew` | Extend this actor's exact live lease for 1–120 seconds from now. Cannot steal another actor's lease, revive an expired lease or renew an observation. |
| `browser_release` | Release this actor's exact lease. |
| `browser_receipt` | Retrieve the recorded result of this actor's request without repeating it. |
| `browser_reconcile` | Resolve an uncertain action after independently observing the destination. Never replays the action. |
| `browser_reconcile_closed` | Check an uncertain action against its original stable target's closure, without requiring a live source tab. Optional destination observation plus postcondition verifies that destination state separately. Never replays the action. |
| `browser_pause` | Block new controller mutations while permitting reads. Does not cancel input already sent. |
| `browser_resume` | Resume controller mutations after an authorized pause. |
| `browser_reconnect` | Explicitly replace browser transport after shared-work checks. Optional `retire_stalled_read: true` additionally requires current epoch, owned incident and verified pure-read helper-exit proof. Can trigger normal Chrome Allow; never routine per-task initialization. |

Optional client operating instructions are supplied as a template in `DEFAULT-BROWSER-NOTE.md`. The public package does not silently change global client instructions.

## Published argument constraints

- New action `request_id`: 1–128 ASCII letters/digits or `-_.:`; schema pattern `^[A-Za-z0-9_.:-]+$`. For example `order-20261126:step-1`. Never incorporate an unsanitized button label. Historical receipt IDs retain lookup compatibility.
- `ttl`: integer 1–120 seconds on both acquire and renew. These limits are in the JSON schema and descriptions. The prior adapter already emitted these bounds; the November 26 tests verify their presence over real MCP stdio as well as direct catalog discovery.
- Every mutation retains `page_id`, `lease_token`, `expected_epoch`, `observation_token`, and a unique action `request_id`. Reusing an ID reads the earlier receipt; it does not repeat input.
- `target_id` in closed-target reconciliation is the original stable 64-character lowercase hexadecimal identity, never a recycled numeric page ID.

## Recovery inspection tools

### Availability tools added in 0.5.0

- `browser_pool_status()` takes no arguments. It is read-only and non-starting.
- `browser_workspace(request_id, new_window=false, replace_unhealthy=false, resume_worker?, url?)` requires an ordinary 1–128-character request ID and strict Boolean flags. `new_window=true` requires an explicit authorized HTTP(S) `url`; supplying a URL without requesting a window is rejected. Reusing the request ID returns its recorded allocation outcome rather than opening another window. Assignment is associated with the verified actor, not a display name or guessed conversation ID. `resume_worker` returns to a worker already associated with this actor so it can observe and reconcile an older receipt; it cannot be combined with allocation/replacement flags or adopt another actor's identity.
- `browser_repair_connection(expected_epoch, request_id)` requires this worker's freshly observed epoch and a unique ordinary request ID. The durable repair ticket retains the original request owners and outcomes. The controller requires verified exit of its exact helper before replacement; process absence inferred from a timeout is insufficient. Chrome itself stays open. If connection consent is required afterward, the tool reports that state.

These tools do not assert that a website transaction completed. Relist stable targets and obtain fresh observations after repair. Inspect the original actor's receipt and appropriate destination evidence before deciding whether an uncertain action succeeded. Window capacity is bounded; refusal to evict an active or unowned window is explicit rather than an unbounded launch loop.

`browser_recovery_status(page_id?, limit=20)` accepts an optional nonnegative integer page ID and `limit` from 1–50. It reads the caller's durable incidents and shared coordination state. A current numeric ID is not a stable target identity across reconnects.

`browser_recovery_plan(incident_id?, page_id?)` accepts an optional opaque incident ID in the ordinary 1–128-character ID format and optional nonnegative integer page ID. It returns categorized state, current fences, the existing retry budget and an advisory `next_action`. `automatic_replay_allowed`, `automatic_reconnect_allowed`, and `automatic_restart_allowed` remain false. No plan grants new permission or executes its suggestion.

Inspect the original receipt first when input may have occurred. A successful fresh read can resolve a read incident without establishing any earlier mutation's business result. Pending native/browser handlers, another actor's lease, unknown receipts, an operator pause, authentication/enrollment, and enforced denials remain distinct conditions. After a browser read timeout, inspect `browser_status.browser_connection.read_recovery`. While `pending_read_count > 0`, normally use non-starting status only: no read/input/reconnect merely because the transport is still live.

**Already-exited-helper exception (0.5.0):** fresh `read_recovery.state="fatal"` together with `dead_helper_read_retirement_eligible=true` permits requesting a fresh recovery plan. If it selects `browser_repair_connection`, call that tool with the current epoch and a durable repair request ID. Eligibility concerns expired pure-read records retained after the exact owned helper exited; timeout or guessed process absence is not proof. The backend rechecks the complete pending set, exact helper exit, reader drain and any late terminal stop before replacement. Active leases, pause and access/authentication/consent stops still apply. Unknown action receipts remain intact. This does not authorize another page read/input while pending and is distinct from the stalled-live-helper retirement below.

After the handler drains, a true `late_terminal_notice_pending` is sticky and status does not consume it. Inspect `last_late_code` immediately; never poll for that flag to magically clear. Respect policy/access stops and blocked authentication. Only an authorized, supported consent/dialog remedy is appropriate where applicable. An otherwise-permitted next stateful call surfaces the preserved error before dispatching new work; inspect it and reassess before another call. No blind read/mutation/reconnect is authorized merely to clear the notice.

## Explicit stalled-read helper retirement

The installed release's existing `browser_reconnect` tool accepts:

| Argument | Contract |
| --- | --- |
| `retire_stalled_read` | Strict Boolean, default `false`. Strings/numbers are not accepted. |
| `expected_epoch` | Optional 1–128-character epoch string; required when retirement is true. Use the current observed epoch, never a guessed value. |
| `incident_id` | Optional opaque ID in the standard 1–128-character format; required when retirement is true. Must belong to this actor. |

When `retire_stalled_read` is false, the MCP schema accepts neither proof field; ordinary reconnect requires settled handlers and existing shared-work checks. When true, both proof fields are required. The coordinator permits only an unresolved `READ_TIMEOUT`/`READ_STALLED` incident (`open` or retry-exhausted), in the exact current epoch, whose originally observed `read_token` matches the backend's current pending read.

`browser_status.browser_connection.read_recovery` exposes `state`, `read_token`, `retirement_eligible`, `retirement_token`, `retirement_block_reason`, and `retirement_min_age_ms` where available. The client supplies the incident/epoch, **not** its own proof or token. The backend revalidates the exact helper and complete pending set immediately before retirement: every operation must be an allowed pure read/status, every caller deadline must have ended, every required grace must have elapsed, and no queued reply/fatal result/late stop can be ignored. The coordinator also rejects foreign leases and any actor's uncertain or in-flight input. A status poll can affect the pending set; stale eligibility is not permission to force recovery.

Only the owned helper is terminated. Its actual exit must be established before a replacement is created; changed proof or unverified exit blocks replacement. Successful evidence reports `retired_stalled_read: true`, `owned_helper_exit_verified: true`, `chrome_close_requested: false`, `browser_consent_may_recur: true`, and `automatic: false`. Chrome, Codex and Windows stay open. No old read/input is replayed. Relist targets and acquire fresh leases/observations after the epoch changes; normal Chrome consent can recur.

This is an explicit supported recovery of a proven stalled read, not a periodic watchdog, general process kill, authentication bypass, or resolution of unknown mutations. It does not add a native command-settlement API; native `UNPROVEN_NATIVE_SETTLEMENT` remains a separate limitation. Do not call this option automatically after a screenshot timeout or use another actor's incident.

## Shared feedback tools

All identifiers below use `[A-Za-z0-9_.:-]{1,128}` and must be opaque/nonsecret.

| Tool | Required arguments | Optional arguments / bounds |
| --- | --- | --- |
| `browser_report_feedback` | `report_id`, `kind`, `component`, `evidence`, `code`, `summary` | `operation`, `suggestion`, `task_ref`, `related_id`. `summary`: 1–1,000 characters; `suggestion`: 1–2,000. |
| `browser_feedback_list` | None | `after`: nonnegative integer, default 0; `limit`: 1–100, default 20; optional `kind` and `state`. Follow `next_after` while `has_more` is true. |
| `browser_feedback_update` | `event_id`, `update_id`, `state`, `note` | `note`: 1–1,000 characters. Reuse `update_id` after uncertain delivery. |

Allowed kinds: `failure`, `limitation`, `recovery`, `idea`. Components: `browser`, `desktop`, `connector`, `workflow`. Evidence: `observed`, `hypothesis`, `suggestion`. Triage states: `open`, `acknowledged`, `in_progress`, `resolved`, `deferred`.

Report observed limitations and successful workarounds as part of each task; contribute hypotheses and improvement ideas separately. Keep abstract reproduction facts, not copied page contents or raw errors. Never include credentials, secrets, URLs, screenshots, private labels, typed values or tokens. Pattern redaction is a secondary defense, not permission to submit them. Reuse `report_id` on uncertain delivery to avoid duplicate reports. A workaround may justify a recovery report without resolving the underlying defect. See [IMPROVEMENTS.md](IMPROVEMENTS.md).

Feedback writes alter only the local backlog. They do not call a model, contact external services, create a recovery allowance, take ownership of action receipts, or apply proposed repairs. If optional reporting fails, record that once and continue authorized work. This does not relax action-journal durability.

After setup, an older conversation missing the feedback MCP tools can use the local CLI without refreshing or restarting any app. Run from the intended installation directory using its `.venv\Scripts\python.exe`:

```text
python.exe -m browser_workstation.feedback report|list|update --actor <opaque-id>
```

Supply the same operation's JSON object on standard input, at most 16 KiB. Retain the opaque actor and report/update IDs for idempotent retries. The module automatically resolves the canonical configured state directory; do not select a second backlog or invoke an archived/source-copy module against live state. This CLI performs logging/listing/triage only, with no browser control, model calls, settings changes or access expansion. See [IMPROVEMENTS.md](IMPROVEMENTS.md) for complete examples. It is not a route around a browser/native enforced stop.

## Duplicate labels and observed UIDs

Mutation targets still require `role`, `name`, and exact matching (`exact` defaults to `true`; `false` is rejected). With no UID, multiple matching elements return `AMBIGUOUS_TARGET` before input. To select a particular duplicate, copy its `uid` from the elements returned with the **same actor's exact `observation_token`** (`output: "elements"` or the default `"both"`):

```json
{"role":"link","name":"Clothing partner 1","exact":true,"uid":"12_34"}
```

The UID is an optional disambiguator on click, fill, upload, and both drag targets. Its published format is 1–128 ASCII letters/digits or `-_.:` (`^[A-Za-z0-9_.:-]{1,128}$`). It must have been returned in that observation and remain attached to the same exact role/name node in a fresh snapshot of the same document, stable tab, and epoch. A missing, replaced, stale, or foreign-observation UID cannot fall back to another matching label or ordinal. Fresh observation and deliberate reselection are required; an uncertain action still keeps its original request ID.

This is not a CSS selector, arbitrary node-ID input, or permission to reuse cached IDs after navigation. Snapshot-only reading omits UIDs and cannot supply a UID-bound target; obtain an element observation first. `browser_observe(subtree=...)` remains exact role/name-only because it has no incoming observation token to bind a UID. Existing role/name-only calls retain their prior serialized arguments.

## Keyboard and reorder

`browser_press_key` accepts a single supported key/chord per action. Base keys are `Space`, `Enter`, `Escape`, `Tab`, the four `Arrow` keys, `Home`, `End`, `PageUp`, `PageDown`, `Backspace`, and `Delete`; their `Shift+` forms are also supported. Selection/navigation chords include `Control+A`, `Control+` arrows/Home/End, and `Control+Shift+` arrows/Home/End. The schema publishes the exact backend enum. Browser/OS hotkeys, function keys, arbitrary typed sequences and password-manager shortcuts are not exposed.

For an accessible reorder widget, first click the observed choice to focus it, then use one `Space`, fresh observation, the necessary `ArrowDown`/`ArrowUp` actions with fresh observations, and one `Space` to drop. Give the widget time to settle and inspect the resulting order before a separate submission. Do not assume its destination cursor starts at the selected item's original position; the reported publisher widget starts at the first drop zone.

`browser_drag` takes `source` and `target` exact role/name objects, each optionally containing a UID from the same supplied observation. It resolves both against the same fresh document and uses the upstream browser drag handler. It does not add a native desktop or arbitrary-coordinate input tool. Keyboard-accessible reordering remains useful when a site's own drag implementation does not respond to pointer drag.

## Compact reading

`browser_observe` supports:

| Argument | Meaning |
| --- | --- |
| `output` | `both` (default), `elements`, or `snapshot`. Snapshot-only avoids returning textbook text twice. |
| `max_chars` | Integer 1–65,536; default 65,536. Truncation and pagination metadata remain explicit. |
| `offset` | Integer 0–100,000,000; character offset for snapshot output, element offset otherwise. |
| `limit` | Integer 1–1,000; default 200; bounds the element page. |
| `subtree` | Exact accessible role/name target, including the region itself and its descendants. Example: `{"role":"main","name":"","exact":true}` when exactly one such region was observed. UID is not accepted on this unbound observation argument. |
| `text_contains` | Literal nonempty text match of at most 1,000 characters for a bounded surrounding excerpt. |
| `context_chars` | Integer 0–2,000; default 200. |
| `role`, `name_contains` | Existing literal role/name element filters remain supported. |

Each page of output comes from a fresh observation. Compare stable target and document identities across pagination; a cursor does not freeze a changing webpage. Filtering changes the returned excerpt, not authorization or the complete fresh target-resolution checks used before input.

The installed release also returns `accessibility_coverage` scoped to frame document roots. States are `complete`, `partial`, or `unknown`; even complete root coverage does not guarantee full visible/editor/canvas text. Partial evidence can be usable, with an explicit `PARTIAL_OBSERVATION` warning and a recovery recommendation. Do not treat omitted material as absent from the application or reload/submit automatically.

Snapshots preserve control state: `[selected]`, `[checked]`, `[expanded]`, `[disabled]`, and `[required]`; explicit false is shown as `[selected=false]` (and equivalent state names), and mixed checkboxes as `[checked=mixed]`. Snapshot-only output advertises `snapshot_schema: "role_name_state_no_transient_uid_v2"`. Changes in these states also change the snapshot pagination digest, so callers can detect a changed page between chunks.

Safe displayed values are limited to selected option labels for combobox/listbox controls (`value_source: "selected_option_labels"`) and backend-provided numeric range values (`value_source: "numeric_range"`). Textbox, password, and editable-text values remain omitted. The snapshot and structured elements describe the same states; compact reading does not silently discard a selected filter.

## Navigation and closure outcomes

An input acknowledgement, a verified destination and a verified business result are separate facts. A stale post-action snapshot does not mean the click failed; inspect returned navigation evidence, obtain a fresh observation, and retain the original request ID. Never click again merely because navigation raced the snapshot.

Use `expect: {"tab_closed": true}` only when the intended action closes its own tab. This expectation is exclusive with `url`/`text`. Verified closure means the original stable target closed; it does not by itself prove a grade, submission or payment.

For an unexpected closure with an unknown receipt, call `browser_reconcile_closed` with that request ID, current epoch and original stable target ID. To separately check a surviving destination, provide all three of `destination_page_id`, `destination_observation_token`, and `expect` containing `url` and/or `text`. Closure-only evidence preserves unknown business outcome. A destination postcondition demonstrates the observed state, not that the uncertain click caused it. No reconciliation path automatically replays input.

## Rollout identity

The separate [native recovery module](desktop/USAGE.md) and [recovery skill](skills/xyflow-recovery/SKILL.md) are not additional MCP browser tools and are not included in the count of 29. The module calls the supported native `sky` API, preserves terminal stops and unresolved input, and requires fresh model-inspected observations. Real owned-window acceptance does not establish protected-dialog or Chrome-consent access.

These are the updated source/API contracts. An already running broker or MCP adapter does not hot-load source changes. Check the release evidence and `browser_status` running fingerprint before claiming these capabilities are active in the shared installed connection. Source tests and isolated Chrome tests are not live signed-in-session acceptance.

Suggested independent-instance check: discover the XyFlow Browser tools, call status and list pages, then observe an explicitly chosen ordinary tab. Confirm its actual URL/title, report the connection state and actor ID, and leave existing tabs and saved-password controls untouched. A full controlled test is `tests/integration_enrolled_browser.py --approved-live-profile`; it creates its own local fixture tab and verifies actual submission counts while preserving the existing HTTP tab URL inventory.
