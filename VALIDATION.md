# XyFlow Browser and desktop recovery 0.4.0 — November 28, 2026

**Installed, connected and verified.** The canonical installation remains authoritative through `CURRENT-RELEASE.json` and live `browser_status`. Prepared code and owned fixtures do not prove installation or user-profile consent.

| Evidence | Result and scope |
|---|---|
| Full Python discovery with both owned-Chrome flags enabled | **615 passed, zero skipped**, including the final status-poll regression and shared-log configuration test. `evidence/recovery-unit-release.log`; 68.4 seconds. |
| Planner state exploration | 17,680 synthetic state combinations, within three unittest methods; not additional independent tests. |
| Supported native desktop helper | **43 Node fixture tests**, including the final ephemeral error-diagnostic correction. Actual Windows `@oai/sky` fixture acceptance: 13 checks on an owned Tk window, four reconciled actions, duplicate-input suppression, observed modal dismissal and released shared lease. `evidence/native-acceptance-040.json` identifies that tested module hash. Subsequent installed Chrome consent validation is recorded separately. |
| Nested frame and reactive input recovery | 25 real isolated Chrome checks, including 13 nested frame documents, hidden/inert duplicate controls, reactive input events, exactly-once submission, frame churn and an actual omitted-frame diagnostic. `evidence/recovery-owned-browser.json`. This is not a vendor-training or React-specific reproduction. |
| Existing functionality | 40 owned-browser, 54 capability, 67 editor-followup and 29 MCP acceptance checks. Corresponding November 28 files are under `evidence/`. |
| Endurance with actual helper crashes | 603 checks, 24 cycles, two MCP clients, 95 seconds of real idle time, three owned helper crashes and 48 submissions exactly once; 98 durable actions. `evidence/owned-soak-20261128-150351.json`. Chrome test profile was isolated and closed afterward. |
| Shared feedback | Real Windows named-pipe broker and fresh MCP adapter checks, concurrent/idempotent writes, transaction rollback, durable triage, redaction, old-catalog CLI, automatic failure/partial/recovery events and no competing log on bad configuration. Included in unittest totals. |

Initial failing tests and corrected harness assumptions remain in `evidence/`. Current recovery deliberately requires explicit reconnect after genuine helper death; an old soak expectation of automatic reconnect was updated accordingly. Fixture assertions remain separate from unique unittest totals; they are not added into a misleading grand total.

## Actual installed acceptance

The final controller runs source `45da47bb41539eacbe07c7a8d3771148907d3791c4c769bf23e4cc637cacd19a` and is unpaused. Original 16 tab URL inventory entries and all columns of 2,631 existing action receipts survived unchanged; 17 tabs were present afterward. The old listing did not expose stable target IDs, so tab proof uses URL multiplicities, not invented target identity. Two historical unknown receipts remain unchanged.

Two controlled controller-only loads were needed: the first live test exposed omitted native error detail, then the narrow diagnostic correction passed five added tests and was activated. The final native module hash is `e7e67b9993face27dc9f83c97ae411cb3499934cd7dd0551306e7c3dbcb98b91`. On that exact module, an observed coordinate click completed Chrome's normal existing-profile Allow; fresh native state and broker connection status verified it. This does not prove universal protected-dialog access or permanent consent. The first indexed click returned unknown; it was reconciled as not applied against the still-pending dialog before the alternative input. No user-page form, login or submission was performed.

Installed evidence: `evidence/installed-preservation-040.json`, `evidence/installed-native-consent-040.json`, `evidence/RELEASE-0.4.0-20261128.json`. A fresh Codex app-server discovered all 25 tools without a model turn. Existing chats can retain older schemas; the shared broker and local feedback fallback remain available.

## Remaining boundaries

- An actual enforced policy/access stop remains a stop. Supported recovery never suppresses consent or changes Windows/browser security settings.
- A failed pure read can drain without replacing the connection. Explicit retirement of an irrecoverably stalled owned helper requires current epoch/incident/read-token proof, no conflicting leases or uncertain input, and verified helper exit. Chrome itself is preserved; replacement can still require consent.
- If a native input issuer disappears before settlement, the supported runtime provides no verified adoption/command-status mechanism. `UNPROVEN_NATIVE_SETTLEMENT` preserves the receipt and blocks replay; elapsed time or a new screenshot is not cancellation evidence.
- Desktop leases coordinate clients using this wrapper, not physical users or other native drivers. Native execution still depends on the installed supported runtime.
- Feedback is local and sanitized. A model must report workflow limitations and ideas that never reached a tool. Logging is not automatic authority to deploy a suggestion.
- These changes do not fix PC power loss, Windows login, ISP outages or the unresolved AC-restore hardware test. No such changes were made in this release.

