# XyFlow Browser — notes, updates and operating guide

Canonical project: `C:\XyFlow Browser`  
Product author: James Dye. Stable MCP server: `xyflow-browser`. Tool namespace: `mcp__xyflow_browser`.

This is the entry point for new **and resumed** AI conversations using XyFlow. Use the latest verified installed release, not a remembered version number or an archived source copy. [CURRENT-RELEASE.json](CURRENT-RELEASE.json) identifies that release; [TOOL-CATALOG.md](TOOL-CATALOG.md) describes exact arguments; [VALIDATION.md](VALIDATION.md) records tests and limits.

**November 28 — 0.4.0 installed, connected and verified:** 25 tools, bounded recovery, late-read preservation, partial-frame diagnostics, supported desktop recovery and a shared running bug/idea log. The live source fingerprint matches the release receipt. Chrome consent was actually completed using the installed desktop helper. Original tabs and 2,631 action records were preserved. See [IMPROVEMENTS.md](IMPROVEMENTS.md), [VALIDATION.md](VALIDATION.md) and the [recovery skill](skills/xyflow-recovery/SKILL.md).

## Start each browser task here

1. Read the current release pointer and call `browser_status`. Require `product.release.latest_verified: true` and `build.source_matches_startup: true`. Status exposes the loaded `product.running_version`, parsed `on_disk_version`, supported tools/capabilities and guide/evidence paths. It compares versions and fingerprints against the pointer and verified installation record. Missing/malformed/unverified records cannot claim to be latest. Older brokers without these fields need an explicit comparison of `CURRENT-RELEASE.json.production_source_sha256` and `build.startup_source_sha256`.
2. Check the current tool catalog for the capability needed. The verified **0.4.0 release has 25 tools**: the prior 20 plus two recovery-inspection tools and three feedback tools. An adapter exposing only 20 tools has an older cached catalog even when its shared broker is current. Keyboard/reorder needs `browser_press_key`; drag needs `browser_drag`; duplicate-label targeting needs the optional `uid` in mutation target schemas. A catalog with 16 tools or without `uid` is older even when its shared broker is current.
3. Call `browser_list_pages`, then take a fresh `browser_observe` on the intended tab. Verify the actual URL and stable `target_id`. Numeric page IDs alone do not identify a tab across reconnects.
4. Before input, acquire the tab's lease and retain this actor's `client_id`, epoch, observation token, lease token and request ID. Verify the requested result afterward. Release the lease when finished.

If status reports a source mismatch, stale release, unavailable journal, pause, or connection issue, state that exact condition. Do not pretend the latest release is active. Preserve receipts and existing work while the release owner handles any necessary controlled update. Read-only status does not initiate Chrome consent.

## Older conversations and adapters

All normally registered XyFlow clients connect to **one shared local broker**. They do not need separate browser installations. New broker behavior applies to calls reaching that broker, but already-running adapters and conversation tool catalogs can retain older schemas or tool names. Versions 0.3.1 and later advertise release, capabilities and guide through the existing `browser_status` response, so an adapter started before an update receives that information without being restarted. New adapters also report their own `adapter.version` and `catalog_revision`; absent adapter metadata means its catalog version is unknown, not current. Status does not claim to refresh a conversation's tool catalog.

Use the application's supported tool-catalog refresh if available. Otherwise continue independent work and use a fresh conversation/client for the missing capability. Do not invent tool names or unsupported arguments merely because they appear in these notes. Do not restart Chrome, Codex, Windows or the shared broker, steal a lease, or launch another broker just to refresh a chat's catalog. Nothing here can retroactively change instructions already loaded into another active conversation.

A new random adapter actor does not own the old actor's receipts. If an adapter exited during uncertain work, preserve its actor/request IDs and use the documented explicit `--client-id` / `--recover-client` flow only after that process has exited. Never give every instance one fixed actor or replace an uncertain request with a new ID.

## Capabilities to use

