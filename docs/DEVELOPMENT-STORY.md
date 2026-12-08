# From "try again" to browser tasks that keep moving

XyFlow began because James Dye was spending too much time getting AI agents back to work. An agent could have browser access, hit a popup or a URL-verification failure, and return without completing the task. James would ask it to try again. Sometimes that worked immediately. Sometimes the connection was broken enough that he had to disable and re-enable Chrome access in settings.

The cost was repeated interruptions, wasted model usage, and unfinished work. Being away from the PC made it worse: the person who wanted to delegate a task became the person responsible for repairing the agent's tools. The requirement was to keep authorized browser work moving through recoverable failures, with less intervention from James.

Action receipts and safe retries became engineering requirements in service of that goal. They help an agent continue after a failure while accounting for input it may already have sent. This account follows the reliability problem through those technical decisions.

## What changed in use

On November 29, James estimated his earlier experience at roughly 60–70% of browser tasks working and described recent XyFlow use as working 100% of the time. This is a dated report of his experience, not an instrumented success-rate comparison. No fixed task count or observation window was recorded, and the improvement has not been isolated to one change. The later December 2 failures below qualify that early report and drove additional work.

Several implemented changes address the failures he described:

| Repeated interruption | How XyFlow addresses it |
|---|---|
| The browser connection failed while Chrome itself remained available | A Chrome DevTools MCP backend and shared coordinator expose connection state and supported repair for eligible transport failures. |
| A connection request timed out while its Allow prompt was still pending | A consent gate retains one live connection attempt; ordinary calls do not silently start another approval attempt. |
| A changed page or editor could no longer be read or verified | Fresh observations, document identity handling, and editor-frame fixes repair specific stale-state failures. |
| A slow read led to a reconnect and another consent prompt | Recovery distinguishes pending reads from transport loss and keeps eligible in-flight work on its existing connection. |
| The agent returned an error and left troubleshooting to James | Recovery tools and client instructions provide bounded next steps and require checking the actual task result. |
| The same limitations kept resurfacing across agents | Capability discovery, a shared backlog, and regression tests preserve and distribute what each iteration learned. |

These are documented mechanisms, not a measured allocation of the reliability gain. A stale-document verification failure inside XyFlow differs from a URL-policy rejection by a host desktop runtime. Repairing the former does not resolve the latter. Popups were part of the original problem; XyFlow does not disable Windows authentication, and genuine Chrome consent can still recur.

Representative implementation and regression evidence: the [connection consent gate and editor-frame proof](../browser_workstation/backend-entry.mjs), [bounded read recovery and post-action observations](../browser_workstation/core.py), [connection-attempt tests](../tests/test_backend_recovery_node.py), [read-recovery tests](../tests/test_core_recovery.py), and [editor verification tests](../tests/test_backend_editors.py).

James owned the problem definition, workflow feedback, acceptance requirements, and release direction. Implementation, code review, test construction, and diagnosis were AI-assisted through Codex. This account describes that collaboration. It does not imply every line was handwritten by James or every design detail was selected before development began.

The dates below come from preserved source releases and validation notes. They mark documented milestones, not a reconstructed minute-by-minute account of someone's thoughts. Git imports those snapshots retrospectively; [provenance explains the distinction](history/README.md).

## November 22 — Build a browser-control path agents can recover through

**Requirement.** Agents needed to keep working in an existing Chrome session when ordinary browser control failed, instead of repeatedly returning the problem to James. Multiple agents also needed to share that session without interfering with one another.

**Design.** One shared coordinator sits between MCP clients and Chrome DevTools MCP. Each adapter has a separate actor identity. A client acquires a short tab lease and presents an observation tied to the current document. The coordinator records the action before dispatch and retains its outcome in SQLite.

Several distinctions stayed central:

- A numeric page number is not a persistent tab identity.
- A page with the same URL may be a different document after reload.
- A deadline can stop a client waiting while browser work is still running.
- An acknowledged click differs from an observed task outcome.
- Agents sharing a browser need coordinated access, not a universal shared actor identity.

**Result.** The first release exposed 16 tools with leases, observations, fencing epochs, and durable at-most-once request handling. Repeating an existing request ID reads its receipt rather than dispatching again. An unknown outcome blocks new mutations on the affected page until reconciled.

**Limit.** At-most-once dispatch by this controller does not guarantee every external website transaction happens exactly once. Humans, other automation, and websites remain outside its complete control.

### A failed acceptance test changed the process

