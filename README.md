# XyFlow Browser

A local browser-control system for James's AI workflows. One shared coordinator owns the connection; each AI client has a separate identity and takes a short exclusive lease on the tab it changes. The system stores action receipts before sending input and checks the resulting page. A timeout is an uncertain outcome, never permission to blindly repeat a click.

**Start here: [notes, updates and capabilities](UPDATES.md).** XyFlow 0.4.0 is installed, connected and verified. [CURRENT-RELEASE.json](CURRENT-RELEASE.json) identifies the accepted source. The 25-tool release adds bounded recovery, transport preservation, stalled-read handling, partial-frame diagnostics, a supported native recovery helper and a shared failure/idea log. See [IMPROVEMENTS.md](IMPROVEMENTS.md), [RECOVERY-DESIGN.md](RECOVERY-DESIGN.md), the [recovery skill](skills/xyflow-recovery/SKILL.md) and [VALIDATION.md](VALIDATION.md).

Validation: **615 Python tests and 43 native fixture tests passed**, plus 603 endurance checks with three actual owned-helper crashes and 48 submissions exactly once. Actual native validation includes owned-window controls and the final installed module completing Chrome's observed normal Allow. The user's Chrome and Codex processes remained running. The helper still cannot prove native input settlement after issuer loss or power a PC back on. See the evidence and specific limits in [VALIDATION.md](VALIDATION.md).

**Previously verified installed release — 0.3.1:** running version, capabilities, guide paths and release verification are exposed through existing `browser_status` calls, including older adapters. Global Codex instructions require new/resumed tasks to consult the guide and verify the current version. Existing chat schemas may need a supported refresh or fresh conversation; the shared engine does not require a separate installation per chat. [Adoption evidence](evidence/RELEASE-0.3.1-20261127.json). The earlier functional validation below remains preserved as history.

**November 27 follow-up (0.3.0): installed, connected and verified.** This update adds exact observed-UID targeting for duplicate labels, visible control-state annotations, and explicit failed-read provenance. It corrects an editor-frame identity failure reproduced with `document.write`. **447 tests passed, plus 67 isolated-Chrome and 67 installed-connection follow-up checks.** All 17 existing tabs and 2,054 prior action receipts were preserved. Chrome and Codex were not restarted. See `VALIDATION.md` and `evidence/RELEASE-0.3.0-20261127.json`. The exact live Canvas editor was not retested; all functional acceptance used controlled local pages. No coursework was navigated, submitted or changed.

**Historical November 26 capability update (0.2.0):** the expanded 20-tool controller was activated and exercised on controlled pages in isolated Chrome and the enrolled connection. The four added tools are `browser_press_key`, `browser_drag`, `browser_renew`, and `browser_reconcile_closed`. The update also added compact reading, published argument constraints, and clearer navigation/closure outcomes. **That release passed 387 unique tests, 54 isolated-Chrome capability checks and 50 enrolled-Chrome capability checks, with a matching installed fingerprint at verification. See `VALIDATION.md` and `evidence/RELEASE-0.2.0-20261126.json`.** These historical results do not establish that the November 27 source changes are active.

The November 26 activation reloaded only the controller. Chrome and Codex were not restarted. The 12 original tab URL entries and all 1,862 pre-upgrade receipts were verified preserved. Fresh Codex discovery found all 20 tools. An existing conversation can retain its earlier 16-tool catalog: refresh that catalog if supported, or use a new conversation. Do not restart Chrome or the shared controller merely to refresh a chat's tools. Check `browser_status` source identity and the finalized release evidence before treating later source edits as active.

**Historical 0.1.0 validation — November 22:** the earlier review passed 284 unique tests (277 standard plus seven opt-in real Chrome scenarios), 40 isolated-browser checks, 29 full MCP checks and 22 installed-profile checks. A fresh Codex app-server discovered that version's 16 tools. Its source fingerprint and endurance results remain in `VALIDATION.md` and `evidence/RELEASE.json`; they are not the November 26 release receipt.

