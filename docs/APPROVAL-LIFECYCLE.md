# Recovery of an ended approval attempt

The behavior below records the 0.5.1 repair. From 0.5.3 onward, cached operation failures and consent attempts from an earlier broker generation are recorded as history. The approval flag reflects actual connection work. Chrome decides consent for each new attempt.

## What live testing exposed

During December 2 live acceptance testing, a user-authorized Chrome restart completed successfully but XyFlow still rejected page inventory with `POOL_APPROVAL_PENDING`. A fresh, non-starting check of the original connection worker showed a different state: its connection attempt had failed during the browser shutdown, all pending work had settled, and no approval attempt remained active. The shared coordinator still retained the earlier pending marker.

Two defects combined. The marker cleared only after successful connection, leaving no transition for a completed transport failure. Other sessions also saw cached worker status without a bounded way to refresh the worker that owned the marker. Therefore a successful browser restart did not restore access.

The earlier controlled suite covered preserving an active prompt but missed this exact prompt-to-failure lifecycle across sessions. That is why source validation and successful browser relaunch did not establish live recovery. This case is now part of regression coverage.

This diagnosis concerns XyFlow's record of a connection attempt. It does not establish why the original browser connection failed, whether the next Chrome permission request will appear, or why a host desktop runtime rejected an observation. Those are separate facts with separate evidence.

## Corrected behavior

- Refresh blocked worker diagnostics without starting a connection or holding the coordinator's shared lock across a backend operation.
- Bind connection-attempt evidence to its helper and attempt identity; preserve whether it is pending, connected, transport-failed, denied, authentication-blocked, or unknown.
- Retire an obsolete pending marker only after fresh, matching evidence establishes that the attempt ended in an ordinary transport failure and all work settled. Unknown errors and stale/missing observations do not prove that condition.
- Keep explicit denial, authentication and other protected stops authoritative even if another error also reports a broken socket.
- Keep original action receipts and ownership unchanged. Removing an obsolete pending marker never declares a website action successful or repeats an action.
- Report which worker blocks recovery and whether its diagnostic evidence is fresh, cached, busy or unavailable.

For the older code-only marker already stored by 0.5.0, a separate offline upgrade path requires fresh legacy failure evidence, verified retirement of the exact owned helper, and evidence of the explicitly authorized browser shutdown. A short-lived migration receipt binds the worker, gate and unchanged action journal. It corrects only that legacy marker and records the result; it grants no Chrome permission and changes no original action outcome.

## Acceptance boundary

An ended approval request and a newly required approval are different conditions. A normal fresh Chrome connection may still require Chrome's Allow action. XyFlow does not assume that action happened or suppress Chrome's controls. A host desktop-runtime failure remains a separate limitation.

The optional desktop wrapper classifies an upstream runtime policy error and preserves the resulting stop. That classification does not mean that XyFlow originated the runtime's URL-verification failure, nor does it show that every browser Allow button is prohibited. User authorization, browser consent, runtime reachability and connection health must each be reported accurately.

Completion requires the installed controller to list live pages and obtain a fresh observation. Passing deterministic tests, isolated Chrome tests, or the upgrade itself is recorded separately and is never substituted for that live check. See [VALIDATION.md](../VALIDATION.md) for executed results and scope.

A connected status on one worker proves neither access from every client nor successful page input. Multi-client acceptance must use distinct actors, identify their worker routing, and verify fresh page evidence and an ordinary controlled interaction without disturbing existing work. It must not infer universal restoration from removal of the shared pending flag.
