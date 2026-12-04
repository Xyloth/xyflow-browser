# Recovery repair candidate

Development branch: `fix/recovery-lifecycle-v2`, based on the published 0.5.2 release.
This document describes source work, not an installed release or restored browser access.

## Reproduced problems

An unverified frame origin was classified as `ACCESS_DENIED`, allowing an ordinary identity-validation problem to become a persistent pool-wide stop. A separate historical consent record could outlive its requester. Recovery status called both permission stops and pending consent `POOL_APPROVAL_PENDING`, even when no live approval request existed.

Immediate responses could contain a useful error phase and reason that the durable incident journal did not retain. A failed first observation could also lose stable target identity obtained before the failure. These gaps made later diagnosis depend on retaining the original tool response.

The repair separates these cases while preserving actual browser/enrollment permission checks and uncertain input outcomes.

## Source changes

- A locally unverified frame origin reports `FRAME_IDENTITY_UNVERIFIED`. It still prevents observation/input until the identity is verified, but does not create a browser-wide permission stop.
- Trusted local enrollment checks continue to reject out-of-scope operations. Their known per-operation scope is recorded without turning them into a global connection refusal. Upstream, helper, policy and unclassified historical refusals are not relabeled as local validation failures.
- Failure phase, reason and already-established opaque target/document identity survive controller restart. Strict enums and type/length validation exclude arbitrary messages, URLs, page content and credentials from durable diagnostics.
- Public pool errors distinguish permission, authentication, modal dialogs and live consent. A cached marker does not establish a visible prompt. Consistent restriction checks apply to both already-connected and newly assigned actors.
- Offline retirement of an already-exited modern consent requester has a distinct, evidence-bound outcome. It does not impersonate the live cancellation handshake or claim the old reader drained.
- A persisted retired-worker record prevents an ordinary read from automatically restarting that requester. Original requests and receipts retain their ownership and routing.

## Historical requester retirement

`browser_workstation.retired_attempts` is a local maintenance module. It does not launch, terminate or connect any browser/process and is not a remote reset API.

Inspection and planning bind the exact modern consent record to existing local operator observations. Application revalidates the process generations through the OS, acquires the existing controller locks, and compares the relevant logical journal state before changing the specific active consent projection. The event and receipt commit in one pool transaction. Action journals are not rewritten.

An externally observed lifetime end is recorded as `retired_obsolete_requester`, not as a successful live cancellation RPC. Missing evidence remains missing. Process exit does not establish the outcome of previously dispatched browser actions or imply approval was granted.

Retirement never deletes or resolves an independent `ACCESS_DENIED`, changes enrollment, grants Chrome consent, or replays input. Its offline maintenance requirement prevents it racing a cooperating live broker. Use its `--help` and exact generated plan identity; no hand-editing of gate rows is supported.

## Validation contract

The regressions cover first-observation provenance, SQLite restart/migration and atomic rollback, diagnostic redaction, local versus upstream failure classification, multiple actors, unknown post-input outcomes, and exact requester retirement/replay/races.

Two checks are especially important:

1. A denied or unverified local target remains blocked while a separate verified permitted target works through the approved connection.
2. A genuine upstream or unclassified historical restriction cannot be escaped by changing actor, helper or connection state.

Run the full source suite with owned isolated Chrome enabled. The native-wrapper suite uses fixtures and must not be presented as actual desktop interaction. Record exact counts, skips and source hash separately from live installed acceptance.

The historical unclassified observation refusal remains an unresolved dependency for the affected installation. Its origin cannot be inferred from a successful unrelated fixture, restart or generic Chrome Allow. This candidate does not silently reinterpret or remove that record.

### Candidate results — December 4, 2026

The frozen candidate passed **952 Python tests, zero failures/errors/skips**, on Windows/Python 3.12.7 with disposable real Chrome and subprocess fixtures enabled. The production source fingerprint was unchanged throughout:

`c5ec54ecc485c99717e2dbdb763fa24562faed6db013085f41926a0e600840bf`

The native-wrapper suite passed **43 deterministic fixtures**, zero failures/skips. It performed no actual desktop input. Neither suite used the enrolled browser profile or made model API calls.

```powershell
.\.venv\Scripts\python.exe scripts\run_validation.py --owned-chrome --report test-results/recovery-v2-python-validation-final.json
.\.venv\Scripts\python.exe scripts\run_native_validation.py
```

The first full Python run passed 950 tests and failed two older assertions that expected `ACCESS_DENIED` for unverified opaque frames. Those assertions now require `FRAME_IDENTITY_UNVERIFIED` plus exact bounded phase/reason and target/document provenance. The page remains unavailable until its identity validates. The full rerun above passed; generated machine-local reports remain outside Git.

Independent review covered classification, provenance loss after acknowledged input, offline process identity checks, atomic retirement, restart behavior and malformed persisted records. Historical operator records parsed successfully without a live retirement or connection attempt. The installed controller remains 0.5.2, and its connection has not been verified restored.

## Release and live acceptance

No successful source test constitutes live recovery. Keep the installed release unchanged until the candidate passes validation and the activation is appropriate for current shared work. Preserve state backups and original uncertain receipts.

For an eventual recovery claim, verify the running source identity, actual connection, fresh inventory, an independently counted harmless fixture interaction, and the user's requested page access. Check another client can reuse that approved connection. Report connection readiness and task access separately.

If the historical restriction remains unresolved, report that explicitly. Do not mark the incident resolved or manufacture a prompt for the user to click.