**Historical naming/default activation — November 22:** James named the product **XyFlow Browser** and authorized its global first-choice preference in `C:\Users\example-user\.codex\AGENTS.md`. Those instructions pause saved-password autofill, password-vault operations and attempts to trigger Windows authentication. The naming-only update changed adapter instructions and dashboard labels while preserving the then-current connection. See `DEFAULT-BROWSER-NOTE.md`, `TOOL-CATALOG.md` and `evidence/branding-and-default-activation.json`. The November 26 capability update does not change that password-workflow restriction.

**Existing-profile limitation:** Chrome asks for a new **Allow** after its control connection is replaced. The controller now preserves one pending connection request, returns a clear pending-approval state, and resumes that same connection after approval. Status polling never starts a connection or repeats the prompt. This prevents a prompt loop; it does not make Chrome's existing-profile reconnection unattended. A separate persistent AI profile is a possible supported alternative, pending James's choice; it has not been activated.

**Live-test correction:** An earlier acceptance harness reused a numeric page ID after reconnect and temporarily navigated an existing Outlook tab to a local test page. The preservation assertion caught the mismatch. Native Back restored Outlook, independently confirmed in a subsequent native observation and broker page listing. The corrected harness binds the returned new page and checks its stable target before input. The original failed report is retained; `evidence/live-validation-correction-20261122.json` corrects its premature tab-preservation claim.

## What runs locally

`Codex MCP adapter → current-user Windows named pipe → shared Python/SQLite coordinator → pinned Google Chrome DevTools MCP → Chrome`

- Python 3.12+, `mcp==1.28.1`, Windows `pywin32==312`.
- Node.js and pinned `chrome-devtools-mcp==1.13.0`.
- No cloud server, model API call, subscription or periodic AI ping is used by the controller, dashboard, or recovery checks. An AI using the tools still consumes its normal model usage.
- The main control transport is a named pipe with an explicit current-user-only Windows ACL and remote-client rejection. Test Chrome uses an ephemeral loopback debugging port inside an isolated profile.
- Ordinary input uses Google's existing handlers. A fixed read-only CDP helper binds tab target, frame, loader and origin identities. No generic JavaScript, shell, cookie export, or Windows security-dialog tool is exposed.

## Reliability behavior

- Fresh observations and tab leases prevent competing agents and stale handles from acting blindly. A same-URL reload is a different document.
- Read failures have bounded recovery. Mutations are sent at most once per request ID. Unknown outcomes also block new request IDs on the affected tab until reconciled.
- Numeric page IDs are session-local. Targeted reads stop after a transport epoch change; relist and match the stable target before continuing. Same-connection document races can retry once without replacing the Chrome connection.
- Idle IPC connections reconnect before sending a request. An ambiguous request already sent is never automatically replayed. Client capacity exhaustion returns a bounded busy response rather than killing the coordinator. One deadline covers queueing, connection, handshake and response.
- That deadline bounds the client's wait; it does not cancel a browser action already dispatched. Keep both actor and request IDs for receipt lookup and explicit actor recovery after adapter exit.
- A durable SQLite WAL/FULL journal survives coordinator restarts. It records operation/identity/outcome metadata, not typed values, raw page content, cookies, full URLs or passwords. Screenshots are separate, explicit artifacts and can contain visible page information.
- `tool_returned_only` means the browser accepted input; it is not a claim that a business operation succeeded. Use a meaningful `expect` URL/text and inspect the receipt. Unknown outcomes can be reconciled against fresh evidence. Client-reported conclusions remain labeled as such.
- A restarted adapter can explicitly recover its old nonsecret actor identity only after the broker proves the old Windows process has exited. Existing receipts remain unchanged and old leases are fenced. A live process cannot be displaced. Default random actors allow simultaneous Codex clients; a fixed `--client-id` is for a named single-instance adapter only.
- Pause blocks future mutations while reads remain available. It does not cancel input already sent to a site. Reconnect replaces the controller's transport and invalidates its handles; it does not close or restart user Chrome.
- A failed journal disables writes. A failed IPC listener causes the broker to exit and release its state lock. Windows startup uses bounded failure restarts; installation required explicit approval.
- Large observations are bounded and can be narrowed by role/name search. Truncation is reported; it is not presented as a full page.
- Status reports the running source fingerprint and whether source changes require a controller reload. Editing files does not silently update the running broker.

