# Validation and evidence

XyFlow distinguishes simulated backend tests, disposable real-Chrome tests,
optional host-dependent desktop interaction, and a user's live installation.
None is silently substituted for another.

## Source validation 0.5.4 — December 8, 2026

The frozen Windows suite passed **944 Python tests with zero skips**, including eight new disposable-Chrome upload cases. A final additional regression against the pinned upstream filesystem validator passed separately after it was added during the full run. The production source fingerprint was unchanged. **43 native-wrapper fixtures passed** with no desktop input. None of these tests used a signed-in user profile or made model API calls.

- [Full Python result](evidence/public-0.5.4-python-validation.json)
- [Additional upstream validator regression](evidence/public-0.5.4-validator-validation.json)
- [Native fixture result](evidence/public-0.5.4-native-validation.json)
- [Source release receipt](evidence/RELEASE-0.5.4-20261208.json)

Coverage includes JPG/PDF files from different folders with no enrolled roots, file-chooser proxy buttons, Unicode and empty files, owner setting reloads without reconnecting, typed local upload errors, policy/file/document changes before input, exact-file scope restoration, preserved uncertain outcomes, and active/queued SDK cancellation. The loopback test server independently checks byte counts and SHA-256 values. The upstream validator test confirms that the chosen file is accessible during its grant, its sibling and parent remain excluded, and its grant is removed afterward.

Source validation establishes this implementation's tested behavior. An existing installation still needs activation, an owner setting, and separate live acceptance. It does not establish successful reimbursement submission or acceptance by an arbitrary website. See [upload settings](docs/UPLOAD-SETTINGS.md).

## Source validation 0.5.2 — December 2, 2026

The final frozen Windows run passed **884 Python tests with zero skips**, including disposable Chrome, real MCP/pipe workers, and controlled subprocess exit cases. The runtime source hash matched before and after the run. **43 native-wrapper fixtures passed** without desktop input. Both runners made zero model API calls and did not use the user's signed-in profile.

- [Python result](evidence/public-0.5.2-python-validation.json)
- [Native fixture result](evidence/public-0.5.2-native-validation.json)
- [Source receipt](evidence/RELEASE-0.5.2-20261202.json)

New coverage exercises read-only status without allocation, shared approved connections with separate tab leases, ordinary transport failover with original receipts preserved, exact pending-attempt cancellation, late protected outcomes, final reader drain, durable cancellation across restart, and explicit canceled-worker replacement preferring an approved sibling. Fixed diagnostic tokens retain access-refusal provenance without page content or credentials.

The development workstation's installed 0.5.1 helper was separately preserved while one redundant pending helper was stopped. Its cached marker and a sign-in-page access refusal remained unresolved. The 0.5.2 source results do **not** establish installed behavior, prompt disappearance, saved-password-menu support, or successful account login. See [connection reuse and activation limits](docs/CONNECTION-REUSE.md).

## Source validation 0.5.1 — December 2, 2026

The frozen Windows run passed **798 Python tests with zero skips**, including
owned Chrome and socket lifecycle fixtures. The runtime source hash was unchanged
through the run. **43 native-wrapper fixtures passed** without desktop input.

- [Python result](evidence/public-0.5.1-python-validation.json)
- [Native fixture result](evidence/public-0.5.1-native-validation.json)
- [Source receipt](evidence/RELEASE-0.5.1-20261202.json)

Added coverage includes foreign-worker non-starting refresh, typed terminal-attempt
classification, protected-stop precedence, persistence, concurrent diagnostics,
read-only legacy preflight, bounded evidence migration and actual coordinator
startup consuming that migration with original unknown actions unchanged.
See [approval lifecycle](docs/APPROVAL-LIFECYCLE.md). Live installation acceptance
is separate; this source receipt does not assert it succeeded.

## Public release 0.5.0 — December 2, 2026

The final Windows run passed **753 Python tests with zero skips**, including the
opt-in disposable Chrome tests. The source fingerprint was identical before and
after the run. **43 native-wrapper fixture tests passed**, with no actual desktop
input. Both runners make zero model API calls.

- [Python result](evidence/public-0.5.0-python-validation.json)
- [Native fixture result](evidence/public-0.5.0-native-validation.json)
- [Source release receipt](evidence/RELEASE-0.5.0-20261202.json)

New actual-Chrome coverage exercises independent helpers attached to one disposable
browser, shared stable-target fences, loss of an action acknowledgment, helper
termination while another helper remains usable, and explicit repair without
replaying the unknown action. Managed windows are opened at a fixture URL; closure,
restored ownership and already-closed targets are checked against authoritative
target inventory. These tests do not use an existing signed-in profile.

Deterministic and subprocess regressions additionally cover two foreign unknown
actions, pending late reads, late denial during helper retirement, durable repair
tickets, shared pause races, worker/window capacity, restart migration, identity
ownership, and read-only receipt access while a worker is busy. See the
[design and incident record](docs/CONCURRENT-RECOVERY.md).

