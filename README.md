# XyFlow Browser

A local browser-control system for James's AI workflows. One shared coordinator owns the connection; each AI client has a separate identity and takes a short exclusive lease on the tab it changes. The system stores action receipts before sending input and checks the resulting page. A timeout is an uncertain outcome, never permission to blindly repeat a click.

**Build state:** Installed, registered in Codex, and connected to James's existing Chrome profile. The November 22 adversarial review passed 284 unique tests (277 standard plus seven opt-in real Chrome scenarios), 40 isolated-browser checks, 29 full MCP checks and 22 installed-profile checks. A fresh installed Codex app-server discovered all 16 tools. The running broker was reloaded and its source fingerprint verified at that audit. See `VALIDATION.md` and `evidence/RELEASE.json` for endurance results, exact evidence and practical limits. Windows sign-in, existing watchdogs and credential storage were not changed.

**Subsequent naming/default activation:** James named the product **XyFlow Browser** and authorized its global first-choice preference in `C:\Users\example-user\.codex\AGENTS.md`. Those instructions have loaded into this conversation. They explicitly pause saved-password autofill, password-vault operations and attempts to trigger Windows authentication. Fresh Codex discovery verified the new name and all 16 tools; 14 targeted MCP tests passed. The current conversation also used the plugin to open and observe an ordinary public page. See `DEFAULT-BROWSER-NOTE.md`, `TOOL-CATALOG.md` and `evidence/branding-and-default-activation.json`.

The naming-only edits changed adapter instructions and dashboard labels, not broker/core/backend/IPC behavior. The existing approved Chrome connection was kept alive rather than restarted for a label change. The broad source fingerprint can therefore report source drift after these edits; the activation receipt identifies exactly those differences. Existing processes may retain their earlier display label until their normal restart.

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

Start with `browser_status`, `browser_list_pages`, then `browser_observe`. `browser_acquire` grants a lease. Each mutation needs `expected_epoch`, `observation_token`, `lease_token` and a unique `request_id`; preserve that ID if the result is lost. Use exact role/name targets from the observation.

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

## Practical boundaries

This is not a replacement for Windows logon, UAC, protected password verification, MFA, CAPTCHA or a site's access restrictions. It does not repair the earlier native-tool URL-verification failure, disable Chrome's password verification, or promise uninterrupted access during power/internet failures. It gives AI clients a separately implemented, testable browser route for authorized ordinary web work. Native/canvas-only applications and protected dialogs need an appropriate supported tool or human interaction.

Google's backend is pinned because the read-only identity adapter depends on that exact version. Upgrade only with the full tests. Page changes, browser updates and permission changes can still require intervention; no controller can honestly be called literally failure-proof.

JavaScript modal handling, verified downloads, multi-select, keyboard-only shortcuts, hover and drag are not supported or fully validated by this API. Pages containing opaque sandbox frames stop interaction because their effective origin cannot be granted ordinary web scope. Prefer a suitable supported fallback for these workflows. File uploads passed isolated tests, but the enrolled profile currently has no approved upload roots.

The default broker admits 16 simultaneous IPC connections. Its historical actor registry is capped at 4,096 identities and deliberately retains them for receipt ownership/recovery; this is a finite maintenance limit, not an unlimited-duration guarantee. Do not erase actor records or the journal to work around a limit or uncertain receipt. The active global-instruction copy is `DEFAULT-BROWSER-NOTE.md`; `DEFAULT-BROWSER-NOTE.draft.md` preserves the earlier draft.

References: [Chrome DevTools for agents](https://developer.chrome.com/docs/devtools/agents/get-started), [Google backend source and connection documentation](https://github.com/ChromeDevTools/chrome-devtools-mcp).
