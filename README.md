# XyFlow Browser

**Browser tools for AI agents that keep track of what actually happened.**

XyFlow is a local Windows MCP controller for agents sharing Chrome. It coordinates access to tabs, binds input to fresh page observations, records actions before dispatch, and helps recover from failures without blindly repeating a submission.

Created by **James Dye**, with AI-assisted implementation and review using OpenAI Codex. Built around Google's [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp); XyFlow supplies the coordination, action journal, identity checks, recovery logic, and feedback loop. It does not implement a browser engine.

[Download a release](https://github.com/Xyloth/xyflow-browser/releases/latest) · [Install](docs/INSTALL.md) · [Development story](docs/DEVELOPMENT-STORY.md) · [Architecture](docs/ARCHITECTURE.md) · [Demo](docs/DEMO.md) · [25-tool reference](TOOL-CATALOG.md)

![Actual isolated Chrome demo: one fixture submission, a blocked competing agent, and a suppressed duplicate request](docs/assets/reliability-demo.jpg)

*Captured from the reproducible local demo. The result cards reflect the controller's outcomes and the fixture server's submission count.*

## The problem that shaped the project

An agent clicks **Submit**. The page changes, but the observation times out. The agent reports failure. The user says to try again.

The important question is whether the first submission already happened.

XyFlow treats that uncertainty as state to preserve. A client keeps its original request ID, inspects the recorded action and the current page, and resolves the outcome before taking another consequential action. Similar checks protect against stale documents, reused tab numbers after reconnect, and two agents trying to change the same tab.

The project grew through real workflow reports: missing keyboard interactions, tabs that intentionally close, editors that changed document identity, delayed reads that triggered unnecessary reconnects, and older clients that could not discover newly installed capabilities. Each became a reproduction, a contract change, and a regression test. [Read the sequence of decisions and corrections.](docs/DEVELOPMENT-STORY.md)

## What it does

| Capability | Why it matters |
|---|---|
| **25 MCP tools** | Observe, navigate, click, fill, press keys, drag accessible elements, capture screenshots, inspect receipts, and coordinate recovery. |
| **One shared browser coordinator** | Each agent has its own identity; short tab leases coordinate cooperating clients. |
| **Fresh-document targeting** | Stable tab IDs, transport epochs, document checks, and observation tokens reject stale input. |
| **Durable action receipts** | Reusing a request ID reads the existing outcome rather than dispatching again. Uncertain outcomes require reconciliation. |
| **Bounded recovery** | Distinguish navigation races, slow reads, actual disconnects, pending consent, and unknown input outcomes. |
| **Compact observations** | Read a subtree or text match, paginate, and avoid returning duplicate full-page content. |
| **Shared improvement log** | Record normalized failures, workarounds, limitations, and ideas without copying page contents or credentials. |
| **Optional desktop recovery wrapper** | Coordinate observed click/key/scroll/drag actions when a supported host supplies its desktop runtime. |

```mermaid
flowchart LR
    A[AI clients / MCP] --> B[Per-client adapters]
    B --> C[Local Windows named pipe]
    C --> D[Shared Python coordinator]
    D <--> E[(SQLite action journal)]
    D --> F[Chrome DevTools MCP]
    F --> G[Chrome]
    D --> H[Recovery and feedback]
```

The controller, diagnostics, and recovery checks are deterministic local code. They make **no model API calls**. The AI client using these tools still incurs its normal model usage.

## Run it

This is a **Windows developer tool**. The browser core needs Python, Node.js, Chrome, and an MCP-capable client. Download and extract the release, open PowerShell in its directory, and run:

```powershell
.\Install.ps1
.\Test-Installation.ps1 -Json
```

Setup installs project dependencies and prepares local configuration. Browser enrollment, client registration, connection, and optional startup are separate steps in the [installation guide](docs/INSTALL.md). It does not silently connect to your browser or grant persistent access.

The optional native helper requires a host-provided supported `@oai/sky` runtime. That runtime is **not bundled or installed by XyFlow**. The browser core does not depend on it. See [desktop integration](desktop/USAGE.md).

## Evidence, with its scope intact

The public 0.4.1 release passed **645 Python tests with zero skips**, including disposable real-Chrome fixtures, and **43 native-wrapper fixture tests**. Its dependencies were installed into a separate environment, and the reproducible browser demo verified lease conflict and duplicate-request suppression. [Read the public validation evidence.](VALIDATION.md)

Earlier private 0.4.0 records include a controlled endurance exercise with two clients, three owned-helper crashes, and 48 fixture submissions observed exactly once. Those historical results remain distinct from the new public tests. Neither establishes an uptime guarantee or universal exactly-once website behavior.

Preserved releases were imported into Git as **retrospective, sanitized snapshots**, with original archive hashes and dates in [snapshot provenance](docs/history/snapshot-provenance.json). Git import dates are not backdated development dates.

## Boundaries

- Existing-profile Chrome consent can recur after connection replacement.
- A recorded input acknowledgment does not prove that a form, payment, or other business operation completed.
- Leases coordinate XyFlow clients; they cannot fence a person or unrelated automation changing the page.
- The desktop wrapper cannot currently prove native-input settlement after its issuing runtime disappears.
- Windows sign-in, PC power recovery, MFA, password-vault operations, and security-control bypasses are outside this controller.
- Native runtime access is optional and host-dependent. Live uploads require explicitly enrolled file roots.
- This is a personal project with local deployment experience, not a claim of enterprise adoption or a service-level agreement.

See [security and supported boundaries](SECURITY.md), [the tool catalog](TOOL-CATALOG.md), and [contribution guidance](CONTRIBUTING.md).

## For reviewers

Start with the [project brief](docs/PORTFOLIO.md), then follow one failure from the [development story](docs/DEVELOPMENT-STORY.md) into its implementation and tests. The central engineering question is simple: **what evidence makes the next action justified?**

Original project code is available under the [MIT License](LICENSE). Upstream components remain under their own licenses; see [third-party notices](THIRD-PARTY-NOTICES.md).
