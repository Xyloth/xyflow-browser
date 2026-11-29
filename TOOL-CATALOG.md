# XyFlow Browser — 20 tools

Product name: **XyFlow Browser**. Author: **James Dye**. Stable MCP server ID: `xyflow-browser`; tool namespace: `mcp__xyflow_browser`.

These are the custom controller's tools. Chrome and the pinned Chrome DevTools MCP backend remain upstream dependencies.

Start with [UPDATES.md](UPDATES.md) and [CURRENT-RELEASE.json](CURRENT-RELEASE.json). `browser_status` exposes running/on-disk versions, capabilities, guide paths and `product.release.latest_verified`. New adapters separately identify `adapter.version` and their schema revision. An older conversation's cached catalog is not evidence that the current broker lacks a feature; refresh the catalog through a supported route or use a fresh client for missing tools/arguments.

| Tool | Purpose |
| --- | --- |
| `browser_status` | Check connection, active leases, unresolved actions and running source identity. Does not start a new Chrome connection. |
| `browser_list_pages` | List tabs visible to this controller. |
| `browser_observe` | Read a fresh bounded page snapshot and stable identity; obtain an observation token. Select snapshot-only, element-only, a subtree, or text-match context and paginate the result. |
| `browser_open_page` | Open an authorized HTTP(S) page with a durable action receipt. |
| `browser_navigate` | Navigate a tab after validating its lease and fresh observation. |
| `browser_click` | Click one exact role/name element; use an optional observation-bound `uid` to distinguish duplicate labels. Declare an intended tab closure with `expect: {"tab_closed": true}`. |
| `browser_press_key` | Send one supported key/chord to the current page focus with the same lease, identity fences and receipt as other mutations. |
| `browser_drag` | Drag exact accessible `source` onto exact `target`, optionally disambiguated by their observed UIDs and resolved in the same fresh document. |
| `browser_fill` | Fill an authorized web field; typed values are not written to the broker journal. Saved-password workflows are currently paused by James. |
| `browser_upload` | Select an explicitly authorized local file from an enrolled file root. No live file roots are currently enrolled. |
| `browser_screenshot` | Capture a browser page, not the Windows desktop. |
| `browser_acquire` | Obtain an exclusive lease for 1–120 seconds (default 60); return remaining expiry. |
| `browser_renew` | Extend this actor's exact live lease for 1–120 seconds from now. Cannot steal another actor's lease, revive an expired lease or renew an observation. |
| `browser_release` | Release this actor's exact lease. |
| `browser_receipt` | Retrieve the recorded result of this actor's request without repeating it. |
| `browser_reconcile` | Resolve an uncertain action after independently observing the destination. Never replays the action. |
| `browser_reconcile_closed` | Check an uncertain action against its original stable target's closure, without requiring a live source tab. Optional destination observation plus postcondition verifies that destination state separately. Never replays the action. |
| `browser_pause` | Block new controller mutations while permitting reads. Does not cancel input already sent. |
| `browser_resume` | Resume controller mutations after an authorized pause. |
| `browser_reconnect` | Replace the controller's browser transport and invalidate stale IDs/tokens/leases. Can trigger Chrome's normal existing-profile Allow dialog; not routine per-task initialization. |

Global operating instructions: `C:\Users\example-user\.codex\AGENTS.md`, section **XyFlow Browser default**. The project copy is `DEFAULT-BROWSER-NOTE.md`.

## Published argument constraints

- New action `request_id`: 1–128 ASCII letters/digits or `-_.:`; schema pattern `^[A-Za-z0-9_.:-]+$`. For example `order-20261126:step-1`. Never incorporate an unsanitized button label. Historical receipt IDs retain lookup compatibility.
- `ttl`: integer 1–120 seconds on both acquire and renew. These limits are in the JSON schema and descriptions. The prior adapter already emitted these bounds; the November 26 tests verify their presence over real MCP stdio as well as direct catalog discovery.
- Every mutation retains `page_id`, `lease_token`, `expected_epoch`, `observation_token`, and a unique action `request_id`. Reusing an ID reads the earlier receipt; it does not repeat input.
- `target_id` in closed-target reconciliation is the original stable 64-character lowercase hexadecimal identity, never a recycled numeric page ID.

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

Snapshots preserve control state: `[selected]`, `[checked]`, `[expanded]`, `[disabled]`, and `[required]`; explicit false is shown as `[selected=false]` (and equivalent state names), and mixed checkboxes as `[checked=mixed]`. Snapshot-only output advertises `snapshot_schema: "role_name_state_no_transient_uid_v2"`. Changes in these states also change the snapshot pagination digest, so callers can detect a changed page between chunks.

Safe displayed values are limited to selected option labels for combobox/listbox controls (`value_source: "selected_option_labels"`) and backend-provided numeric range values (`value_source: "numeric_range"`). Textbox, password, and editable-text values remain omitted. The snapshot and structured elements describe the same states; compact reading does not silently discard a selected filter.

## Navigation and closure outcomes

An input acknowledgement, a verified destination and a verified business result are separate facts. A stale post-action snapshot does not mean the click failed; inspect returned navigation evidence, obtain a fresh observation, and retain the original request ID. Never click again merely because navigation raced the snapshot.

Use `expect: {"tab_closed": true}` only when the intended action closes its own tab. This expectation is exclusive with `url`/`text`. Verified closure means the original stable target closed; it does not by itself prove a grade, submission or payment.

For an unexpected closure with an unknown receipt, call `browser_reconcile_closed` with that request ID, current epoch and original stable target ID. To separately check a surviving destination, provide all three of `destination_page_id`, `destination_observation_token`, and `expect` containing `url` and/or `text`. Closure-only evidence preserves unknown business outcome. A destination postcondition demonstrates the observed state, not that the uncertain click caused it. No reconciliation path automatically replays input.

## Rollout identity

These are the updated source/API contracts. An already running broker or MCP adapter does not hot-load source changes. Check the release evidence and `browser_status` running fingerprint before claiming these capabilities are active in the shared installed connection. Source tests and isolated Chrome tests are not live signed-in-session acceptance.

Suggested independent-instance check: discover the XyFlow Browser tools, call status and list pages, then observe an explicitly chosen ordinary tab. Confirm its actual URL/title, report the connection state and actor ID, and leave existing tabs and saved-password controls untouched. A full controlled test is `tests/integration_enrolled_browser.py --approved-live-profile`; it creates its own local fixture tab and verifies actual submission counts while preserving the existing HTTP tab URL inventory.