| Need | Supported approach |
| --- | --- |
| Read a page | `browser_observe`; choose `output: "snapshot"` to avoid duplicate element/text output. Use `max_chars`, pagination, exact semantic `subtree`, role/name filters, or `text_contains` with surrounding context. Compare document/target identity and `content_sha256` between chunks. |
| Click duplicate labels | Request `elements` or `both`, identify the intended node and add its returned `uid` to exact `role`/`name`. Use that same observation's token. A removed/replaced/foreign UID is rejected, never redirected to another matching label. Snapshot-only reads cannot supply UID-bound targets. |
| Read selected filters | Snapshots and structured elements preserve known selected, checked, expanded, disabled and required states. Safe select/listbox values derive from selected-option labels. Missing state is not invented as false; arbitrary text/password values are omitted. |
| Keyboard ordering/matching | Focus the observed item with a click, then use separate `browser_press_key` actions such as `Space`, `ArrowDown`, `Space`. Reobserve between steps and check the resulting order. The page may start its destination cursor at the first drop zone. |
| Drag and drop | `browser_drag` between two freshly observed accessible elements, with optional observed UIDs. Verify the resulting application state. Browser MCP exposes no arbitrary screen-coordinate input; the separate supported native helper is described below. |
| Read/edit rich editors | Stable `document.write` iframe editors and hidden-editor/raw-HTML fixtures are supported by the 0.3.0 identity fix. Real document changes still invalidate observations. The actual reported Canvas editor was not retested; not every editor/frame type is guaranteed. |
| Fill ordinary fields | `browser_fill` with exact observed targets. This does not authorize saved-password workflows. |
| Capture a page | `browser_screenshot`. It captures the browser page, not protected Windows dialogs. |
| Longer task | Acquire/renew a lease for **1–120 seconds**. `browser_renew` extends only the caller's live lease and does not refresh its observation. |
| Action closes its own tab | Declare `expect: {"tab_closed": true}` before input. Verify the original stable target closed; check the surviving destination separately for any business result. Unexpected closure remains uncertain until reconciliation. |
| Inspect uncertain input | `browser_receipt`, fresh observation, then supported reconciliation. `browser_reconcile_closed` can use closed-target evidence without a live source tab. None of these replay the input. |
| Diagnose a recoverable failure | Candidate tools `browser_recovery_status` and `browser_recovery_plan` inspect durable incidents, current leases, uncertainty and existing retry budgets. A returned plan is advisory; it executes no input, reconnect, restart or consent action. |
| Track limitations and ideas across tasks | Candidate tools `browser_report_feedback`, `browser_feedback_list` and `browser_feedback_update` maintain the shared local backlog. Follow [IMPROVEMENTS.md](IMPROVEMENTS.md); separate observed behavior, hypotheses and improvement ideas. |

The full [25-tool catalog](TOOL-CATALOG.md) also covers opening/navigating tabs, scoped uploads, pause/resume and transport recovery. Live uploads are currently unavailable because **no file roots are enrolled**. Verified downloads, JavaScript modal handling, arbitrary native controls and unsupported frames may need another supported route. Do not infer those capabilities from a successful ordinary click.

## Recovery and observation changes in 0.4.0

The recovery planner classifies ordinary stale observations, pending reads, actual transport failures, consent, page dialogs, incomplete coverage, missing targets, shared leases, authentication/enrollment, and enforced denials separately. It uses current server-observed fences and the existing durable retry budget; it does not create another independent recovery allowance. Preserve the original request and receipt. A suggested next step never authorizes a previously denied operation.

For supported read methods, a response deadline no longer automatically discards a healthy transport. The pending request remains bound to its original JSON-RPC ID; its late response is drained, and state-sensitive work stays fenced until the original handler settles. Inspect `browser_status.browser_connection.read_recovery`. While `pending_read_count > 0`, use non-starting status only, with no further read/input/reconnect; a live transport alone is insufficient. `READ_PENDING` and `READ_STALLED` require inspection and do not authorize an automatic reconnect or Chrome restart. Mutation deadlines retain uncertainty and are not replayed. This addresses a demonstrated local timeout/reconnect failure chain; it does not claim to fix every vendor runtime failure.

After the handler drains, `late_terminal_notice_pending` can remain sticky. Status polling does **not** consume that flag: inspect `last_late_code` immediately instead of waiting for it to clear. Respect policy/access stops and blocked authentication; handle consent or a dialog only through an authorized supported remedy. An otherwise-permitted next stateful call surfaces the preserved prior error before dispatching new work; inspect its result and re-evaluate before any later call. Do not blindly send a read/mutation/reconnect to clear a notice. A late denial, consent or authentication result is never silently relabeled a successful read.