An early live harness reused a numeric page ID after reconnect. It navigated an existing tab to a fixture instead of selecting the newly created test target. A preservation assertion caught the mismatch; the original tab was restored and independently reobserved.

The correction required binding the returned new page, verifying its stable target, and checking the original inventory. The failed report was retained rather than overwritten by later passing results. A passing action check was insufficient if the surrounding session had been disturbed.

## November 26 — Complete the interactions people actually use

A task report identified several distinct limitations. Addressing it required more than adding one click method.

### Ordering and matching

**Problem.** Accessible ordering buttons expected Space, arrow keys, and Space. Focusing a button was insufficient. Matching controls also required movement between destinations.

**Change.** Leased, observed, receipted keyboard actions and accessible-element drag were added. Fresh observations verify each step. The controller does not assume an application's destination cursor starts at the item's previous position.

**Evidence.** Controlled real-Chrome fixtures exercised ordering, matching, and drag. They establish those interaction contracts, not compatibility with every custom canvas control.

### Navigation succeeded while the response looked like failure

**Problem.** A click opened a new view, but navigation expired the old observation. The caller saw `STALE_SNAPSHOT` even though the input had taken effect.

**Change.** Input acknowledgment and destination observation became separate facts. The coordinator retries bounded reads of new state without repeating a click or reconnecting a healthy transport. If evidence remains unavailable, it preserves the uncertainty and original request ID.

### An action intentionally removed its own tab

**Problem.** A return button closed its tab. `PAGE_MISSING` did not distinguish an expected closure from failed input.

**Change.** An action can declare expected tab closure. The coordinator checks the stable browser target, not just disappearance of a numeric ID. A separate reconciliation path records closed-target evidence and an independently observed destination.

**Limit.** Tab closure proves tab closure; it does not establish a saved form, payment, or other business result. Unexpected closure remains uncertain.

### Tool ergonomics were defects too

Lease bounds and request-ID rules were initially learned from validation errors. Reading pages could duplicate content in both an element list and full snapshot.

The release published argument constraints, added lease renewal, and introduced snapshot-only output, character limits, pagination, subtree selection, and text-match context. These changes reduced unnecessary calls and made valid arguments easier to construct.

Release 0.2.0 expanded the interface from 16 to 20 tools.

## November 27 — Repair verification instead of removing it

**Problem.** Opening a rich editor could make its page unreadable to XyFlow while native desktop controls still worked.

**Diagnosis.** A controlled reproduction showed that `document.open/write` could leave a cached iframe URL at `about:blank` after authoritative Chrome DevTools Protocol state reported the inherited document URL. Cache equality kept rejecting a stable document.

**Change.** The replacement checks authoritative frame, loader, parent, execution-context, and effective-origin evidence twice, preserving coverage and identity checks. Actual document changes still invalidate old observations. Opaque or out-of-scope origins remain outside ordinary interaction.

The design choice was to repair the broken test using better evidence. Removing verification would have hidden the symptom while introducing another class of mistakes.

### Duplicate labels and missing state

Pages can contain several controls with the same role and name. Optional observation-bound UIDs now disambiguate them. A UID must have appeared in the actor's observation and still identify the same document and element. A replaced node is rejected even if its label and position match.

Observations gained selected, checked, expanded, disabled, and required state where known. Failure provenance separates a failed read from the outcome of an earlier mutation.

**Evidence and boundary.** Controlled editor, duplicate-control, and state-observation checks passed. The exact originally reported live editor was not retested. That limitation remained in the release notes.

## November 27 — Make installed capabilities discoverable

**Requirement.** Every agent should know which controller is running. An older cached tool schema should not be mistaken for the current broker's capabilities.

**Change.** Release 0.3.1 distinguished running source, on-disk source, adapter version, and cached catalog. Existing status calls gained fingerprints, release metadata, capability lists, and documentation paths.

**Result.** Older adapters could learn about the newer broker without restarting Chrome or other tasks. Missing tool arguments still require supported schema refresh or a fresh client; advertising a capability does not change a cached schema.

**Deployment requirement.** Prepared source is not activated software. Private release acceptance checked the running fingerprint and preserved tabs and action records before recording installation success.

## November 28 — Keep a slow read from becoming a connection incident

**Failure chain.** A slow read was treated as a broken connection. Replacing the connection caused another Chrome consent request. The desktop runtime then could not reliably observe that surface. An observation delay became a larger interruption.

