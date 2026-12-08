# Changelog

## 0.5.4 — Owner-selected uploads, December 8, 2026

- Add an owner setting for explicitly chosen files from any local folder, alongside the existing enrolled-folder mode and optional disabled uploads.
- Add an Upload settings dashboard panel, Windows launcher, and local status/set CLI. Preserve prior settings and change records without editing connection enrollment or restarting Chrome.
- Apply an exact-file scope to the normal upstream upload handler; recheck the setting revision, canonical file identity, and page identity before input. Preserve leases, uncertain receipts, and upstream refusal results.
- Distinguish missing upload configuration, an unsupported or unavailable file, and a changed setting from Chrome connection errors. Document how to change modes after activation without enrolling every project folder.

Consult [validation](VALIDATION.md) and current running-version evidence for executed tests, publication, and live activation separately.

## 0.5.3

- Scope page refusals and late operation errors to the original action. Keep actual Chrome connection outcomes distinct.
- Archive old pool markers at startup without altering browser action journals.
- Report FRAME_IDENTITY_UNVERIFIED when an observation cannot verify the origin of a frame.


Dates describe documented releases. Versions 0.1.0–0.4.0 were imported from preserved archives as retrospective sanitized snapshots; they are not original Git development commits. See [provenance](docs/history/README.md).

## 0.5.2 — Approved-connection reuse and precise cancellation, December 2, 2026

- Prefer an existing approved connection for ordinary clients; make status nonallocating and return busy instead of starting a redundant approval attempt.
- Preserve stable-target leases and uncertain receipts while independent tabs share a healthy helper; retain original ownership across eligible transport recovery.
- Add explicit worker/epoch/helper/attempt-bound pending-request cancellation with durable tickets, exact helper exit, reader drain, late protected evidence, and restart persistence. No Chrome close or replacement occurs.
- Validate connection evidence atomically before replacing accepted state, and retain bounded origin/reason diagnostics for observation denials.
- Remove a historical workstation-specific saved-login pause from portable adapter guidance. Explain the distinction between user authorization and browser-owned password menus absent from the page catalog.
- Publish source validation separately from live installation and account access. See [the design and evidence scope](docs/CONNECTION-REUSE.md).

## 0.5.1 — Approval-attempt lifecycle, December 2, 2026

- Refresh blocked workers with bounded non-starting diagnostics across sessions.
- Retire an obsolete pending marker after fresh matching proof of settled transport failure; retain actual pending approvals, unknown outcomes and protected stops.
- Expose blocking worker and evidence-freshness diagnostics.
- Migrate a verified-ended legacy attempt through a short-lived, audited offline receipt tied to unchanged journals.
- Add the live-failure regression sequence and keep installed page access separate from source validation.

## 0.5.0 — Concurrent-session recovery, December 2, 2026

- Separate connection repair from action reconciliation so a failed connection and another session's unresolved action cannot form a circular recovery dependency.
- Preserve all uncertain action receipts and original ownership; restore observations only after verified retirement of the exact connection helper.
- Add a bounded pool of independent workers, persistent actor affinity, shared target coordination, and owned-window allocation with durable request routing.
- Classify connection failure phase and subtype, and make recovery guidance reflect actual connection availability.
- Add read-only owner-liveness evidence without revealing process identity or granting another actor access to receipts.
- Add three MCP tools: pool status, managed workspace allocation, and explicit connection repair; 28 tools total.

See the [incident and design record](docs/CONCURRENT-RECOVERY.md) and [validation evidence](VALIDATION.md). The controller preserves Chrome's ordinary consent and authentication boundaries.

## 0.4.1 — Public distribution, November 29, 2026

- Generalize workstation-specific installation paths and plugin configuration.
- Add dependency setup, installation diagnostics, documented enrollment, and explicit optional client/startup registration.
- Separate source-release verification from historical installed-connection verification. Hash consistency does not prove a current Chrome connection.
- Add the public development journal, architecture and portfolio brief, reproduction demo, contribution guidance, license and third-party notices.
- Add public packaging/validation automation and retain private state outside the distribution.
- Preserve the 25-tool browser contracts; the optional desktop runtime remains supplied by its host.
- Correct two test expectations exposed by fresh Windows runners using short temporary-directory aliases; canonical path checks remain enforced.

See [current validation](VALIDATION.md) for executed checks and their exact scope.

## 0.4.0 — Recovery and feedback, November 28, 2026

- Add recovery status/plans and shared feedback tools, expanding the catalog to 25 tools.
- Preserve pending late reads; distinguish observation delays from actual transport failure.
- Add explicit proof-bound stalled-read helper retirement and partial-frame diagnostics.
- Add optional supported native recovery with fresh observations, cooperative coordination, receipts, and bounded ephemeral diagnostics.
- Introduce shared sanitized failure/idea logging and a CLI for clients with older catalogs.

## 0.3.1 — Capability adoption, November 27, 2026

- Expose running/on-disk/adapter version distinctions and source fingerprints.
- Make release information, capability lists, and documentation discoverable through existing status calls.
- Preserve shared broker state while older clients discover newer capabilities.

## 0.3.0 — Editor identity and observed targets, November 27, 2026

- Repair a reproduced editor-read failure caused by stale cached iframe URLs after document replacement.
- Add observation-bound control UIDs for duplicate accessible labels.
- Report known selection/control state and distinguish read failure from prior-input outcomes.
- Retain the limitation that the exact originally reported live editor was not retested.

## 0.2.0 — Interaction coverage, November 26, 2026

- Add keyboard input, accessible drag/drop, lease renewal, and closed-target reconciliation; 20 tools total.
- Separate navigation acknowledgment from destination observation and support expected tab closure.
- Add compact/paginated/subtree/text-context observations.
- Publish lease TTL and request-ID argument constraints.

## 0.1.0 — Shared coordination, November 22, 2026

- Introduce one shared local coordinator with independent MCP client actors.
- Add tab leases, epoch/document fencing, and durable action receipts.
- Preserve uncertain outcomes rather than automatically replaying input.
- Establish isolated-browser testing and session-preservation checks.