**Explicit recovery for a proven stalled pure read:** 0.4.0 extends `browser_reconnect` with `retire_stalled_read: true`, `expected_epoch`, and an actor-owned `incident_id`. This is the narrowly checked exception to preserving an indefinitely pending read; it is not an automatic timeout response. The coordinator requires an unresolved `READ_TIMEOUT`/`READ_STALLED` incident in the current epoch with a persisted `read_token` matching the current pending read. Backend health must report `state: "stalled"` and `retirement_eligible: true`, and prove that every pending operation belongs to the allowed pure-read/status set, its caller deadline has ended, and the required grace has elapsed. Any uncertain/in-flight input, foreign lease, late policy/authentication/consent/dialog stop, changed pending-set token, waiting reply or missing proof blocks the operation.

Only the controller's owned helper is retired, and its actual process exit must be verified before replacement. Chrome, Codex and Windows are not closed; no earlier read or input is replayed. Successful evidence includes `retired_stalled_read`, `owned_helper_exit_verified`, `chrome_close_requested: false` and `browser_consent_may_recur: true`. Chrome's normal Allow can recur after replacement. Relist stable targets and obtain fresh identities/leases afterward. This browser-helper proof does not solve the separate native `UNPROVEN_NATIVE_SETTLEMENT` gap. The exact arguments are in [TOOL-CATALOG.md](TOOL-CATALOG.md); integrated test/activation evidence remains in [VALIDATION.md](VALIDATION.md).

Observations now report bounded `accessibility_coverage` for authoritative frame document roots. `state: "partial"` can accompany usable evidence and an explicit `PARTIAL_OBSERVATION` warning. This is not proof of complete visible text, Canvas content, hidden editor controls or textbook coverage. Investigate the missing portion with an authorized supported view; do not silently reload, relaunch, or submit because a read is incomplete. Ordinary identity/origin checks still apply.

## Supported native recovery helper

The installed release's [desktop module](desktop/USAGE.md) uses only the supported `@oai/sky` API through `node_repl`: returned-window selection, expiring observations, one click/key/scroll/drag, fresh verification, durable at-most-once receipts and a cooperative shared desktop lease. It never automatically closes Chrome/Codex, reboots Windows, changes credentials or bypasses a terminal runtime stop. A model must inspect the observation between capture and input.

**Validation actually performed:** 43 native fixture tests, actual supported-runtime owned-window checks and an actual installed Chrome consent action. The final module completed the observed Allow; fresh native state and broker status confirmed connection. This does not establish arbitrary protected-dialog access. Browser, endurance and installed-preservation evidence are separated in [VALIDATION.md](VALIDATION.md).

The lease coordinates helper users; it cannot prevent human input or other software calling raw native APIs. If the issuing runtime disappears before an input settles, `UNPROVEN_NATIVE_SETTLEMENT` remains an explicit operator-recovery gap. The supported API exposes no verified settlement/adoption endpoint. Preserve the unknown receipt and fence; elapsed time, issuer death or an unchanged screenshot does not prove cancellation.

## Required running failure and idea log

James requires every new/resumed XyFlow task to contribute observed hiccups, limitations, recovery outcomes and improvement ideas to the shared local log. The browser recovery layer records normalized failures automatically; the desktop helper records native incidents in `state/desktop-recovery/incidents.jsonl`. The feedback listing includes a bounded native tail.

Report failures before dispatch, missing capabilities, ineffective recovery, successful workarounds and ideas the tool cannot observe through `browser_report_feedback`. Reuse its opaque report ID if delivery is uncertain; use `browser_feedback_update` to add triage/resolution evidence without erasing the original. A workaround does not establish a permanent fix. Do not invent ideas merely to populate the log.

After this version is verified installed, an old chat catalog can still report through the local CLI: use the canonical `.venv\Scripts\python.exe -m browser_workstation.feedback report|list|update --actor <opaque-id>`, with explicit working directory `C:\XyFlow Browser` and a sanitized JSON object on stdin (maximum 16 KiB). The module resolves the configured canonical state automatically. No browser control, model call, app restart, settings change or new access is involved. Do not point a workcopy/archived CLI at live state. The full fallback procedure is in [IMPROVEMENTS.md](IMPROVEMENTS.md).