## Live enrollment and installation

The live installation is enabled for ordinary HTTP(S) browsing in the existing Chrome profile. No upload directories are authorized. The following describes the reproducible installation process; do not rerun enrollment over an existing receipt.

There are three distinct actions:

1. Review the browser scope and optional upload directories; create an enabled local receipt. `python -m browser_workstation.enrollment --all-web` only displays a plan. `--approve-displayed-scope` writes the reviewed configuration. Exact `--origin https://example.com` scopes are also supported. `--file-root` adds an existing absolute directory for explicitly requested uploads. An empty file-root list permits no uploads.
2. Chrome's supported existing-profile attachment requires enabling its developer remote-debugging connection at `chrome://inspect/#remote-debugging`, then approving Chrome's own connection prompt. The agent must not forge that permission. Chrome's page reported a loopback listener at `127.0.0.1:9222`; the coordinator itself uses a current-user named pipe. Actual live testing found that consent must be renewed after reconnect. The backend exposes `connection_gate.state`, `attempt_count` and `fresh` through status without initiating a new connection.
3. `Register-Codex.ps1 -ApproveRegistration` adds only the `xyflow-browser` MCP entry for future Codex sessions. `Start-Controller.ps1` starts the local broker and status panel. A fresh Codex session must discover and exercise the tools before reporting live installation complete. `Install-Startup.ps1 -ApproveStartup` optionally adds one current-user logon task, with up to three one-minute failure restarts.

Run each script without its approval switch to display its exact effect. Registration and startup were explicitly approved and installed in this build. No administrator elevation or UAC retry is built into them. No existing application is force-closed.

To revoke browser access, set `enabled` to `false` in the enrolled receipt; the backend checks it before subsequent browser calls. Pause the controller first for orderly stopping. Removing the `xyflow-browser` MCP registration and the exact `XyFlow Browser Controller` task reverses optional registration/startup. Preserve the action journal for diagnosis; never erase it to make an uncertain action retryable.

## Tools and recovery

Start with `browser_status`, `browser_list_pages`, then `browser_observe`. `browser_acquire` grants a lease. Each mutation needs `expected_epoch`, `observation_token`, `lease_token` and a unique `request_id`; preserve that ID if the result is lost. Use exact role/name targets from the observation. Version 0.3.0 additionally permits an observed `uid` to distinguish duplicate labels; confirm the running controller and discovered schema support that version before using it.

Operations cover opening/navigating tabs, clicking, filling, uploading approved local files, taking screenshots, receipt lookup, reconciliation, Pause/Resume and transport reconnect. `browser_receipt` never repeats the request. An uncertain receipt is a reason to inspect the destination, not submit again. The dashboard has the same local Pause/Resume controls and reports broker reachability separately from backend transport state. A live transport alone is not proof of Chrome consent or a successful page action. Its five-second status refresh is ordinary local code and uses no model.

For an adapter that exited, launch the MCP entry with the prior `--client-id NAME --recover-client`; status exposes that nonsecret name. Recovery does not give a new retry allowance. If the original browser target no longer exists, successful receipt verification cannot be inferred from a recycled tab number.

## Validation

