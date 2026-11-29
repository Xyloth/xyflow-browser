# Project brief — XyFlow Browser

**Creator and project owner:** James Dye  
**Project:** Local browser automation and recovery for AI agents  
**Implementation:** Python, JavaScript/Node.js, SQLite, Windows named pipes, MCP, Chrome DevTools MCP  
**Development:** AI-assisted implementation and review using OpenAI Codex

## The operating problem

Agents performing ordinary browser work would stop after recoverable failures: stale observations, document changes, missing interactions, delayed reads, or connection prompts. Asking them to try again could recover some tasks, but blindly repeating a submission could duplicate work. Multiple agents sharing one browser made ownership and identity equally important.

## The contribution

James defined the workflow requirements, brought failures from actual use, set acceptance expectations, and directed successive releases. XyFlow grew into a shared MCP controller with 25 tools, per-client identities, tab leases, fresh-document checks, durable action receipts, bounded recovery, and a shared improvement backlog.

The project uses an existing Chrome backend. Its contribution is the coordination and evidence layer around that backend: track what was requested, whether input was dispatched, which page/document was involved, and what must be checked before continuing.

## One interview example

A click navigated successfully, but the subsequent read used an expired snapshot. Reporting the whole operation as a failed click invited duplicate input. The correction separated input acknowledgment from destination observation, retried bounded reads without replaying the click, and preserved the original receipt when the outcome remained uncertain.

That example connects a user complaint to state modeling, debugging, test design, and a specific API contract. The [development journal](DEVELOPMENT-STORY.md) follows the other iterations.

## Evidence

The private 0.4.0 release recorded 615 passing Python tests and 43 native fixture tests. Controlled endurance testing included multiple clients, owned-helper crashes, and 48 fixture submissions observed exactly once. Public-release validation is separately recorded in [VALIDATION.md](../VALIDATION.md). Test counts alone do not establish production reliability; the tests' conditions and limits matter.

## Concise application description

> Defined requirements and directed AI-assisted development of XyFlow Browser, a locally deployed MCP controller for multiple AI clients sharing Chrome. Built coordinated tab access, document-identity checks, durable action receipts, and bounded recovery to handle stale pages and uncertain actions without blindly repeating submissions. Drove iterative improvements from real workflow failures and documented regression, browser, and release-validation evidence.

## What this does and does not establish

This demonstrates applied AI-assisted development, system decomposition, workflow integration, failure analysis, testing, documentation, and iteration from user evidence. It is a personal local deployment, not an enterprise product adoption claim. It does not by itself establish independent programming tenure, a production SLA, cloud operations experience, or a universal desktop-control runtime.

## Review path

1. Read the [development story](DEVELOPMENT-STORY.md).
2. Inspect the [architecture](ARCHITECTURE.md) and a representative contract in the [tool catalog](../TOOL-CATALOG.md).
3. Run the [isolated demo](DEMO.md) and inspect [validation](../VALIDATION.md).
4. Explore the imported release history. Snapshot import timestamps are real import dates, with original release dates separately documented.
