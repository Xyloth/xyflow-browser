# Supported desktop recovery

`recovery.mjs` wraps the existing supported `@oai/sky` API supplied by its host. This runtime is optional, host-dependent, and not bundled or installed by XyFlow. The browser core works without it. The wrapper does not implement a second mouse/keyboard driver, operate a helper protocol, grant permissions, restart applications, or replace the runtime's checks. This component is for recovering ordinary desktop interactions after an observed failure.

## Entry points

`createDesktopRecovery({ sky, stateDir, actor?, observationTtlMs?, actionTimeoutMs?, incidentSink? })`

Use one shared `state/desktop-recovery` directory under the intended installation for all cooperating wrapper clients. An installed module and working-copy tests must never share state. The module requires an explicitly supplied initialized `sky`; it does not discover other control mechanisms.

| Method | Contract |
|---|---|
| `inventory()` | Lists returned native windows; invalidates older observations. A lightweight timeout gets one delayed retry. |
| `selectWindow({id?, app?})` | Selects exactly one window from the latest inventory. It never fabricates a handle. |
| `acquire({ttl_ms?})` | Cooperative desktop lease, 1–120 seconds. Refuses another live lease or unresolved input. |
| `renew(lease, {ttl_ms?})` | Extends an unexpired owned lease; does not change its fencing token. |
| `recoverLease(lease, {ttl_ms?})` | Extends the same owned lease after expiry only to observe/reconcile its pending action. Does not clear a pending call. |
| `observe({window, lease, activate?})` | Rebinds the exact returned window, optionally activates it, and captures fresh native state. Defaults to no separate activation. |
| `act({request_id, observation_token, lease, action})` | Persists a receipt before one input. Never repeats it. Captures after the input settles unless the runtime stopped. |
| `receipt(request_id)` | Reads a nonsecret receipt. Duplicate IDs return the receipt; changed intent conflicts. |
| `reconcile({request_id, observation_token, lease, outcome, evidence_code})` | Records the model's assessment of fresh post-settlement evidence, without sending input. |
| `release(lease)` | Releases a settled, reconciled lease; cannot discard unknown work. |
| `status()` / `listIncidents()` | Local module/fence/log status and the most recent sanitized incidents. |

Actions are `click`, `press_key`, `scroll`, and `drag`. `action.purpose` must be `ordinary`, `authorized_cancel`, or `authorized_browser_allow`. This is descriptive task scope, **not** a grant of authority or a check that a permission is reachable. A purpose value cannot override a runtime stop. Text/password entry, launches, process termination, settings changes, and credential operations are deliberately not methods of this recovery component.

`request_id` and actor IDs match `[A-Za-z0-9][A-Za-z0-9._:-]{0,95}` and must be opaque, nonsecret identifiers. Do not generate request IDs from page labels, names, URLs, or form values.

## Native node_repl use: separate observe, act, and verify

These examples apply only inside a host that exposes the supported runtime. Read that host's current Computer Use instructions and API/confirmation requirements first. Initialize its package in one call:

```js
if (!globalThis.sky) {
  const { sky } = await import('@oai/sky');
  globalThis.sky = sky;
}
```

After verifying the intended source and host runtime, initialize the wrapper. Replace the example directory below with the actual installation. A source-release pointer does not prove native-runtime access or an active browser connection.

```js
globalThis.xyflowInstallRoot = 'C:/Tools/xyflow-browser';
globalThis.xyflowUrl = await import('node:url');
globalThis.desktopRecoveryModule = await import(xyflowUrl.pathToFileURL(xyflowInstallRoot + '/desktop/recovery.mjs').href);
globalThis.desktopRecovery = desktopRecoveryModule.createDesktopRecovery({
  sky,
  stateDir: xyflowInstallRoot + '/state/desktop-recovery'
});
globalThis.desktopWindows = await desktopRecovery.inventory();
nodeRepl.write(JSON.stringify(desktopWindows));
```

Select the actual observed app/window, acquire the lease, then capture. The example ID must be replaced with a uniquely identified returned ID.

```js
globalThis.desktopLease = desktopRecovery.acquire({ ttl_ms: 120000 });
globalThis.desktopWindow = desktopRecovery.selectWindow({ id: /* returned ID */ 123 });
globalThis.desktopObservation = await desktopRecovery.observe({ window: desktopWindow, lease: desktopLease });
nodeRepl.write(JSON.stringify(desktopObservation));
```

Stop the tool call. Inspect the automatically displayed native screenshot and returned accessibility state. Choose one control based on that observation. The wrapper excludes image data from returned metadata; do not emit or decode screenshots again solely for inspection.

```js
globalThis.desktopAction = { kind: 'click', purpose: 'ordinary', element_index: /* observed index */ 12,
  element_evidence: /* exact observed tree line */ '12 button Continue' };
globalThis.desktopResult = await desktopRecovery.act({
  request_id: 'desktop-opaque-request-001', observation_token: desktopObservation.token,
  lease: desktopLease, action: desktopAction
});
nodeRepl.write(JSON.stringify(desktopResult));
```

Stop again. Inspect fresh state and verify the task outcome. An input acknowledgement is not semantic success.

Indexed clicks require an exact current accessibility-tree line whose labelled index matches. Unsupported tree formats require a fresh screenshot selector rather than guessing a parser or index. Keyboard input is limited to bounded named keys/chords; the component does not accept arbitrary text as a key. Extra action fields and mixed screenshot/index selectors are rejected.

