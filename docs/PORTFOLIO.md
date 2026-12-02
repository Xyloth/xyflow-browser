# Project brief — XyFlow Browser

**Creator and project owner:** James Dye  
**Project:** Reliable browser task execution with less human intervention\
**Implementation:** Python, JavaScript/Node.js, SQLite, Windows named pipes, MCP, Chrome DevTools MCP  
**Development:** AI-assisted implementation and review using OpenAI Codex

## The operating problem

AI agents with working browser access repeatedly stopped at popups, URL-verification failures, timeouts, or broken Chrome connections. James had to tell them to try again, troubleshoot the connection, or disable and re-enable Chrome access in settings. Attempts consumed model usage without completing the requested work. This was especially disruptive when he was away from the PC and needed tasks to proceed without someone at the keyboard.

The requirement was straightforward: recover from ordinary browser-control failures and finish the authorized task with less user intervention.

## The contribution

James defined the workflow requirements, brought failures from actual use, set acceptance expectations, and directed successive releases. XyFlow grew into a shared MCP controller with 29 tools, per-client identities, coordinated connection workers, tab leases, fresh-document checks, durable action receipts, bounded recovery, and a shared improvement backlog.

The system uses Chrome DevTools MCP as its browser backend and adds worker coordination, fresh page targeting, failure classification, and bounded recovery. It can refresh a changed page without replaying the click, distinguish delayed reads from disconnects, and guide clients through supported recovery. Durable action receipts and coordinated tab access make that persistence more dependable when outcomes are uncertain or multiple agents share Chrome.

## Result in everyday use

On November 29, 2026, James estimated that his earlier browser workflows worked roughly 60–70% of the time and reported 100% success in his recent XyFlow use. That is a historical user report, not an instrumented comparison: there is no recorded denominator, fixed observation window, or evidence attributing the change to a single component. Later failures on December 2 produced further recovery fixes. The report captures the outcome that motivated the project: fewer interruptions and fewer tasks handed back unfinished.

Controlled tests establish specific recovery behaviors separately. XyFlow does not remove Windows authentication or guarantee that Chrome will never request consent.

## One interview example

A click navigated successfully, but the subsequent read used an expired snapshot. Reporting the whole operation as a failed click invited duplicate input. The correction separated input acknowledgment from destination observation, retried bounded reads without replaying the click, and preserved the original receipt when the outcome remained uncertain.

That example connects a user complaint to state modeling, debugging, test design, and a specific API contract. The [development journal](DEVELOPMENT-STORY.md) follows the other iterations.

## A later reliability review

Concurrent use exposed a dependency cycle: reconnecting required old actions to be reconciled, while reconciliation required the failed connection. Version 0.5.0 separated connection repair from action outcome and retained each original receipt. Version 0.5.1 then corrected an obsolete approval marker that could persist after a connection attempt ended. The regression suite covers both failure paths.

A separate host desktop-runtime URL-verification rejection still prevented observation of a Chrome approval dialog during acceptance testing. That rejection is outside these controller fixes. The review distinguished controller state defects, actual browser consent, and host-runtime access instead of treating every interruption as one popup problem. See the [incident record](CONCURRENT-RECOVERY.md) and [approval lifecycle](APPROVAL-LIFECYCLE.md).

## Evidence

The frozen 0.5.2 source run passed 884 Python tests with zero skips, including disposable Chrome, shared-connection and exact-cancellation cases, plus 43 native-wrapper fixtures. The native fixtures use controlled objects rather than desktop input. Earlier controlled endurance testing included multiple clients, owned-helper crashes, and 48 fixture submissions observed exactly once. [VALIDATION.md](../VALIDATION.md) separates source runs, historical results, CI and live-installation acceptance. Test counts alone do not establish production reliability; the tests' conditions and limits matter.

## Concise application description

> Created XyFlow Browser to reduce interruptions in my AI-assisted browser work. I defined the requirements and directed AI-assisted implementation of a 29-tool local Chrome controller with coordinated workers, fresh page observations, durable action receipts, and structured recovery. Reports from everyday use drove fixes for missing interactions, stale editor state, and cross-session recovery failures. Published the source, development history, and reproducible validation, including isolated Chrome tests that exercise helper failure and recovery without repeating uncertain input.

## What this does and does not establish

This demonstrates applied AI-assisted development, system decomposition, workflow integration, failure analysis, testing, documentation, and iteration from user evidence. It is a personal local deployment, not an enterprise product adoption claim. It does not by itself establish independent programming tenure, a production SLA, cloud operations experience, or a universal desktop-control runtime.

## Review path

1. Read the [development story](DEVELOPMENT-STORY.md).
2. Inspect the [architecture](ARCHITECTURE.md) and a representative contract in the [tool catalog](../TOOL-CATALOG.md).
3. Run the [isolated demo](DEMO.md) and inspect [validation](../VALIDATION.md).
4. Explore the imported release history. Snapshot import timestamps are real import dates, with original release dates separately documented.