**Change.** Recovery distinguishes stale observations, pending late reads, actual transport loss, partial frame coverage, dialogs, consent, leases, authentication, and access stops. A planner advises a supported next step; it does not execute arbitrary retries.

Pending read handlers retain their connection and fence overlapping work. Late terminal responses remain visible instead of disappearing behind a healthy transport status. A narrowly bounded stalled-read retirement path requires proof that only eligible reads remain, no uncertain input or foreign lease exists, and the owned helper exited before replacement.

The intended behavior is persistence with evidence, not an endless retry loop.

### A desktop fallback with the same discipline

The optional desktop wrapper applies fresh observations, cooperative leases, one-action receipts, and reconciliation to a supported native runtime. It provides ordinary click, key, scroll, and drag, including conversion of observed screenshot/crop coordinates.

It does not implement a new mouse driver. A host must supply `@oai/sky`; the wrapper inherits that runtime's boundaries and does not provide credential entry or application termination.

Native testing exposed another distinction: input can succeed even if the subsequent capture fails. The wrapper preserves these outcomes separately and returns bounded ephemeral diagnostics. Raw error details stay out of durable feedback logs.

**Remaining gap.** If the issuing native runtime disappears before input settles, its supported API has no verified settlement/adoption endpoint. The unknown action and fence remain. Elapsed time or issuer death is not treated as cancellation.

### Make usage a reviewable backlog

**Requirement.** Hiccups and useful ideas should accumulate rather than disappear between conversations.

**Change.** Browser and desktop layers record normalized failures. Agents add otherwise invisible gaps, workarounds, and suggestions through feedback tools or a local CLI. Observations and hypotheses are distinct; updates preserve the original report. A successful workaround does not automatically close a defect.

Reports exclude credentials, cookies, page text, screenshots, typed values, and full URLs. Logging is local deterministic code with no model calls. A suggestion is reviewable data, not authority to change the system automatically.

Release 0.4.0 exposed 25 tools.

## What the historical evidence establishes

The November 28 private-release record reports:

- 615 passing Python tests and 43 passing native fixture tests.
- 17,680 synthetic recovery-planner state combinations within three tests; these are not 17,680 end-to-end runs.
- An endurance exercise with two MCP clients, three actual owned-helper crashes, and 48 fixture submissions observed exactly once.
- Preservation of 2,631 existing action records and 16 original tab URL entries during activation. The inventory comparison used URL multiplicity, not stable-target proof for every original tab.
- Actual native interaction with an observed normal Chrome consent prompt, with process evidence that Chrome and Codex remained running.

These are particular controlled tests and one private installation. They do not establish enterprise adoption, all-site compatibility, an uptime percentage, or immunity to power/network failures. Current public-release results belong in [VALIDATION.md](../VALIDATION.md).

## November 29 — Package it for another workstation

The public distribution separates reusable source from private enrollment and runtime state. It adds setup, diagnostics, neutral paths, source-release metadata, licensing/attribution, and a package excluding private evidence and browser state.

Original archives remain preserved privately. Git imports sanitized snapshots and discloses those transformations. New packaging changes have their actual commit dates.

The public source fingerprint is an integrity comparison, not a digital signature or proof that a new user's Chrome is connected. Local connection evidence remains separate from release verification.

That distinction is part of the project's standard: a record should say what was observed, what changed, and what remains unproven.

### A clean machine challenged the tests

The first public Windows CI run installed successfully on Python 3.12 and 3.13, then failed two assertions on each runner. The runner supplied a short temporary-directory alias while the controller returned the canonical full path. Both named the same directory. Local testing had not exposed that difference.

The correction was in the tests: compare against the resolved path while retaining exact scope and identity checks. The application was not changed to accept arbitrary paths, and the failed CI record remains visible. This is why a clean-runner check matters even after a large local suite passes.

## December 2 — Keep one session's recovery from blocking the others

**Observed problem.** With several agents using the workstation, a failed connection and two unresolved actions from other sessions prevented a new task from recovering. The original reconnect guard protected shared work, but its interaction with reconciliation created a circular dependency: resolving an action needed the connection that could not yet be repaired.

**User priority.** A recoverable managed page could be sacrificed if necessary; a shared outage stopping every unrelated task was the worse outcome. More windows were acceptable, provided allocation stayed bounded and agents preferred their own prior workspaces.

**Design change.** Version 0.5.0 separates observation recovery from transaction outcome. An explicit repair retires the exact owned helper with exit proof and keeps historical receipts unchanged. A bounded worker pool isolates controller calls while sharing stable-target coordination and original request ownership. Recovery guidance now incorporates the connection's actual availability rather than promising reads that cannot run.

