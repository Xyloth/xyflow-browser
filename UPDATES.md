# XyFlow Browser — capabilities and operating notes

## 0.5.4 — Owner-selected uploads

The owner can choose **Files explicitly selected for upload (any local folder)** in the controller's new Upload settings panel or local CLI. This removes repeated folder enrollment for chosen local files. Existing folder-based scope and disabled uploads remain optional modes; an installation without a separate setting keeps its previous behavior.

The selected-file path uses the normal upstream upload handler with an exact-file scope, fresh file and page identity checks, and the existing lease/request receipt. Settings are independent of connection enrollment and are read again for uploads after the 0.5.4 controller/helper are active. Source changes alone do not upgrade an already-running controller. See the [upload settings guide](docs/UPLOAD-SETTINGS.md) for the GUI, commands, supported files, and error meanings.

## 0.5.3 connection behavior

XyFlow carries out authorized browser work. The calling assistant applies its instructions when choosing the action. Report a refusal from Chrome, the destination, or the host for the action that returned it. Continue unrelated authorized work. An unexplained error or an old incident is evidence to inspect. It does not become new permission policy or block a new session. Use Chrome's normal Allow flow when Chrome requests it. Preserve the original result of any input whose outcome is still unknown. The broker distinguishes a connection starting, a live Allow request, and an explicit Chrome connection refusal. On startup it removes obsolete consent markers and unattributed historical operation stops from the active gate table in the same transaction that preserves their history.

Current source release: **0.5.4**, 29 MCP tools. Created by James Dye. Publication and live installation are separate from this source description; inspect release and running-version evidence. The public setup uses its own pipe/client registration so it does not silently replace an existing private controller; see [installation](docs/INSTALL.md).

Start with the [tool catalog](TOOL-CATALOG.md), [validation record](VALIDATION.md), [changelog](CHANGELOG.md), and [development story](docs/DEVELOPMENT-STORY.md).

## Establish the current state

1. Call `browser_status` before input. Inspect connection state, active leases, unknown actions, running version, and `build.source_matches_startup`.
2. Compare the source with `CURRENT-RELEASE.json`. Public records have `validation_scope="source_release"`; `latest_verified` describes matching source/version evidence. It does **not** mean Chrome is connected. Inspect current connection state separately.
3. Historical private-install records have a distinct validation scope. A recorded prior connection is not a current connection check. A fingerprint is not a digital signature.
4. Relist pages and match stable targets; take a fresh observation. Numeric page IDs alone do not establish identity.
5. Acquire the tab lease before mutation. Preserve actor ID, epoch, target, observation token, lease, and request ID; verify the actual requested outcome.

Source edits can make a loaded broker differ from disk. Do not pretend edited source is active. A cached conversation may also retain an older tool schema even when it uses a current broker. Use supported catalog refresh or a fresh client; do not restart shared applications, steal a lease, or create another broker just to refresh a schema.

## Available capabilities

| Need | Supported route |
|---|---|
| Read manageable page content | `browser_observe` with snapshot-only, bounds, pagination, subtree, or text context |
| Distinguish duplicate controls | Optional UID from the same actor's fresh observation, with exact role/name |
| Inspect selected/checked state | State-aware snapshots where the browser exposes the state |
| Upload a chosen local file | `browser_upload`; owner-selected-file mode needs no separate approval for each folder; see [upload settings](docs/UPLOAD-SETTINGS.md) |
| Order or match items | Freshly focused control, supported key/chord actions, reobservation; or accessible-element drag |
| Continue a longer task | Acquire/renew a 1–120 second tab lease; renewals do not refresh observations |
| Intentionally close a tab | Declare expected closure and verify its stable target; verify business outcomes separately |
| Inspect uncertain input | Original actor/request receipt, fresh result, and supported reconciliation |
| Diagnose recovery | `browser_recovery_status` and advisory `browser_recovery_plan` |
| Inspect independent workers | `browser_pool_status`; status only, no connection attempt |
| Cancel exactly one pending requester | `browser_cancel_connection`; explicit worker/epoch/helper/attempt identity, durable cancellation ticket, no Chrome close or replacement |
| Obtain or reuse a managed workspace | `browser_workspace`; durable request, actor affinity and bounded capacity |
| Restore observation after connection loss | Explicit `browser_repair_connection`; preserve uncertain receipts and require helper-exit proof |
| Track failures and improvements | `browser_report_feedback`, `browser_feedback_list`, `browser_feedback_update` |
| Native recovery | Optional host-supported [desktop wrapper](desktop/USAGE.md) |