Public source verification is recorded in `CURRENT-RELEASE.json` and its linked
release receipt. It compares local source hashes; it is not a digital signature,
an independent security audit, or evidence that a recipient's browser is connected.
`product.release.validation_scope` identifies the evidence scope and static
metadata reports `connection_verified: false`. Consult live `browser_connection`
separately after authorized enrollment.

## Previous public release 0.4.1

The November 29 release passed 645 Python tests and 43 native fixtures. Its
original evidence remains unchanged:

- `evidence/public-python-validation.json`: the full final Python run, including opt-in isolated browser tests.
- `evidence/public-native-validation.json`: deterministic tests of the native wrapper with a fixture runtime; no actual desktop input.
- `evidence/public-installation-validation.json`: dependency and source diagnostics after a separate virtual-environment installation; no browser enrollment.
- `evidence/public-demo-validation.json`: actual disposable Chrome lease and duplicate-request checks against a loopback-only synthetic page.

The GitHub **Windows validation** workflow repeats installation and the full suite
on fresh Windows runners with Python 3.12 and 3.13. Workflow status and logs are
the authority for those independent runs; local results do not prove CI passed.
Counts in each JSON report are authoritative for that run.

## Reproduce

From the extracted project after [installation](docs/INSTALL.md):

```powershell
.\Test-Installation.ps1 -Json
.\.venv\Scripts\python.exe scripts\run_validation.py --owned-chrome
.\.venv\Scripts\python.exe scripts\run_native_validation.py
.\.venv\Scripts\python.exe examples\reliability_demo.py
```

The Python runner enables both explicit Chrome fixture gates. It creates temporary
owned profiles and loopback pages. The native fixture runner uses controlled
objects, not a user's Windows desktop. Reports go to ignored `test-results/`.
No test above registers the public controller, invokes a model, or uses the
existing signed-in profile. Omit `--owned-chrome` for the faster unit-only run;
its Chrome tests are then explicitly skipped.

Do not run historical `--enrolled` integration commands against real work as a
substitute for these fixture tests. They are retained for source history and
require a separate review of the specific live-profile scope.

## What the tests cover

- Client identities, lease conflict and expiry, stale documents, frame coverage,
  origin boundaries, duplicate controls, and mutation receipts.
- Uncertain input, duplicate request IDs, delayed reads, helper-process failure,
  controlled reconnection, and preservation of unresolved outcomes.
- Keyboard/reordering, rich editor identity, expected tab closure, compact
  observation and pagination.
- Shared feedback persistence/redaction and release identity mismatches.
- Public installer argument handling on Windows PowerShell 5.1 and PowerShell 7,
  dry-run behavior, and preservation of existing client registration.
- Packaging from immutable Git objects, rejection of symlinks/private artifacts,
  version validation, manifest integrity, and reproducible ZIP output.

## Historical private validation

[The sanitized historical summary](evidence/HISTORICAL-VALIDATION.json) records the
November 28 private 0.4.0 release: 615 Python tests, 43 native fixtures, and an
owned-browser endurance run with 603 assertions across 24 cycles, two clients,
three actual owned-helper crashes, and 48 fixture submissions observed once.
The recovery planner also exercised 17,680 combinations within three tests;
that is not 17,680 independent end-to-end tests.

Those records document how the project developed. The sanitized source imports
are not byte-identical private archives, and historical passing results are not
claimed as fresh public-release validation. Raw browser inventories, action
ledgers, private screenshots, and source workstation paths remain unpublished.

## Practical limits

- A successful controlled fixture does not prove compatibility with every site,
  editor, browser update, download, login flow, or native dialog.
- Tab/desktop leases coordinate cooperating clients; they do not lock out humans
  or unrelated automation.
- At-most-once controller dispatch is not universal exactly-once website behavior.
  Uncertain receipts remain uncertain until appropriate evidence resolves them.
- Chrome may ask for connection consent again. Protected authentication, MFA,
  policy denials, and unsupported host controls are not bypassed.
- Native input settlement after issuer loss remains unresolved when the host
  cannot prove whether the action finished. Time elapsed is not proof.
- There is no public enterprise deployment, uptime SLA, fleet validation, or
  measured productivity percentage. This release does not fix PC power recovery,
  Windows login, or network outages.

## Publication checks

`scripts/audit_public_tree.py --history` inspects every tracked revision for
private/generated artifacts and common credential patterns. It prints paths and
categories rather than secret matches. It supplements review; no pattern scan
can establish that arbitrary source is free of every possible secret.

`scripts/package_release.py` packages immutable reviewed Git blobs, rejects
private/generated paths, and adds a file-by-file SHA-256 manifest. The separate
`SHA256SUMS.txt` checks the completed ZIP. Dependency directories, runtime state,
local configuration, and private logs are not distributed.
