---
name: xyflow-recovery
description: Recover authorized XyFlow browser and Windows desktop tasks after stale observations, cache mismatches, timeouts, modal dialogs, or connection failures, preserving uncertain action receipts and other instances' work.
---

# XyFlow recovery

Continue recoverable work through fresh evidence and a materially different supported approach. One failed tool call is not task completion. Verify the requested outcome; preserve unknown outcomes instead of repeating consequential actions.

## Establish current capability and identity

Read `C:\XyFlow Browser\UPDATES.md` and `CURRENT-RELEASE.json`; use `TOOL-CATALOG.md` for current arguments. Call `browser_status` and require `build.source_matches_startup: true`; compare `product.release.latest_verified` and source identity with the release pointer. Old conversation schemas can differ from the running broker. Use supported discovery/refresh; never restart shared apps or create another broker just to refresh a catalog.

For ordinary web UI, prefer the canonical XyFlow tools and existing signed-in session. Preserve stable target ID, actor/client ID, epoch, lease, observation token, and request ID. Connectors/APIs remain suitable when they directly support the authorized task.

## Classify before recovering

| Observed condition | Next action |
|---|---|
| Stale element/document snapshot, successful navigation followed by stale output | Reobserve the stable target/destination and inspect its receipt. Do not repeat the initiating click. |
| Cache/index mismatch, overlapping/modal window, stale native handle | Relist and bind the exact current returned window; inspect a fresh native screenshot/tree. Change selector only after checking whether the first input occurred. |
| Read/transport timeout | Inspect `browser_status.browser_connection.read_recovery` and outstanding receipts. While `pending_read_count > 0`, use non-starting status only: no read/input/reconnect. Once drained, inspect any sticky `late_terminal_notice_pending` and `last_late_code` as described below before selecting a next action. A live transport alone does not prove handler settlement. |
| Mutation timeout or ambiguous tab closure | Preserve the original request ID. Check receipt and fresh destination/tab evidence; do not replay with a new ID. Expected-close support is described in the current catalog. |
| Pending Chrome Allow | Keep one connection attempt pending. Use normal Allow only with the user's authorization, a visible exact target, and a supported runtime that permits the action. Never guess coordinates or assume consent. |
| Explicit runtime policy/access denial, user stop, locked desktop | Stop that operation. Do not reset, switch tool/model, or launch another wrapper to evade the stop. Continue only independent work permitted by the controlling instruction. |

After a genuine reconnect, discard numeric page IDs, leases, and observations; relist stable targets. Recover a departed actor through supported actor recovery before reading its receipts. A changed document by itself does not justify reconnecting Chrome.

`late_terminal_notice_pending` is sticky: status polling does not consume it, so never poll waiting for it to clear by itself. Inspect `last_late_code` immediately. Respect policy/access stops and blocked authentication; choose a consent/dialog remedy only if separately authorized and reachable through a supported path. Only an otherwise-permitted next stateful call may surface the preserved earlier error **before dispatching new work**; inspect that result and reassess before another call. Do not send a mutation or reconnect just to clear the notice, and do not treat that preserved error as proof that earlier input failed.

For a read that remains provably stalled, the current candidate supports one explicit exception: `browser_reconnect(retire_stalled_read=true, expected_epoch=..., incident_id=...)`. Read the current catalog first. The incident must be this actor's unresolved `READ_TIMEOUT`/`READ_STALLED`, matching the current epoch and original `read_token`; backend health must prove the exact helper/all pending operations are eligible pure reads/status after their deadlines and grace. Foreign leases, any uncertain/in-flight input, late policy/auth/consent/dialog stops, changed proof or missing helper-exit confirmation block retirement. Never invoke it automatically after a timeout. Only the owned helper is retired, with exit verified before replacement; Chrome/Codex/Windows stay open, normal Chrome consent may recur, and no old read/input is replayed. Relist targets afterward. This browser proof does not clear native `UNPROVEN_NATIVE_SETTLEMENT`.

## Supported desktop component

Read the installed `computer-use` skill and its current `guidance.md`, `api.md`, and `confirmations.md` before using Windows controls. Use its supported `node_repl` and `@oai/sky` entry point. Read `C:\XyFlow Browser\desktop\USAGE.md` for wrapper APIs and multi-monitor coordinate binding; the canonical installed module is `C:\XyFlow Browser\desktop\recovery.mjs`.

Use `createDesktopRecovery` with the canonical shared `state\desktop-recovery` directory, then acquire its desktop lease. List/select exactly one returned window, observe, **end the call and inspect**, send one supported input, then inspect the fresh verification. A successful input acknowledgement does not establish task completion. Do not reuse old screenshot IDs or accessibility indexes. Do not mix native control drivers or call helper protocols.

The wrapper provides click/key/scroll/drag, ephemeral observations, durable at-most-once receipts, failure classification, and a cooperative lease. It cannot control raw-sky users or physical keyboard activity. It neither implements credential entry nor grants authority over security prompts. Saved-password autofill/reveal/export remains paused; do not trigger it as a recovery technique.

If status reports `UNPROVEN_NATIVE_SETTLEMENT` after the issuing runtime disappears, preserve the unknown receipt and fence. The supported native API currently offers no verified command-settlement/adoption route. Do not infer cancellation from issuer death, elapsed time, or a fresh screenshot; report that precise remaining recovery gap instead of silently clearing the ledger.

## Cancel, relaunch, and shared work

An ordinary Cancel/Escape may be appropriate when the user authorized dismissing that exact dialog and its effect is known. Observe the dialog and verify dismissal. Do not interpret generic frustration, a recovery task, or a historical one-time permission as standing permission to discard unsaved work, terminate Chrome/Codex, reboot Windows, or change security settings.

If a browser restart is specifically authorized for the current incident, first inspect shared leases/in-flight actions and preserve actor/request receipts and required task state. Do not interrupt another instance's work. Use the supported authorized process lifecycle route and verify the restored session; this desktop wrapper never force-closes applications. Chrome consent may recur after connection replacement; do not promise permanent consent.

## Record problems without adding checkpoints

The desktop wrapper automatically appends sanitized incidents to the canonical `state\desktop-recovery\incidents.jsonl`. The browser recovery layer records normalized failures as advertised in its current tools. Record additional capability gaps, recovery outcomes, and improvement ideas with `browser_report_feedback` when available; use `browser_feedback_list` to inspect accumulated notes. Separate observed facts from hypotheses and suggestions. Include release/stage/error code and opaque request IDs, never credentials, page text, full URLs, screenshots, window titles, or typed values. If optional logging fails, report it once and continue authorized work; receipt persistence failure must still prevent unsafe replay.

Once the new release is verified installed, old MCP catalogs can log through the canonical local CLI: `C:\XyFlow Browser\.venv\Scripts\python.exe -m browser_workstation.feedback report|list|update --actor <opaque-id>`. Use explicit working directory `C:\XyFlow Browser`; provide sanitized JSON on stdin, at most 16 KiB. State is resolved automatically from canonical configuration. Retain actor/report/update IDs. This is logging only, without browser control, model calls or settings changes; never run a source-copy CLI against live state or use it to evade a stopped operation. Read canonical `IMPROVEMENTS.md` for full examples.

Report completion only after the actual destination/task result is observed. If a blocker remains, state its exact stage, whether input was dispatched, the preserved receipt, and the specific missing action. Do not describe a prepared source build, simulation, or successful click as live end-to-end completion.
