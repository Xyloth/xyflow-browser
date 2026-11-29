# Project brief — XyFlow Browser

**Creator and project owner:** James Dye  
**Project:** Reliable browser task execution with less human intervention\
**Implementation:** Python, JavaScript/Node.js, SQLite, Windows named pipes, MCP, Chrome DevTools MCP  
**Development:** AI-assisted implementation and review using OpenAI Codex

## The operating problem

AI agents with working browser access repeatedly stopped at popups, URL-verification failures, timeouts, or broken Chrome connections. James had to tell them to try again, troubleshoot the connection, or disable and re-enable Chrome access in settings. Attempts consumed model usage without completing the requested work. This was especially disruptive when he was away from the PC and needed tasks to proceed without someone at the keyboard.

The requirement was straightforward: recover from ordinary browser-control failures and finish the authorized task with less user intervention.

## The contribution

James defined the workflow requirements, brought failures from actual use, set acceptance expectations, and directed successive releases. XyFlow grew into a shared MCP controller with 25 tools, per-client identities, tab leases, fresh-document checks, durable action receipts, bounded recovery, and a shared improvement backlog.

The system uses Chrome DevTools MCP as its browser backend and adds a shared connection, fresh page targeting, failure classification, and bounded recovery. It can refresh a changed page without replaying the click, distinguish delayed reads from disconnects, and guide clients through supported recovery. Durable action receipts and coordinated tab access make that persistence more dependable when outcomes are uncertain or multiple agents share Chrome.

## Result in everyday use

On November 29, 2026, James estimated that his earlier browser workflows worked roughly 60–70% of the time and reported 100% success in his recent XyFlow use. That is a user-reported estimate, not an instrumented comparison: there is no recorded denominator, fixed observation window, or evidence attributing the change to a single component. It captures the outcome that motivated the project: fewer interruptions and fewer tasks handed back unfinished.

Controlled tests establish specific recovery behaviors separately. XyFlow does not remove Windows authentication or guarantee that Chrome will never request consent.

## One interview example

A click navigated successfully, but the subsequent read used an expired snapshot. Reporting the whole operation as a failed click invited duplicate input. The correction separated input acknowledgment from destination observation, retried bounded reads without replaying the click, and preserved the original receipt when the outcome remained uncertain.

That example connects a user complaint to state modeling, debugging, test design, and a specific API contract. The [development journal](DEVELOPMENT-STORY.md) follows the other iterations.

## Evidence

The private 0.4.0 release recorded 615 passing Python tests and 43 native fixture tests. Controlled endurance testing included multiple clients, owned-helper crashes, and 48 fixture submissions observed exactly once. Public-release validation is separately recorded in [VALIDATION.md](../VALIDATION.md). Test counts alone do not establish production reliability; the tests' conditions and limits matter.

## Concise application description

> Created XyFlow Browser to address a recurring failure in my AI-assisted work: agents would hit browser popups, URL-verification errors, or timeouts and return with the task unfinished. I defined the requirements and directed AI-assisted implementation of a local Chrome controller with shared connections, fresh page observations, and structured recovery. Iterations driven by everyday failures made my browser workflows substantially more reliable and reduced the need to supervise retries or repair connections manually. Published the source, development history, and reproducible validation, including 645 Python tests and 43 native-wrapper tests on two fresh Windows environments.

## What this does and does not establish

This demonstrates applied AI-assisted development, system decomposition, workflow integration, failure analysis, testing, documentation, and iteration from user evidence. It is a personal local deployment, not an enterprise product adoption claim. It does not by itself establish independent programming tenure, a production SLA, cloud operations experience, or a universal desktop-control runtime.

## Review path

1. Read the [development story](DEVELOPMENT-STORY.md).
2. Inspect the [architecture](ARCHITECTURE.md) and a representative contract in the [tool catalog](../TOOL-CATALOG.md).
3. Run the [isolated demo](DEMO.md) and inspect [validation](../VALIDATION.md).
4. Explore the imported release history. Snapshot import timestamps are real import dates, with original release dates separately documented.