```js
globalThis.desktopReceipt = desktopRecovery.reconcile({
  request_id: 'desktop-opaque-request-001', observation_token: desktopResult.observation.token,
  lease: desktopLease, outcome: 'observed_applied', evidence_code: 'EXPECTED_STATE_PRESENT'
});
nodeRepl.write(JSON.stringify(desktopReceipt));
desktopRecovery.release(desktopLease);
```

Only report `observed_applied` after the expected state is visible. A missing button or field is not proof that a send, purchase, submission, or deletion failed. Use `unresolved` / `INCONCLUSIVE` when evidence cannot establish the result. `observed_not_applied` requires affirmative evidence sufficient for the specific action; it enables a separately reasoned next action, not an automatic replay.

## Screenshots, crops, and more than one monitor

The documented sky coordinates are window-relative. Screen origins may be negative. Never add the monitor origin directly to a click, and never guess which screenshot is the full target window from size or z-order.

If visually identifying a point in a crop, first identify the full-window screenshot in the **same observation**:

```js
globalThis.desktopPoint = desktopRecoveryModule.pointFromScreenshot(desktopObservation, {
  screenshotId: /* observed crop */ 'crop-id',
  windowScreenshotId: /* visually confirmed full-window screenshot */ 'full-id',
  x: 50, y: 35
});
// In a later input call, action: {kind:'click', purpose:'ordinary', ...desktopPoint}
```

The helper computes crop origin + crop point − window origin, binds the full screenshot ID, and rejects missing geometry or points outside the target. When the modal is a separate native window or the full-window coordinate frame cannot be established, relist windows and bind that returned modal directly. Do not infer a website's origin from a window title or native owner.

## Failure and concurrency behavior

- Observation tokens expire after 15 seconds by default (configurable 1–60 seconds), and are consumed before input. Every inventory refresh or capture invalidates prior tokens.
- A cache/index error gets fresh capture, never another click. The next model decision can choose a screenshot selector, but only after reconciling whether the first input occurred.
- A native-call deadline ends waiting; it does not cancel the underlying input. The receipt remains `unknown` until that call settles. No parallel input is allowed. Late acknowledgements are recorded without another input.
- A capture timeout/failure cannot turn an acknowledged input into a failed input; its receipt retains the real dispatch state.
- `act()` returns ephemeral `diagnostics` for input and verification-capture exceptions, preserving the runtime error name/code/message separately from normalized classification. Messages are capped at 2,048 characters; no stack/cause dump is included. Inspect this detail before deciding what an `UNKNOWN_FAILURE` means. Raw details are never persisted to receipts/incidents/feedback. Up to 64 requests are retained in module memory; duplicate-ID responses can expose a late failure without replay. A new module cannot recover details already discarded by an earlier runtime. Terminal stops remain terminal.
- Runtime policy/access stops, locked-desktop reports, and user stops latch the operation terminal. The wrapper sends no later native calls, including fresh screenshots. Do not create another wrapper/session or choose another tool to continue that denied operation.
- Independent cooperating clients share one durable lease and unresolved-input fence. Other software, humans, or agents calling raw sky directly are not controlled by this file lease. Native runtime validation remains necessary.
- **Remaining operator-recovery gap:** if the issuing node_repl/runtime disappears with `call_settled:false`, the supported sky API provides no command-status/adoption/verified-settlement endpoint. `status().recovery_limit` reports `UNPROVEN_NATIVE_SETTLEMENT`. An actor can recover its lease for observation, but cannot reconcile that still-pending call; a new actor cannot take it over. A dead issuer, elapsed deadline, or apparently unchanged UI does not prove a detached native handler stopped. Preserve the unknown receipt and fence. There is no supported automated resolution in this module; independent confirmation of native runtime quiescence and deliberate operator recovery would be required. Never delete the unknown receipt or pretend it was not executed.
- If an owned lease expires while input is unresolved, `recoverLease` preserves its token/identity and permits new observation/reconciliation. An actor without the original lease cannot take it over.
- The metadata lock is held only during short disk transactions. Its owner record contains a random module-instance UUID and creation time, not a PID. A stranded `coordination.lock` requires independent inspection establishing that the owning runtime can no longer be using it, followed by deliberate repair; do not delete it automatically or infer process death from elapsed time. Receipt persistence failure blocks input. Diagnostics failure only records a once-only warning in `status()`.

## Hiccup ledger

`incidents.jsonl` records normalized observed failures/recoveries with version, stage, timestamp, UUID event ID, action/request ID where available, and optional enumerated suggestion code. It excludes raw error messages, window titles, page content, screenshots, typed data, URLs, and credentials. Suggestions are hypotheses for improvement, not measured failure causes. An optional `incidentSink(entry)` receives the same sanitized object; sink failure never dispatches or repeats input.

The shared XyFlow feedback tools can aggregate this canonical JSONL. Record limitations that cannot be inferred by the wrapper (for example, Canvas content not exposed) through `browser_report_feedback`, distinguishing observed facts from proposed improvements. Logging should not become a new user checkpoint.

After setup, a conversation whose catalog lacks those tools can use `.venv\Scripts\python.exe -m browser_workstation.feedback report|list|update --actor <opaque-id>` from the intended installation directory, with sanitized JSON stdin (16 KiB maximum). It resolves configured state automatically and provides no browser control, model calls, or settings changes. Use the same opaque IDs on retries; consult `IMPROVEMENTS.md`. Do not use a working-copy module against live state.

## Validation scope

`node --test tests/test_desktop_recovery.mjs` uses deterministic fake sky responses and temporary filesystem coordination. It proves protocol/fencing/classification behavior, not live native reachability or Chrome permission behavior. Real native validation must be reported separately and must preserve active user work. No permanent-consent or uninterrupted-desktop guarantee is claimed.