From this project directory:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe tests\integration_owned_browser.py
.\.venv\Scripts\python.exe tests\integration_mcp_owned.py
.\.venv\Scripts\python.exe tests\integration_soak_owned.py
.\.venv\Scripts\python.exe tests\integration_codex_discovery.py
.\.venv\Scripts\python.exe -m compileall -q browser_workstation tests run_mcp.py run_broker.py
```

The first command includes fake-backend tests and real Windows pipe/process tests. The owned-browser and MCP acceptance scripts launch only their own isolated headless Chrome profiles and loopback fixture websites. They distinguish actual browser actions from deliberately injected response loss. The full MCP acceptance uses real child-process AI adapters and Google backend, and in-process coordinator components. No live signed-in account or external transaction is involved in those owned-browser tests.

The endurance script uses two real MCP adapters, 24 cycles, 48 counted form submissions, duplicate-request receipt checks, a real 95-second idle period and three actual owned-helper process exits. Helper exits occur between completed actions; in-flight ambiguous outcomes are covered separately. The Codex discovery script starts a fresh installed app-server and checks its MCP catalog without a model turn or new conversation; it does not prove existing chats reload their tools.

Real form/iframe controls are explicitly enabled with `$env:WORKSTATION_OWNED_AUDIT='1'` and `python -m unittest discover -s tests -p test_backend_audit.py -v`. Ordinary discovery deliberately skips those seven browser scenarios. The release report separates these counts to avoid double-counting the audit's other tests.

November 27 focused checks, from this project directory:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_core_observed_targets.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_error_provenance.py -v
node tests\test_document_identity_helper.mjs
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_backend_editors.py -v
$env:WORKSTATION_OWNED_EDITOR = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_backend_editors.py -v
Remove-Item Env:\WORKSTATION_OWNED_EDITOR
.\.venv\Scripts\python.exe tests\integration_editor_followup.py
```

The core and provenance tests use deterministic fake backends; the Node helper tests execute the actual identity helper with simulated CDP events. The explicitly enabled editor tests and default follow-up integration use owned isolated Chrome and local fixtures. The integration runs through real MCP adapters and named pipes, checking duplicate targets, replacement-node refusal, state rendering, editor observations and input. `--enrolled` is a separate acceptance mode for newly created loopback fixture tabs in the already-authorized shared connection, after activation; it is not part of the isolated command above and does not prove the reported course page works. Release totals must count overlapping test runs only once.

## Practical boundaries

This is not a replacement for Windows logon, UAC, protected password verification, MFA, CAPTCHA or a site's access restrictions. It does not repair the earlier native-tool URL-verification failure, disable Chrome's password verification, or promise uninterrupted access during power/internet failures. It gives AI clients a separately implemented, testable browser route for authorized ordinary web work. Native/canvas-only applications and protected dialogs need an appropriate supported tool or human interaction.

Google's backend is pinned because the read-only identity adapter depends on that exact version. Upgrade only with the full tests. Page changes, browser updates and permission changes can still require intervention; no controller can honestly be called literally failure-proof.

Version 0.2.0 adds ordinary page navigation/edit keys and chords, and drag between two uniquely observed accessible elements. This does not add arbitrary screen coordinates, native dialogs or browser/OS shortcuts. JavaScript modal handling, verified downloads, multi-select, and hover remain outside this update. Pages containing opaque sandbox frames stop interaction because their effective origin cannot be granted ordinary web scope. Prefer a suitable supported fallback for these workflows. File uploads passed earlier isolated tests, but the enrolled profile currently has no approved upload roots.

## November 27 follow-up contracts (0.3.0, retained in 0.3.1)

- **Duplicate labels:** mutation `target` objects, and drag `source`, retain required exact `role` and `name` and may add `uid`. Obtain that UID from an `elements` or `both` observation and use its exact observation token. The UID must have been returned to the same actor in that observation; filtered-out or paginated-away elements are not authorized by that token. A fresh full snapshot must still contain the same UID and exact role/name in the same document, stable tab target and transport epoch. A replaced node is refused even if its label and position match. There is no ordinal/suffix matching or fallback to the other same-named node. Without a UID, labels must still resolve uniquely. Snapshot-only output supplies no UID binding, and observation `subtree` remains a semantic role/name selector without UID support.
- **Control state:** full, filtered and compact snapshots show known `[selected]`, `[checked]`, `[expanded]`, `[disabled]` and `[required]` states; known false states use `[state=false]` and mixed checkboxes use `[checked=mixed]`. A combobox/listbox's displayed value can be derived from its observed selected-option labels, with structured `value_source="selected_option_labels"`. This is selection evidence, not a claim about an editable field's typed contents. Password and arbitrary text-input values remain omitted. Snapshot-only schema is `role_name_state_no_transient_uid_v2`; state changes affect `content_sha256`, so recheck it during pagination.
- **Editor documents:** `document.open/write` can leave Puppeteer's cached iframe URL at `about:blank` after CDP reports the inherited document URL. The old cache-equality check then refused every observation even though the document was stable. The replacement checks two complete authoritative CDP proofs of frame, loader, parent, default execution context and effective origin, while retaining exact frame/client coverage. Actual document or context changes still invalidate observations, and opaque or out-of-scope origins still stop enrolled interaction. No partial-page bypass or arbitrary script execution was added.
- **Failure provenance:** a failed `observe` now identifies `operation="observe"`, `failure_stage="observation"` and `prior_action_outcome="not_evaluated"`, with bounded redacted diagnostic counts/reason codes when available. Its `dispatched=false` describes that read only; it says nothing about an earlier click. Inspect the earlier request's receipt and current destination. Mutation preflight failures, input acknowledgement, and post-action observation failures remain separate. No error automatically permits replay.