## Reproduce validation

```powershell
$env:WORKSTATION_OWNED_EDITOR = '1'
$env:WORKSTATION_OWNED_AUDIT = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --test tests\test_desktop_recovery.mjs
.\.venv\Scripts\python.exe tests\integration_recovery_browser.py
.\.venv\Scripts\python.exe tests\integration_soak_owned.py
```

For native fixtures, follow `desktop/USAGE.md` and the installed supported computer-use skill. No automated command above operates the user's pages or restarts their applications.

---

# Historical XyFlow Browser 0.3.1 adoption review — November 27, 2026

**Installed, connected and verified.** Running fingerprint: `2d0b7ef2a3afb7744569eb04ff7bb5fae6689234ecc814d04b278353f2d69f4b`. `CURRENT-RELEASE.json` and the installed evidence match; live status reports `product.release.latest_verified: true`. The central [updates and capabilities page](UPDATES.md) is linked from global Codex instructions, the repository instructions, README, tool catalog, new MCP instructions and runtime status for old adapters.

- Standard discovery: **453 passed; 13 existing opt-in browser tests skipped** (466 discovered), including **19 new adoption tests**. `evidence/adoption-full-20261127.log`. Page-input code is unchanged from the fully tested 0.3.0 release below; its real editor/input acceptance was not relabeled as rerun for this metadata-only release.
- The new tests cover version/source drift, missing/malformed/oversized records, unverified installation receipts, safe nonexecuting version parsing, legacy status wire shape in a real isolated Windows broker, and adapter/broker identity separation. Status performs bounded local reads and never starts a browser connection.
- An actual pre-upgrade adapter retained its actor, received the new running version/capabilities/notes without restart, and subsequently reported the verified current release. A fresh adapter independently passed **10 read-only live-broker/catalog checks**, including all 20 tools, the UID schema and latest-release verification. `evidence/adoption-fresh-adapter-20261127-111339.json`.
- Fresh installed Codex discovery found all 20 tools and UID schema without a model turn: `evidence/codex-discovery-20261127-111107.json`. This checks a new app-server; it does not establish that active chat catalogs were refreshed.
- All **17** original tab URL entries and all columns of **2,064** prior action receipts were preserved. No inputs or new test tabs were sent to browser pages during this adoption check. One controller-only reload was performed; Chrome, Codex and Windows were not restarted. The one pre-existing unresolved action remains unchanged.

See `evidence/RELEASE-0.3.1-20261127.json` and `evidence/installed-adoption-20261127.json`. Run `python tests/integration_adoption_status.py --enrolled --require-latest` for the read-only installed version/catalog check. Missing or malformed release pointers/evidence never report latest. Existing tool catalogs may need a supported refresh or fresh conversation to expose new tool names/arguments; no claim of retroactive catalog replacement is made.

---

# Historical XyFlow Browser 0.3.0 follow-up review — November 27, 2026

**Release status: installed, connected and verified at 11:04 a.m. Eastern.** The running broker's source fingerprint matches the frozen release. It is unpaused, with zero active leases and its one pre-existing unresolved action unchanged. Activation reloaded only the existing controller task; Chrome, Codex and Windows were not restarted. The November 26 release remains preserved below and in its original source ZIP.

Scope: the follow-up report described duplicate labels, omitted selected-state text, confusing navigation/read-error provenance, and persistent observations failing with an open discussion editor. Development used deterministic fixtures and owned local Chrome pages. **No reported course, exam, assignment, discussion or grade page was opened, submitted or changed for this work.** Live Canvas reproduction remains unverified.