**Engineering lesson.** Individually sensible checks need testing in combination under concurrent use. The new coverage exercises that composition, including timed-out input with zero outstanding caller entries, foreign unresolved actions, helper replacement, worker saturation and retained ownership. The [detailed design record](CONCURRENT-RECOVERY.md) preserves the observed cause, tradeoffs and limitations without publishing private session data.

### An ended approval attempt retained a live-looking marker

**Observed problem.** A user-authorized browser restart ended a connection attempt, but the pool retained its earlier approval-pending marker. The connection owner's fresh diagnostics reported a settled transport failure while other actors saw cached consent state.

**Change.** Version 0.5.1 adds bounded, non-starting diagnostic refresh and helper/attempt-specific terminal evidence. An obsolete marker can be retired after a proved ordinary transport failure; an active approval, unknown outcome or protected stop remains distinct. A narrow offline migration covers the older persisted marker without changing any original action outcome. The [approval-lifecycle record](APPROVAL-LIFECYCLE.md) details the conditions and regression coverage.

**Evidence.** The frozen source run passed 798 Python tests with zero skips, including disposable Chrome and socket lifecycle tests, plus 43 native-wrapper fixtures. That establishes the tested source behavior, not a successful connection in an existing signed-in profile.

### Reassess the diagnosis at every layer

Acceptance testing also encountered a genuine new Chrome permission request and a separate host desktop-runtime URL-verification rejection. The runtime stopped before supplying the observation needed to interact with that dialog. XyFlow's wrapper classified and preserved the returned stop; it did not originate the upstream URL error. Explaining all of these conditions simply as a forbidden Allow click or a broken connection was too broad.

The recovery cycle and stale approval marker were still independently demonstrated controller defects. Their fixes remain justified by their reproductions. The pool's broader architecture serves concurrent work, but independent helpers share browser-level consent. A later cross-client check found that a fresh actor could start another consent-requiring helper even though an existing worker was connected. That finding prompted the 0.5.2 routing correction below; multi-client live acceptance remains separate. One connected worker is insufficient evidence of restoration for every agent.

This review makes the acceptance criterion more precise: preserve genuine pending attempts, prefer a usable established connection for unrelated new work, retain isolation when it is needed, and verify actual page access from distinct actors. Source tests, installed identity, connected status and completed browser interactions are reported as separate stages.

## December 2, 2026 — Reusing approval without losing coordination

**Observed problem.** A new client could allocate a helper during a status check, then request a redundant Chrome connection even though another helper was already approved. A sign-in-page read also returned a generic access refusal before any saved-password interaction, making the origin hard to diagnose.

**Change.** Version 0.5.2 keeps status read-only, prefers approved connections, lets independent tabs share them with target-specific fences, and returns busy instead of starting another consent attempt. A separate explicit cancellation operation binds the exact worker, helper and attempt, retains a durable ticket, and requires helper exit and final reader drain. Bounded diagnostic tokens distinguish refusal origins without logging private page content.

**Verification boundary.** Controlled multi-client, disposable Chrome, subprocess and restart tests cover these contracts. A prior live 0.5.1 new-tab test is recorded separately; it does not establish installed 0.5.2 behavior or successful account login. See [connection reuse and cancellation](CONNECTION-REUSE.md).

## December 8, 2026 — Let the owner choose how files are uploaded

An ordinary receipt attachment exposed a missing configuration workflow. Browser access was working, but this installation had no upload folders configured. The upload path rejected both JPG and PDF files before file input. A generic access-denied result obscured that local cause, and the installation had no owner panel for changing the existing upload scope.

The owner wanted agents to use files from different project folders without enrolling each folder. Version 0.5.4 adds a separate upload setting: explicitly selected local files, existing enrolled folders, or disabled uploads. The selected-file path grants the normal upstream handler the exact canonical file for that request and restores its original scope after completion. It retains page identity, request receipts, and the upstream handler; the owner setting is independent of connection enrollment.

Review also caught an interaction with SDK cancellation: a canceled request can intentionally produce no reply. A queue waiting only for that reply would never advance. The implementation now removes canceled queued work and waits for actual in-flight execution to settle. Regression coverage includes real SDK cancellations, file-chooser buttons, Unicode filenames, cross-folder JPG/PDF uploads, setting changes, and independently verified received bytes. Source and installed acceptance are reported separately in [validation](../VALIDATION.md).
