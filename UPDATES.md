# XyFlow Browser — notes, updates and operating guide

Canonical project: `C:\XyFlow Browser`  
Product author: James Dye. Stable MCP server: `xyflow-browser`. Tool namespace: `mcp__xyflow_browser`.

This is the entry point for new **and resumed** AI conversations using XyFlow. Use the latest verified installed release, not a remembered version number or an archived source copy. [CURRENT-RELEASE.json](CURRENT-RELEASE.json) identifies that release; [TOOL-CATALOG.md](TOOL-CATALOG.md) describes exact arguments; [VALIDATION.md](VALIDATION.md) records tests and limits.

## Start each browser task here

1. Read the current release pointer and call `browser_status`. Require `product.release.latest_verified: true` and `build.source_matches_startup: true`. Status exposes the loaded `product.running_version`, parsed `on_disk_version`, supported tools/capabilities and guide/evidence paths. It compares versions and fingerprints against the pointer and verified installation record. Missing/malformed/unverified records cannot claim to be latest. Older brokers without these fields need an explicit comparison of `CURRENT-RELEASE.json.production_source_sha256` and `build.startup_source_sha256`.
2. Check the current tool catalog for the capability needed. The browser API has **20 tools**. Keyboard/reorder needs `browser_press_key`; drag needs `browser_drag`; duplicate-label targeting needs the optional `uid` in mutation target schemas. A catalog with 16 tools or without `uid` is older even when its shared broker is current.
3. Call `browser_list_pages`, then take a fresh `browser_observe` on the intended tab. Verify the actual URL and stable `target_id`. Numeric page IDs alone do not identify a tab across reconnects.
4. Before input, acquire the tab's lease and retain this actor's `client_id`, epoch, observation token, lease token and request ID. Verify the requested result afterward. Release the lease when finished.

If status reports a source mismatch, stale release, unavailable journal, pause, or connection issue, state that exact condition. Do not pretend the latest release is active. Preserve receipts and existing work while the release owner handles any necessary controlled update. Read-only status does not initiate Chrome consent.

## Older conversations and adapters

All normally registered XyFlow clients connect to **one shared local broker**. They do not need separate browser installations. New broker behavior applies to calls reaching that broker, but already-running adapters and conversation tool catalogs can retain older schemas or tool names. Version 0.3.1 advertises its release, capabilities and guide through the existing `browser_status` response, so an adapter started before the update receives that information without being restarted. New adapters also report their own `adapter.version` and `catalog_revision`; absent adapter metadata means its catalog version is unknown, not current. Status does not claim to refresh a conversation's tool catalog.

Use the application's supported tool-catalog refresh if available. Otherwise continue independent work and use a fresh conversation/client for the missing capability. Do not invent tool names or unsupported arguments merely because they appear in these notes. Do not restart Chrome, Codex, Windows or the shared broker, steal a lease, or launch another broker just to refresh a chat's catalog. Nothing here can retroactively change instructions already loaded into another active conversation.

A new random adapter actor does not own the old actor's receipts. If an adapter exited during uncertain work, preserve its actor/request IDs and use the documented explicit `--client-id` / `--recover-client` flow only after that process has exited. Never give every instance one fixed actor or replace an uncertain request with a new ID.

## Capabilities to use

| Need | Supported approach |
| --- | --- |
| Read a page | `browser_observe`; choose `output: "snapshot"` to avoid duplicate element/text output. Use `max_chars`, pagination, exact semantic `subtree`, role/name filters, or `text_contains` with surrounding context. Compare document/target identity and `content_sha256` between chunks. |
| Click duplicate labels | Request `elements` or `both`, identify the intended node and add its returned `uid` to exact `role`/`name`. Use that same observation's token. A removed/replaced/foreign UID is rejected, never redirected to another matching label. Snapshot-only reads cannot supply UID-bound targets. |
| Read selected filters | Snapshots and structured elements preserve known selected, checked, expanded, disabled and required states. Safe select/listbox values derive from selected-option labels. Missing state is not invented as false; arbitrary text/password values are omitted. |
| Keyboard ordering/matching | Focus the observed item with a click, then use separate `browser_press_key` actions such as `Space`, `ArrowDown`, `Space`. Reobserve between steps and check the resulting order. The page may start its destination cursor at the first drop zone. |
| Drag and drop | `browser_drag` between two freshly observed accessible elements, with optional observed UIDs. Verify the resulting application state. There is no arbitrary screen-coordinate or native desktop drag tool in XyFlow. |
| Read/edit rich editors | Stable `document.write` iframe editors and hidden-editor/raw-HTML fixtures are supported by the 0.3.0 identity fix. Real document changes still invalidate observations. The actual reported Canvas editor was not retested; not every editor/frame type is guaranteed. |
| Fill ordinary fields | `browser_fill` with exact observed targets. This does not authorize saved-password workflows. |
| Capture a page | `browser_screenshot`. It captures the browser page, not protected Windows dialogs. |
| Longer task | Acquire/renew a lease for **1–120 seconds**. `browser_renew` extends only the caller's live lease and does not refresh its observation. |
| Action closes its own tab | Declare `expect: {"tab_closed": true}` before input. Verify the original stable target closed; check the surviving destination separately for any business result. Unexpected closure remains uncertain until reconciliation. |
| Inspect uncertain input | `browser_receipt`, fresh observation, then supported reconciliation. `browser_reconcile_closed` can use closed-target evidence without a live source tab. None of these replay the input. |

The full [20-tool catalog](TOOL-CATALOG.md) also covers opening/navigating tabs, scoped uploads, pause/resume and transport recovery. Live uploads are currently unavailable because **no file roots are enrolled**. Verified downloads, JavaScript modal handling, arbitrary native controls and unsupported frames may need another supported route. Do not infer those capabilities from a successful ordinary click.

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
| **0.3.1 — November 27, 2026** | Release verification, running/on-disk/adapter version separation, capability and guide discovery through old status tools, and global instructions for new/resumed tasks. **19 new adoption tests passed**; standard discovery passed 453 tests with 13 opt-in browser tests skipped. An existing adapter received the new metadata without restart; a fresh adapter exposed all 20 tools and the UID schema. All 17 tabs and 2,064 prior receipts preserved. [Release receipt](evidence/RELEASE-0.3.1-20261127.json). This release changes status/discovery guidance, not page-input semantics. |
| **0.3.0 — November 27, 2026** | Fixed a reproduced persistent editor-read failure caused by stale cached iframe URLs; added observation-bound UID targeting, state-aware snapshots and clear read/dispatch provenance. **447 tests**, **67 isolated-Chrome** and **67 installed-connection** follow-up checks passed. Existing keyboard/drag/browser/MCP regressions passed too. [Release receipt](evidence/RELEASE-0.3.0-20261127.json). All functional acceptance used synthetic local pages; actual Canvas editor retest remains outstanding. |
| **0.2.0 — November 26, 2026** | Expanded from 16 to 20 tools: keyboard, drag, lease renewal and closed-target reconciliation. Added compact reading, schema constraints and navigation/closure reporting. [Release receipt](evidence/RELEASE-0.2.0-20261126.json). |
| **0.1.0 — November 22, 2026** | Original shared broker, per-client actors, fenced leases, observations and durable at-most-once action receipts. Historical validation remains in [VALIDATION.md](VALIDATION.md). |

For later releases, follow [CURRENT-RELEASE.json](CURRENT-RELEASE.json), not the highest-looking source filename. Each release should update this page and its capability catalog, preserve earlier evidence/source packages, and distinguish prepared code, controlled tests, installed code and actual live-account validation.