| Follow-up issue | Source behavior and evidence boundary |
| --- | --- |
| Duplicate accessible labels | A mutation target can add an observed `uid` while retaining exact role/name. The actor's observation token binds only elements actually returned, including pagination/filter limits. A full fresh snapshot must retain that exact UID, role/name, document, stable target and epoch. Node replacement, changed labels, expired/foreign observations and unreturned UIDs are refused. There is no ordinal or suffix-based retargeting. Unscoped duplicate labels still fail as ambiguous. |
| Snapshot state omission | Full, filtered and compact snapshots carry selected, checked, expanded, disabled and required states, including explicit false/mixed states. Safe combobox/listbox values are derived from selected option labels and identified as `value_source=selected_option_labels`. Arbitrary typed/password values remain omitted. Snapshot-only output uses `role_name_state_no_transient_uid_v2`; state changes alter the pagination content hash. |
| Failed read confused with earlier input | Failed observations identify their operation and `failure_stage=observation`, state `prior_action_outcome=not_evaluated`, and forbid automatic replay. `dispatched=false` applies to that call, not an earlier click. Mutation preflight, acknowledged input and post-action observation remain distinct. Bounded diagnostics retain reason/phase and frame counts without raw URLs, frame IDs or unrestricted error text. |
| Stable editor repeatedly rejected | An owned `document.write` iframe reproduced a stale Puppeteer cached URL while CDP reported a stable inherited document URL. Identity now compares two complete authoritative CDP frame/loader/context/origin proofs instead of requiring cache equality. Exact frame/client/parent coverage, opaque-origin rejection and first/last snapshot identity checks remain. Real replacement and simulated loader/context/origin races continue to be rejected. This establishes a concrete controlled cause and correction; it does not establish the exact cause of every live Canvas failure. |

The pinned backend's `TextSnapshot` assigns/reuses element UIDs using loader/backend-node identity. The new core path requires the same observed UID in fresh evidence; it does not infer identity by array position or by stripping UID prefixes. A different backend UID requires a new observation even when the label appears unchanged. Snapshot-only observations contain no target UIDs; callers needing duplicate-label targeting must request elements or both. Observation subtrees remain exact semantic selectors because that read call has no incoming observation token to bind a UID.

## November 27 release finalization

| Validation | Final result and scope |
| --- | --- |
| Combined unique unittest total | **447 passed, zero skipped**, with both opt-in Chrome flags enabled. `evidence/full-real-20261127-release.log`. Includes deterministic backend/core cases, actual Windows IPC/process tests and 13 opt-in real Chrome cases. |
| Dedicated UID/state regressions | **33 passed**, included in the 447 above. `tests/test_core_observed_targets.py`. |
| Identity proof and editor regressions | **10 passed**, included above: six real Chrome editor cases and four boundary tests; one boundary test executes the actual JavaScript helper against ten simulated CDP races. |
| Failure provenance regressions | **10 passed**, included above, including acknowledged/uncertain input followed by completion-journal failure. Known dispatch is retained; unknown dispatch is null, never falsely preflight. |
| Owned MCP follow-up acceptance | **67/67 passed**. `evidence/editor-followup-owned-20261127-110136.json`. Repeated rich/raw editor reads and independently verified edits, duplicate button/link selection, stale/missing UID refusal, state and value redaction, exact pagination. |
| Existing capability/browser/MCP regressions | **54/54, 40/40, 29/29 passed**. `capabilities-owned-20261127-110005.json`, `isolated-browser-20261127-110030.json`, `mcp-owned-browser-20261127-110022.json` under `evidence/`. These are separate acceptance assertions, not added to the unique unittest count. |
| Fresh Codex tool-schema discovery | **20 tools**, including the new UID target schema, discovered by a fresh installed app-server without a model turn. `evidence/codex-discovery-20261127-110027.json`. Existing chats may retain older schemas. |
| Accepted frozen-source fingerprint | `3d195ff4d2414b030b976576ae8b7d1b8fc21b247345327ea962203381bc0f9c` |
| Installed source, connection and live acceptance | **67/67 passed** through the existing enrolled connection, using five newly created loopback tabs only. `evidence/editor-followup-enrolled-20261127-110330.json`. Running fingerprint independently matched: `evidence/installed-editor-followup-20261127.json`. |
| Pre-existing tab and journal preservation | All **17** original URL inventory entries preserved; all five test tabs closed. All columns of **2,054** original receipts unchanged; current total 2,064, no prepared/in-flight actions. `evidence/journal-preservation-20261127.json`. |

