# Browser controller adoption review — November 22, 2026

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