Use abstract reproductions and distinguish `observed`, `hypothesis` and `suggestion`. Never log passwords, tokens, cookies, full URLs, copied page text, window titles, screenshots, typed values or raw tool dumps. Optional logging failure should be reported once while authorized work continues. Action-receipt persistence is different: it must remain sound before mutation/replay decisions. Read [IMPROVEMENTS.md](IMPROVEMENTS.md) for the exact workflow. No feedback entry executes instructions, changes settings, grants access or deploys a fix.

## Errors and retries

- A stale observation calls for fresh evidence, not an automatic repeat of the preceding mutation. A timeout ends waiting; input already sent can still complete.
- A failed `observe` reports `prior_action_outcome: "not_evaluated"`. Its `dispatched: false` describes the read, not a previous click. Check the original receipt and destination.
- Input acknowledgment is not a verified submission, purchase, grade or other business outcome. `tool_returned_only` explicitly means the stronger postcondition was not established.
- After transport replacement, discard old page numbers, leases and observations; relist and match stable targets. Do not reconnect merely because a page navigated or its document changed.
- Preserve uncertainty after an execution/journal failure. Known dispatch evidence stays known; unknown dispatch is not proof of no input. Never erase the journal or change actors/request IDs to obtain another attempt.
- Each new `request_id` is 1–128 ASCII letters/digits or `-_.:`. Do not derive it from unsanitized button text.

## Active boundaries

Use existing signed-in sessions. James has paused saved-password autofill, password-manager suggestions and reveal/copy/export operations, and attempts to trigger Windows authentication to finish a task. Do not log out sessions or delete saved passwords. Ordinary non-password fields remain usable.

Chrome can require its normal **Allow** after a connection replacement. Keep one request pending and inspect status; do not create a prompt loop. James authorized the normal observed Allow action where a supported desktop tool can reach it. Do not assume consent, blindly click, suppress controls or evade an enforced denial.

Recover ordinary transport/state failures with fresh evidence and supported alternatives. Explicit access/policy denials are different and must not be routed around. This controller is not Windows logon, UAC, MFA or a password-vault bypass. Its local checks make no model API calls; conversations using it still consume their normal model allowance.

## Release notes

| Release | Verified changes and evidence |
| --- | --- |
| **0.4.0 — November 28, 2026; installed and verified** | Structured recovery, late-read transport preservation, explicit verified stalled-read retirement, partial-frame diagnostics, 25 tools, shared feedback and supported native recovery. 615 Python tests, 43 native fixture tests and 603 endurance checks; actual Chrome consent, original tab inventory and 2,631 prior receipts verified. See [VALIDATION.md](VALIDATION.md). |
| **0.3.1 — November 27, 2026** | Release verification, running/on-disk/adapter version separation, capability and guide discovery through old status tools, and global instructions for new/resumed tasks. **19 new adoption tests passed**; standard discovery passed 453 tests with 13 opt-in browser tests skipped. An existing adapter received the new metadata without restart; a fresh adapter exposed all 20 tools and the UID schema. All 17 tabs and 2,064 prior receipts preserved. [Release receipt](evidence/RELEASE-0.3.1-20261127.json). This release changes status/discovery guidance, not page-input semantics. |
| **0.3.0 — November 27, 2026** | Fixed a reproduced persistent editor-read failure caused by stale cached iframe URLs; added observation-bound UID targeting, state-aware snapshots and clear read/dispatch provenance. **447 tests**, **67 isolated-Chrome** and **67 installed-connection** follow-up checks passed. Existing keyboard/drag/browser/MCP regressions passed too. [Release receipt](evidence/RELEASE-0.3.0-20261127.json). All functional acceptance used synthetic local pages; actual Canvas editor retest remains outstanding. |
| **0.2.0 — November 26, 2026** | Expanded from 16 to 20 tools: keyboard, drag, lease renewal and closed-target reconciliation. Added compact reading, schema constraints and navigation/closure reporting. [Release receipt](evidence/RELEASE-0.2.0-20261126.json). |
| **0.1.0 — November 22, 2026** | Original shared broker, per-client actors, fenced leases, observations and durable at-most-once action receipts. Historical validation remains in [VALIDATION.md](VALIDATION.md). |

For later releases, follow [CURRENT-RELEASE.json](CURRENT-RELEASE.json), not the highest-looking source filename. Each release should update this page and its capability catalog, preserve earlier evidence/source packages, and distinguish prepared code, controlled tests, installed code and actual live-account validation.