Initial failures remain in `evidence/`. The editor's original failing controlled reproduction is `editor-owned-before-20261127.jsonl`. Three early integration runs exposed harness errors (invalid test-pipe prefix, an assertion using an observation invalidated by a prior mutation, and an assumption that omitted unchecked state would be explicitly false); the harness was corrected, and its accepted final run is cited above. Known false/mixed states are displayed when supplied by the backend; missing state is not invented. The exact historical Begin tool response could not be recovered: its durable journal shows one acknowledged successful dispatch, so this release does not claim that live click was proven to have returned a false dispatch flag. Separately reproduced post-dispatch journal-failure provenance is fixed and regression tested.

## Reproduce the November 27 verification

Run from `C:\XyFlow Browser` using the existing environment. These commands do not activate the shared controller or open course pages:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
$env:WORKSTATION_OWNED_EDITOR = '1'
$env:WORKSTATION_OWNED_AUDIT = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
Remove-Item Env:\WORKSTATION_OWNED_EDITOR, Env:\WORKSTATION_OWNED_AUDIT
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_core_observed_targets.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_error_provenance.py -v
node tests\test_document_identity_helper.mjs
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_backend_editors.py -v
$env:WORKSTATION_OWNED_EDITOR = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_backend_editors.py -v
Remove-Item Env:\WORKSTATION_OWNED_EDITOR
$env:WORKSTATION_OWNED_AUDIT = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_backend_audit.py -v
Remove-Item Env:\WORKSTATION_OWNED_AUDIT
.\.venv\Scripts\python.exe tests\integration_editor_followup.py
.\.venv\Scripts\python.exe tests\integration_capabilities.py
.\.venv\Scripts\python.exe tests\integration_owned_browser.py
.\.venv\Scripts\python.exe tests\integration_mcp_owned.py
.\.venv\Scripts\python.exe tests\integration_codex_discovery.py
.\.venv\Scripts\python.exe -m compileall -q browser_workstation tests run_mcp.py run_broker.py
```

The helper and core fixtures exercise actual implementation code with simulated observations/events. The opt-in editor/audit suites and default integration programs launch only owned isolated Chrome profiles and loopback fixture websites. They are actual browser tests, not live-account validation. Explicit fault injection in integration reports remains labeled separately. The discovery command checks a fresh installed Codex app-server's schema; it does not prove that an existing chat refreshes tools.

After authorized activation, `python tests/integration_editor_followup.py --enrolled` is the live-connection acceptance command. It was run successfully for this release. It uses newly created local fixture tabs, checks the pre-existing tab inventory, and does not navigate the reported coursework or replace the shared transport. This is live connection validation on synthetic pages, not a test of the actual Canvas assignment editor.

## Remaining boundaries for 0.3.0

- No blanket promise that all rich editors, cross-origin frames or canvas controls are supported. The fixed `document.write` case is reproduced; the exact live Canvas editor remains untested. No partial-observation or frame-exclusion bypass was added.
- No arbitrary text-field/password values are exposed to satisfy the current-value request. Selection-derived values describe observed option labels; editable text can differ and remains omitted. Numeric backend value collection was not expanded in this task.
- UID disambiguation still needs fresh labels, an owned live lease and observation, and a valid request ID. Broker fencing cannot make human/unrelated automation changes atomic with input.
- A failed read does not undo input, cancel a running exam, prove a submission failed, or authorize replay. Inspect the original receipt and independently observe the destination. Unknown outcomes remain unknown until supported reconciliation.
- No new upload roots, credential storage, password-vault workflows, security settings, remote access or external service deployment are part of this update. Chrome consent behavior is unchanged; existing-profile reconnect can require another normal Allow.
- These local checks make no model API calls. Normal AI conversations using the tools still consume their usual allowance.

---

# Historical 0.2.0 capability review — November 26, 2026

**Release status: installed, connected and verified.** The final pre-input failure-classification correction passed both ledger regressions and actual owned Chrome controls: impossible drag preparation emitted zero dragstart/mousedown events, returned a definite failure, and allowed a fresh keyboard action. Once input starts, errors remain uncertain. The running production fingerprint is `64f165e78ce5d565dd778c5e70c21a41f2bdec7a9b81b4529cdcad4a061a98e7`. Final live checks found an unpaused controller, zero active leases, all 12 original tabs preserved with temporary tabs closed, and the pre-existing unresolved action unchanged. See `evidence/installed-capabilities-20261126.json` and `evidence/RELEASE-0.2.0-20261126.json`.

The user supplied six observed gaps from a completed coursework task. Development and acceptance used controlled local fixtures; the completed course workbook, its exam and the grade were not reopened or changed.

| Requested improvement | Implemented behavior |
| --- | --- |
| Keyboard and reorder | `browser_press_key` sends one supported page key/chord; `browser_drag` resolves exact accessible source/target elements. Both retain leases, document/target fencing, request IDs and receipts. Controlled tests cover six-item keyboard ordering, three-zone matching, pointer drag and duplicate-action suppression. |
| Expected tab closure | `expect: {"tab_closed": true}` verifies the original stable target disappeared from authoritative target inventory. `browser_reconcile_closed` can inspect an unknown receipt without a live source tab and can separately check fresh destination evidence. Unexpected closure remains an unknown business outcome. |
| Navigation races | Acknowledged input and post-action observation failure are distinguished. Bounded fresh destination reads never replay the input or reconnect merely because a document changed. |
| Lease ergonomics | `browser_acquire` and new `browser_renew` publish the inclusive 1–120-second range and return expiry information. Renewal requires the same actor's live lease and epoch; it does not revive expired observations. The earlier schema already emitted TTL bounds; this release improves descriptions and explicitly tests emitted schemas. |
| Request ID ergonomics | New mutations publish and validate 1–128 ASCII letters/digits or `-_.:`. Historical receipt lookup remains compatible. Invalid IDs fail before dispatch. |
| Compact observations | `output` selects snapshot, elements or both; `max_chars`, pagination, exact `subtree`, `text_contains` and `context_chars` bound returned content. Returned metadata identifies truncation and offsets; target checks still use fresh complete evidence. |

The catalog now contains **20 tools**, adding **`browser_press_key`, `browser_drag`, `browser_renew`, and `browser_reconcile_closed`**. See `TOOL-CATALOG.md` for the exact contracts and supported key enum.

## Final November 26 evidence

| Validation | Final result and scope |
| --- | --- |
| Unit/protocol coverage | 387 unique tests passed: 380 standard tests plus seven opt-in real-Chrome tests. The standard discovery run reported 387 tests with seven skipped; the explicit backend audit included those seven and 14 overlapping tests. Includes fake backends and actual Windows IPC/process tests; these are not all browser tests. |
| New capabilities, isolated Chrome | 54 checks passed through real MCP stdio, named pipes and owned headless Chrome. Explicit lost-response injection is labeled separately from actual browser actions. |
| New capabilities, enrolled Chrome | 50 checks passed on new controlled local fixture tabs in the existing authorized connection. No coursework content was accessed. |
| Existing isolated-browser regressions | 40 checks passed. |
| Existing full-MCP regressions | 29 checks passed. |
| Fresh installed Codex discovery | All 20 tools discovered, including the four additions, without restarting the existing Codex app or making a model call. |
| Preservation during activation | The 12 original tab URL inventory entries remained present; all 1,862 pre-upgrade action receipts retained their existing column values. Only the controller was reloaded; Chrome and Codex were not restarted. |

Release evidence files:

- `evidence/capabilities-full-20261126-release.log` and `evidence/capabilities-owned-audit-20261126-release.log`.
- `evidence/capabilities-owned-20261126-194648.json` and `evidence/capabilities-enrolled-20261126-194805.json`.
- `evidence/isolated-browser-20261126-194913.json`, `evidence/mcp-owned-browser-20261126-194905.json`, and `evidence/codex-discovery-20261126-193927.json`.
- `evidence/upgrade-baseline-20261126.json` and `evidence/journal-preservation-20261126.json`; the enrolled capability report includes the original-tab inventory assertion.

The initial failed capability run remains preserved as `evidence/capabilities-owned-20261126-193339.json`; later success does not erase failure evidence. The initial 379-test pass and earlier live pass are also retained; they are superseded by the final 387-test release pass above. `evidence/guarded-input-preparation-owned-20261126.log` records the actual no-input negative test and keyboard positive control. The original source archive and the pre-upgrade SQLite backup remain preserved. Chrome and Codex were not restarted; the same existing controller task was reloaded twice, once for the capability build and once for the final correction. Normal observed Chrome Allow was approved each time under James's existing authorization.

## Behavior and adoption boundaries

Expected tab closure is a closure postcondition, not proof of a business result. A surviving destination's URL/text can be checked independently; that establishes its observed state, not that the uncertain click caused it. Unexpected closure never silently becomes success and no reconciliation replays an action. Review also found and corrected a path where ordinary live-page reconciliation could vacuously accept a closure-only expectation; adapter and core regression coverage reject that path.

Keyboard support is a bounded page-key/chord set, not Windows input, browser hotkeys, arbitrary typing or password-manager access. Drag is between exact accessible targets, not arbitrary coordinates or a blanket promise about canvas/custom widgets. Guards preserve the upstream input handlers and their dialog/access checks. No browser control can make page changes by humans or unrelated automation atomic with input.

Compact snapshot pagination is a fresh read each time. Compare stable target/document identities, `content_sha256` and offsets; do not assume a long reader remains unchanged between chunks. Snapshot-only text omits transient Chrome UIDs so they do not shift static page content between observations. Full observations, credentials and typed values are not added to the durable action journal.

Existing chats can retain a 16-tool catalog even after the controller and new adapters expose 20. Refresh the current chat's catalog if supported or use a new conversation; do not restart Chrome, Codex or the shared controller solely for catalog refresh. Check running-source identity before claiming post-test source changes are active.

Saved-password workflows remain paused. No new upload roots, credential access, security settings or external deployments are part of this update. The controller and tests make no model API calls; AI conversations using the tools still consume their normal allowance.

---

# Historical 0.1.0 adoption review — November 22, 2026

The remainder records the November 22 build and its limits at that time. November 26 keyboard, drag and closed-target additions are described above; the older 16-tool counts and unsupported-keyboard/drag statements below are historical.

Subsequent user-authorized activation: the product is now **XyFlow Browser** and the global preference is active. See `evidence/branding-and-default-activation.json` and `DEFAULT-BROWSER-NOTE.md`. The review below records the earlier audit boundary; its statement that the audit did not activate global instructions remains a historical statement, not current configuration.

Recommendation: use `xyflow-browser` first for supported ordinary web work, with a supported fallback for capabilities it does not provide. Do not make it the exclusive control path. This audit did not change global Codex instructions or existing conversations.

## Evidence and scope

| Validation | Result and meaning |
| --- | --- |
| Standard discovery | 277 passed; seven real-browser scenarios intentionally skipped in this command. Includes core simulations, actual Windows named pipes/processes, concurrency, malformed frames, durable receipts and owned process exits. |
| Explicit backend audit | 21 passed, including those seven actual isolated Chrome scenarios. The other 14 overlap standard discovery. Combined unique unittest total: 284 passed. |
| Isolated browser acceptance | 40 checks passed: stable target identity through a changed numeric tab ID, actual form submissions, explicit response-loss injection, reconciliation and coordinator reconstruction. |
| Full MCP acceptance | 29 checks passed through real stdio adapters, Windows IPC and Chrome; adapter restart and receipt ownership exercised. |
| Installed existing-profile acceptance | 22 checks passed through the registered adapter after reloading only the controller. Normal Chrome Allow was clicked through supported native UI. Existing HTTP tab URL inventory remained intact. |
| Fresh installed Codex discovery | All 16 registered tools discovered by a fresh Codex app-server; no model turn or conversation created. Existing chats automatically reloading the catalog is not established. |
| Two-client endurance | Passed 594 assertions over 24 cycles in 305.95 seconds: 48 actual submissions, 98 durable actions with one dispatch each, three actual helper exits and a real 95-second idle timeout. Owned Chrome exited cleanly. |

Files: `evidence/unit-audited-final.txt`, `evidence/backend-controls-audited-final.txt`, `evidence/isolated-browser-20261122-155501.json`, `evidence/mcp-owned-browser-20261122-155324.json`, `evidence/enrolled-browser-20261122-155638.json`, and `evidence/codex-discovery-20261122-155457.json`.

Endurance evidence: `evidence/owned-soak-20261122-155754.json`. Across 96 mutations, measured median latency was 2.594 seconds, p95 3.000 seconds and maximum 3.094 seconds. This is fixture performance on this machine, not a website-wide latency guarantee or a multi-day soak.

The real control scenarios cover text, textarea, contenteditable, select, checkbox/radio, password-value redaction, synthetic file upload, new-tab links, stale element rejection, same-origin/cross-site frames, cross-process iframe reload identity, opaque sandbox recognition and JavaScript-dialog stopping. These are controlled fixtures, not a claim that every public website or third-party transaction works.

## Defects corrected during review

- IPC client capacity could terminate a healthy broker. Excess clients now receive busy responses.
- The first operation following an idle pipe timeout failed. A stale pipe is now reconnected before request bytes are sent.
- Timeouts previously restarted across phases; one end-to-end deadline now bounds the request.
- Numeric page IDs could be reused after a transport epoch change. Targeted operations now stop, requiring fresh listing and stable-target matching.
- Ordinary stale-document and UI operation errors could cause needless reconnection/consent. They are distinguished from transport loss.
- Broad matching of the words `uid` and `policy` incorrectly classified ordinary errors. Error classification now matches the pinned backend's actual messages.
- Top-target frame trees omitted cross-process iframes. All frame sessions are now checked against complete frame coverage.
- A frame's URL-derived security origin did not reliably reveal opaque sandbox contexts. Fixed read-only execution-context metadata now supplies effective origin without page JavaScript evaluation.
- A backend negative acknowledgment could be recorded as success. It is rejected explicitly.
- Duplicate requests whose fingerprints were evicted could appear fully matched. They now return the original receipt with an explicit unverified-payload result and never redispatch.
- Status now identifies the running source revision and detects whether edited source requires a controller reload.

## Preserved failures and limits

The earlier isolated harness failed because it reused a numeric page ID across reconnect. The repaired harness actually observed a changed ID, rebound the exact fixture URL and verified the original stable target before every subsequent mutation. Its original failure report/log is retained. A separate, earlier live harness incident and restoration are documented in `evidence/live-validation-correction-20261122.json`; those records are not erased by later passing tests.

Endurance helper termination happens between completed requests. Mutations in that loop are sequential; lease contention is concurrent. Separate IPC tests use six real simultaneous adapters and eight concurrent identical synthetic requests with exactly one execution. Tests with fake backends, injected response loss and real browser actions remain labeled separately. Same-user ACLs and remote-client rejection flags were checked; this was not a real cross-user penetration test.

Chrome's existing-profile Allow can recur when the control transport is replaced. One pending request is retained rather than repeatedly prompting. Unattended consent/reconnection remains unproven. The audit clicked the normal authorized Allow button; it did not bypass authentication or assume consent.

Windows authentication, MFA, password-vault approval and protected dialogs remain outside this controller. JavaScript modal handling, verified downloads, multi-select, keyboard-only shortcuts, hover and drag are unsupported or not fully validated. Opaque sandbox frames stop page interaction. Isolated upload tests passed, but live-profile uploads remain disabled because no file roots are enrolled.

Leases coordinate this broker's clients; they cannot prevent a human or unrelated automation changing a page. The default limit is 16 simultaneous IPC connections and 4,096 historical actor identities. Retained identities and receipts must not be deleted to bypass capacity or uncertain-action reconciliation.

A client timeout bounds waiting, not the execution of input already dispatched to a page. The action can finish afterward. Preserve both the request ID and status `client_id`; a restarted random actor needs explicit old-actor recovery after the former process exits to inspect those receipts. Recovery cannot be replaced by retrying under a new identity/request ID. Independent instances must not share one fixed actor.

## Installation and adoption

`evidence/installed-audited-build.json` independently records the running broker source fingerprint matching the tested files, connected Chrome state, zero unresolved actions and zero active leases. The current-user scheduled task is `XyFlow Browser Controller`. Windows, Codex and the user's Chrome were not restarted. No new credential storage, security settings or global instructions were changed during this audit.

`DEFAULT-BROWSER-NOTE.draft.md` is the proposed usage preference. Applying it is separate from proving the controller works. A note also cannot add tools to an already-running conversation whose tool catalog has not refreshed.

The controller and test programs make zero model API calls. Normal AI conversations using its tools still consume their usual model allowance.
