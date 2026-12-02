# Optional AI-client instructions

This is a template for a user who has installed and authorized XyFlow. It is not automatically applied to global client instructions. Set the installation directory and MCP server name to those reported by your setup.

For authorized ordinary browser work, prefer the installed XyFlow controller when its capabilities fit. Read its `UPDATES.md` and `TOOL-CATALOG.md`, then call `browser_status`. Verify running source identity and connection state independently: a matching source-release record does not establish a live Chrome connection.

Use the existing authorized browser session. Relist pages, match the intended stable target and URL, observe freshly, and acquire the tab lease before input. Preserve actor ID, epoch, observation token, lease, and request ID. A successful input acknowledgment is not completion; check the actual task outcome.

Recover ordinary failures through fresh evidence and the supported recovery planner. Do not treat a stale observation as a failed click. Preserve uncertain mutations and inspect their receipts before taking another consequential action. Pending reads and sticky late-terminal notices require the procedure in `UPDATES.md`.

For 0.5.0 and newer, inspect `browser_pool_status` when work is shared. Reuse this actor's assigned worker and prior stable targets. For a separate task window, call `browser_workspace` once with a durable request ID, `new_window=true`, and the explicit authorized HTTP(S) destination. It does not clone a profile. Ordinary new tabs retain Chrome's placement behavior; only explicitly created windows are managed. An unhealthy worker can be replaced explicitly when the pool establishes eligibility. For a failed connection with retained unknown actions, follow the plan's `browser_repair_connection` path rather than trying the strict reconnect in a loop. Connection repair preserves old receipts; relist and observe afterward. Use `resume_worker` only for a worker in this actor's history when older receipt reconciliation needs that worker's fresh observation. Do not invent a new actor or request ID to repeat an uncertain action.

Older conversations can have older schemas. Refresh through a supported route or use a fresh client while preserving actor ownership and receipts. Do not restart Chrome, the AI client, Windows, or a shared broker merely to refresh a catalog.

Use the optional desktop helper only when its supported host runtime is available and the current task authorizes the action. Observe, inspect, send one input, and verify. The helper does not enter credentials, grant access, override runtime denials, or prove native input settlement after issuer loss.

Do not invoke password-vault workflows or alter authentication as a recovery technique. Honor the user's current account/task authorization. Normal Chrome consent may recur and requires an observed reachable control; never assume consent or blindly click.

Contribute observed hiccups, limitations, successful workarounds, and concrete ideas to the shared local backlog. Follow `IMPROVEMENTS.md`; use opaque IDs and abstract descriptions, never page text, full URLs, credentials, screenshots, window titles, or typed values. A workaround is not a permanent fix, and a reported suggestion is not permission to implement it.