The editor fix passed controlled reproduction checks; the exact live Canvas discussion interface was not retested. An iframe can still be unavailable or change while being observed. Use the returned evidence and a supported fallback when needed, without relabeling a failed read as a failed submission. No new authentication access, saved-password workflow, upload root, persistent connection, or live account transaction is introduced by these source changes.

## November 26 interaction contracts

- **Keyboard/reorder:** click the freshly observed choice to focus it, then issue `browser_press_key` with `Space`, `ArrowDown`/`ArrowUp`, or another key from the published enum. Each key is a separate leased, fenced and receipted action. Reobserve after every step; applications may start a destination cursor at zone 1. Confirm the resulting order or match before submitting anything.
- **Drag:** `browser_drag` accepts exact `source` and `target` role/name objects. Both must resolve uniquely in the same fresh page. It uses the pinned backend's element drag handling and requires an observed postcondition to establish the application's result.
- **Tab closure:** declare `expect: {"tab_closed": true}` before an action intended to close its own tab. The controller verifies disappearance of the original stable browser target using a complete target inventory; absence of a numeric page ID is insufficient. This verifies closure only, never a submission, grade, payment or other business result. Unexpected closure remains unknown. `browser_reconcile_closed` can record authoritative closure evidence without a live source tab, with optional independently observed destination evidence. It never replays the action.
- **Navigation races:** input acknowledgement is reported separately from destination observation. The coordinator retries only bounded same-transport observations. It returns destination state when available and does not reconnect or repeat a click merely because navigation made a snapshot stale. Keep the original request ID if the outcome remains unknown.
- **Lease renewal:** durations are 1–120 integer seconds. `browser_renew` extends only the caller's matching live lease and epoch; expired leases cannot be revived. Renewal does not refresh observations.
- **Request IDs:** new actions use 1–128 ASCII letters/digits and `_ . : -`, declared in JSON schema. Old receipt identifiers remain readable. Never put an unsanitized button label into an ID.
- **Compact reading:** `browser_observe(output="snapshot")` omits the duplicate element array. `max_chars`, `offset`, `limit`, exact `subtree`, `text_contains` and `context_chars` support bounded reading. Snapshot offsets count characters; other modes paginate elements. Compare `content_sha256` and document/target identity across pages because each observation is fresh. Snapshot-only text omits transient Chrome UIDs so a static page does not shift when those IDs change. Mutation targets are still resolved against the full fresh page, not merely the filtered excerpt.

Run `python tests/integration_capabilities.py` for isolated real Chrome acceptance, including synthetic ordering/matching, native element drag, fast navigation, expected/unknown closure and reader pagination. `--enrolled` is a separate live-connection acceptance limited to newly created loopback fixture tabs; it does not access the reported coursework. Reports explicitly identify any injected response loss.

The default broker admits 16 simultaneous IPC connections. Its historical actor registry is capped at 4,096 identities and deliberately retains them for receipt ownership/recovery; this is a finite maintenance limit, not an unlimited-duration guarantee. Do not erase actor records or the journal to work around a limit or uncertain receipt. The active global-instruction copy is `DEFAULT-BROWSER-NOTE.md`; `DEFAULT-BROWSER-NOTE.draft.md` preserves the earlier draft.

References: [Chrome DevTools for agents](https://developer.chrome.com/docs/devtools/agents/get-started), [Google backend source and connection documentation](https://github.com/ChromeDevTools/chrome-devtools-mcp).
