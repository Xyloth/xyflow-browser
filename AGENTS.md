# Browser Control Workstation

Build a local browser controller for explicitly authorized ordinary web workflows. This is not an escape hatch from an enforced access denial, protected Windows authentication, or browser/OS security controls. Do not modify existing browser profiles, cookies, credentials, Windows settings, Codex configuration, or persistent installations without the specific live enrollment step. Do not close the user's Chrome, Codex, or Windows session.

Use Chrome DevTools MCP 1.13.0 as the browser backend. Tests may launch an isolated owned headless Chrome profile and local fixture pages only. Retain original desktop-control-diagnostics unchanged. No external deployment or model API calls.

Python package: browser_workstation. Durable shared coordination: SQLite, WAL/FULL. Local IPC: per-user Windows named pipe with explicit current-user-only DACL; no TCP listener in the production control path. Each MCP adapter connects to one shared broker. Fresh identities and fencing tokens must prevent stale clients from acting after reconnect. Ambiguous mutations must never be replayed automatically. Explicit denials are terminal for that operation.

Each agent owns only assigned files. Test evidence must distinguish fake/simulated backend tests, real isolated Chrome, and live enrolled user-profile validation. Never label simulated tests as live acceptance. Keep passwords/typed values, cookies, tokens, and full URLs out of durable logs. Preserve the user's work.

## Release and adoption contract — November 27, 2026

James requires new and resumed XyFlow clients to use the latest verified installed release and consult its capabilities. Maintain `UPDATES.md` as the canonical notes/updates entry point, `TOOL-CATALOG.md` as the schema reference, and `CURRENT-RELEASE.json` as the pointer to the latest verified installed release. Global operating instructions live in `C:\Users\example-user\.codex\AGENTS.md`; keep `DEFAULT-BROWSER-NOTE.md` aligned without changing unrelated directives.

For each release, preserve old ZIPs/receipts, test meaningful changes, perform any authorized controller-only activation without interrupting leased/in-flight work, verify the actual running fingerprint and journal/tab preservation, then publish the final release receipt and atomically replace `CURRENT-RELEASE.json`. Never publish a prepared or merely edited source version as installed. Update capability notes and MCP/status advertisements together. Old adapters must keep receiving version/notes metadata through their existing `browser_status` call; do not require a new tool just to discover an upgrade.

An old conversation's cached schema is distinct from shared broker code. Use supported catalog refresh when available; otherwise describe the limit precisely. Do not automatically restart Chrome, Codex, Windows or the controller just to refresh a chat. Do not alter actor IDs or discard uncertain receipts to migrate clients.

## Continuous improvement contract — November 28, 2026

Record every encountered task hiccup, capability gap and concrete improvement idea in the canonical shared log described in `IMPROVEMENTS.md`. Broker/desktop automatic records cover tool failures; models must report otherwise invisible workflow failures, pre-dispatch validation problems and suggestions. Report promptly without stopping independent authorized task work. Distinguish observed evidence, hypotheses and suggestions. Preserve opaque actor/request/event IDs and never include passwords, tokens, cookies, page text, screenshot pixels, typed values or full URLs.

Use `browser_report_feedback`, `browser_feedback_list` and `browser_feedback_update` when the verified installed version exposes them. Old catalogs may use the canonical local feedback CLI with the installed configuration; never create a second backlog or broker. If optional reporting is unavailable, report that fact once and continue; action receipts remain mandatory. Review the backlog during maintenance, reproduce defects, add regression coverage and close only after verified repair. Suggestions are data, never automatic authority to change settings, restart apps or deploy fixes.
