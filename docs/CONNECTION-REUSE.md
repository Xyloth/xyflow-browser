# Prefer an approved connection

## Trigger and correction

In multi-client use, a fresh client's status check could allocate an idle worker before its first page read. The first read could therefore start another Chrome connection even while an approved connection already worked. Consent was not permanent or transferable merely because another client had approved a different attempt.

Version 0.5.2 changes the allocation policy: status remains inspection only; ordinary new clients prefer an existing approved connection. A live lease on one tab does not prevent another client from reading inventory or using a different tab on that connection. If the approved connection has an active handler, the result is `WORKER_BUSY`, not an automatic extra connection attempt. Explicit independent workspace allocation remains available.

An unused legacy status assignment, or an ordinary transport-failed assignment with fresh settled evidence, can move to a healthy connection during inventory/workspace selection. Original requests, uncertain receipts, actor history, and target fences remain attached to their original identities. The shared connection scheduler uses live Chrome approval and explicit connector refusal. A page-operation error stays with that operation. Changing actors does not alter Chrome's or the destination's decision.

## Cancel one pending requester

`browser_pool_status` exposes each worker's epoch and bounded helper/attempt identities. After explicit user authorization, `browser_cancel_connection` requires those exact identities plus a durable request ID. It checks that the selected worker has no active handler, lease, or uncertain action; reserves cancellation inside that helper; then verifies the retained owned process exited and its reader drained.

The operation never closes Chrome, clicks Allow, starts a replacement, or reconciles a browser action. `canceled` is distinct from denial and transport failure. The canceled worker stays fenced across coordinator restart. Repeating the same cancellation request returns its original ticket; `browser_receipt` can inspect that ticket. A helper exit does not establish that Chrome removed its visible prompt.

After a verified cancellation, an explicitly requested `browser_workspace(replace_unhealthy=true)` prefers an approved sibling connection. It requires the durable matching cancellation receipt, verified helper exit and reader drain, and no pending work, leases, uncertain actions or protected stops on the canceled worker. Ordinary inventory does not resume it. If the approved sibling is busy, the ordinary replacement waits with `WORKER_BUSY`; requesting a separate task window remains an explicit choice.

## Know which layer refused an operation

Earlier observation errors could lose their originating reason when normalized. Bounded `diagnostics.phase` and `diagnostics.reason` now distinguish enrollment scope, unverified frame origin, frame scope, helper document identity, and an upstream access refusal. The existing checks remain in force. Diagnostics contain fixed tokens, not page text, credentials, or raw backend errors.

An access error while reading a sign-in page does not prove that a password suggestion was attempted. Permission, page access, and native password-menu support are separate facts.

## Saved website logins

Use the user's current authorization for the intended website and account. Ordinary page fields, site account pickers, and already-autofilled controls can be operated when observable. XyFlow's page catalog does not expose Chrome's browser-owned saved-password suggestion menu or Windows authentication controls. It does not retrieve or export saved credentials. An unavailable control must not be reported as missing user permission; an enforced denial must not be worked around through a new actor or driver.

## Evidence scope and installation

The source tests cover shared-helper reuse, two actors on separate targets, active leases, busy handlers, unknown-action preservation, explicit cancellation races, helper exit, reader drain, and coordinator restart. Disposable Chrome and controlled subprocess tests do not use a user's signed-in profile.

On December 2, an installed 0.5.1 connection successfully opened and observed a harmless new tab without a second connection attempt. A subsequent sign-in-page observation was denied. A redundant pending helper was stopped separately at the user's request while the approved helper was preserved. The older coordinator still retained a cached pending marker, and the sign-in-page denial remained unresolved. Those observations do not constitute live acceptance of 0.5.2.

Updating the running broker currently closes its connection helpers, although Chrome stays open. A recipient should schedule activation deliberately: another Chrome approval can be required. Source verification, installation, connection approval, and successful account access must be reported separately. See [validation](../VALIDATION.md).
