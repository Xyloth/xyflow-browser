# Browser Control Workstation

Build a local browser controller for explicitly authorized ordinary web workflows. This is not an escape hatch from an enforced access denial, protected Windows authentication, or browser/OS security controls. Do not modify existing browser profiles, cookies, credentials, Windows settings, Codex configuration, or persistent installations without the specific live enrollment step. Do not close the user's Chrome, Codex, or Windows session.

Use Chrome DevTools MCP 1.13.0 as the browser backend. Tests may launch an isolated owned headless Chrome profile and local fixture pages only. Retain original desktop-control-diagnostics unchanged. No external deployment or model API calls.

Python package: browser_workstation. Durable shared coordination: SQLite, WAL/FULL. Local IPC: per-user Windows named pipe with explicit current-user-only DACL; no TCP listener in the production control path. Each MCP adapter connects to one shared broker. Fresh identities and fencing tokens must prevent stale clients from acting after reconnect. Ambiguous mutations must never be replayed automatically. Explicit denials are terminal for that operation.

Each agent owns only assigned files. Test evidence must distinguish fake/simulated backend tests, real isolated Chrome, and live enrolled user-profile validation. Never label simulated tests as live acceptance. Keep passwords/typed values, cookies, tokens, and full URLs out of durable logs. Preserve the user's work.