See the catalog for all arguments, keyboard limits, request-ID patterns, and upload scope. An observed partial frame root is evidence of partial content, not proof the entire page was read.

## Recover without replaying uncertainty

Version 0.5.2 makes ordinary clients prefer an existing approved connection, keeps status from allocating workers, and permits separate-target use despite another tab's lease. A busy approved connection returns `WORKER_BUSY` rather than automatically starting another consent attempt. Explicit cancellation has its own reserved/canceled lifecycle and survives coordinator restart; it never grants consent. Fixed diagnostic tokens identify where an access refusal originated. See [connection reuse and cancellation](docs/CONNECTION-REUSE.md).

Version 0.5.1 refreshes blocked workers through bounded, non-starting diagnostics. A cached `POOL_APPROVAL_PENDING` is not sufficient evidence that Chrome currently has a prompt. A completed transport failure can retire that attempt's obsolete approval marker only with fresh matching-attempt settlement evidence and no outstanding work or protected stop. This permits a normal reconnection; it does not grant Chrome approval. Pending, unknown, authentication and explicit-denial outcomes remain distinct. See [approval lifecycle](docs/APPROVAL-LIFECYCLE.md).

Version 0.5.0 separates connection availability from the outcome of a prior action. Historical unknown actions remain recorded and fence their affected targets, while an explicit connection repair can restore observation. The old `browser_reconnect` contract remains strict; use the new repair path when the current recovery plan identifies it. A zero pending-call count is not proof that a timed-out input settled.

`browser_workspace` reuses this actor's assigned worker by default. Request a managed window explicitly when useful; a new window is not automatically a separate Chrome profile. The bounded worker pool coordinates target leases and outstanding actions across its workers. Capacity reclamation must prove a window is owned and idle; if it contains unowned tabs, it is preserved. A consent, authentication or enforced access stop is not grounds to spawn around the stop. See [concurrent-session recovery](docs/CONCURRENT-RECOVERY.md) for the design and its limits.

Navigation can invalidate an observation after successful input. Reobserve the stable target or destination and inspect the original receipt; do not automatically repeat the click.

While `browser_connection.read_recovery.pending_read_count > 0`, normally use non-starting status only. Do not overlap another page read, input, or reconnect. A live transport does not prove its handlers settled.

The 0.5.0 connection-repair exception is an already-exited exact owned helper: fresh status must report `read_recovery.state="fatal"` and `dead_helper_read_retirement_eligible=true`, and a fresh recovery plan must select `browser_repair_connection`. Only then use that explicit tool with the current epoch and a durable repair request ID. The backend revalidates eligible expired pure reads, helper exit, reader drain and terminal stops before replacement. This does not permit ordinary reads or input while pending, erase unknown actions, or bypass consent/authentication/denial. The older stalled-live-helper `browser_reconnect` exception below remains separate.

Once drained, `late_terminal_notice_pending` is sticky. Inspect `last_late_code`; status polling never clears it. Respect access/authentication stops. An otherwise-permitted stateful call surfaces the preserved error before dispatch; inspect and reassess rather than blindly clearing it.

Explicit stalled-read retirement requires the documented actor-owned incident, epoch/read token, backend proof of eligible pure-read work after deadlines/grace, no unknown input or foreign lease, and verified owned-helper exit. It is not an automatic response to timeouts. Chrome consent may recur afterward. Consult `browser_reconnect` in the catalog.

After a genuine reconnect, discard old numeric IDs, observations, and leases; relist stable targets. Recover a departed actor explicitly after it exits before inspecting its receipts. Do not replace uncertain actions with new identities or request IDs.

## Authorization and shared work

Use existing authorized sessions. Password-vault operations, credential entry through the native wrapper, Windows sign-in, and security-control bypasses are not recovery methods. Chrome Allow requires the user's authorization and an observed reachable control through a supported host; it cannot be assumed or permanently suppressed by XyFlow.

An ordinary supported fallback may cover a missing UI capability. It must not evade a runtime or access denial. A previous one-time restart permission is not standing authority to discard another task's work.

## Report the gaps

Normalized failures are logged locally. Add abstract manual reports for issues and useful ideas that the tool cannot observe. Preserve opaque identifiers and separate facts from hypotheses. Do not include page content, full URLs, typed values, screenshots, window titles, cookies, or credentials. See [IMPROVEMENTS.md](IMPROVEMENTS.md).

Logging, status checks, and recovery planning make no model API calls. AI conversations using the tools still consume their normal usage.
