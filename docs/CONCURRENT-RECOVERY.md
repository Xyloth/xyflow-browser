# Concurrent-session recovery

XyFlow carries out authorized browser work. The calling assistant applies its instructions when choosing the action. Honor a current explicit refusal for the operation, connection, or runtime the issuer refused. Continue unrelated authorized work. An unexplained error is evidence to diagnose. Historical page failures and obsolete approval records do not become live connection restrictions.

## The production case that motivated 0.5.0

On December 2, 2026, an ordinary browsing task encountered a failed browser connection while two other sessions had unresolved actions. Opening another tab did not help because it used the same connection.

Each individual check had a valid purpose: preserve uncertain input, prevent one actor from taking over another's receipt, and require fresh page evidence before recording an outcome. Together, those checks created a circular dependency. Reconnection required the old actions to be resolved, but resolving them required the failed connection. Recovery guidance also incorrectly implied that reads were still available.

This was an availability defect in the interaction between shared recovery and concurrent sessions. The trigger that originally caused the connection to fail was not established. The observed dependency and its recovery consequences were reproducible independently of that trigger.

## Reassessment after live acceptance

Later acceptance testing encountered two additional conditions: an obsolete shared approval marker and a host desktop-runtime URL-verification rejection. Neither explains away the independently reproduced recovery cycle above.

| Condition | Evidence and ownership | Response |
|---|---|---|
| Failed connection plus foreign unresolved actions | Controller guards prevented reconnection while reconciliation needed that connection; reproduced in isolated tests. | Separate observation repair from action outcome and retain original receipts. |
| Ended connection attempt still marked approval-pending | Fresh diagnostics showed a settled transport failure while the coordinator retained the old marker. | Refresh matching-attempt evidence and retire only the obsolete marker; see [approval lifecycle](APPROVAL-LIFECYCLE.md). |
| Genuine new Chrome approval request | A new connection attempt may still await browser permission after the obsolete marker is removed. | Preserve that request and report consent as pending. The controller does not grant it. |
| Host desktop runtime cannot verify a browser URL | The native observation call rejected access before providing a usable screenshot or target. | Report the host-runtime limitation separately; worker repair does not fix it. |

The worker pool also implements the requested concurrent-workspace capability. It is a broader architectural choice, not proof that more helpers eliminate Chrome's shared consent requirement. Controlled concurrency tests support its isolation contracts; the actual enrolled connection must still pass live acceptance.

## Separate the questions

**Can we read the browser again?** A failed controller helper can be retired and replaced after its exact process exit is verified. This does not close Chrome, discard its tabs, or infer what a website did.

**Did an earlier action finish?** Its original receipt, actor, request ID and target remain intact. A replacement connection does not convert an unknown outcome into success or failure. Fresh evidence can then support reconciliation through the original actor.

**Can an unrelated task continue?** Independent connection workers have separate controller locks and helper processes. The pool keeps shared request routing, stable-target leases and unresolved-target fences. A blocked call on one worker must not hold the pool's lock while another worker reads an unrelated page.

The resulting policy favors continued useful work while keeping uncertainty attached to the specific action and target that produced it.

## Bounded workers and windows

The default pool allows eight workers, with one capacity slot reserved for explicit recovery, and at most eight managed windows. Actors prefer their assigned worker. Allocation and replacement use durable request tickets; a response timeout does not cause a second window to be opened automatically.

The pool uses the existing authorized Chrome connection mode. It does not copy profiles or cookies, create another signed-in identity, or make a new window equivalent to an independent Chrome process. Separate helpers isolate controller failures; they do not isolate a crash of Chrome itself or Windows.

An explicit managed window opens at the authorized HTTP(S) URL supplied by the caller. Subsequent ordinary `browser_open_page` tabs retain the upstream browser's placement behavior; exact placement of every new tab in an earlier window is not promised. Tasks should reuse their observed stable targets. A human adding or moving a tab into a managed window causes ownership checks to preserve that window instead of closing unowned work.

At capacity, reclamation considers idle managed windows in least-recently-used order. The backend must prove that their target membership is still owned before closing anything. Active leases, unresolved actions and unowned tabs prevent automatic eviction. A capacity result is explicit; the controller does not keep spawning windows until the screen is unusable.

An actor can explicitly resume a worker in its own recorded history to gather fresh evidence for an older receipt. This changes routing, not receipt ownership. Process liveness is reported only as verified live, verified exited, or unknown; absence of evidence never becomes permission to impersonate a departed actor.

## Recovery protocol

1. Read current status and recovery guidance. A healthy transport is not proof that the browser connection is usable.
2. Check active handlers and access stops. Pending approval remains one attempt; a new helper is not a method of bypassing denial or authentication.
3. For an eligible failed connection, persist an explicit repair ticket tied to the current epoch.
4. Retire the exact owned helper and verify its exit. Zero outstanding caller entries alone is insufficient, because a timed-out input may still have run.
5. Replace the helper while preserving Chrome, all action journals and original ownership. Record proof and the new epoch.
6. Relist stable targets and obtain new observations. Continue unrelated tasks; reconcile the original action only when its outcome is supported.

Repair is idempotent by ticket. A crash between retirement and receipt persistence remains an uncertain repair result; it does not authorize replay of website input. The existing strict reconnect and stalled-read retirement contracts remain available for their original cases.

An already-exited helper can retain expired pure-read records that will never settle by further polling. Fresh fatal-state status with `dead_helper_read_retirement_eligible=true`, followed by a recovery plan selecting `browser_repair_connection`, exposes the explicit repair path for that case. The backend verifies the exact helper's exit and reader drain and rechecks late terminal stops before replacement. This is not permission to infer settlement from time or to erase uncertain input. See the current [tool catalog](../TOOL-CATALOG.md) for the complete conditions.

## Verification scope

Regression tests reproduce the failed-connection plus foreign-uncertainty combination, preserve original action records, exercise exact helper retirement, and check isolation, capacity, ownership and approval handling. Disposable Chrome checks exercise actual helper processes and managed windows. Full executed counts and source evidence are recorded separately in [VALIDATION.md](../VALIDATION.md).

Source validation is not a live connection claim. Private installation acceptance separately checks the installed fingerprint, preservation of existing records and actual page access. Private inventories, page contents, owner identities and credentials are excluded from this report.

This release addresses the demonstrated recovery dependency. It is not an uptime guarantee or a claim that every browser, website, network or operating-system failure can be repaired automatically.
