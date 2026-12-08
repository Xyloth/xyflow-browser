# XyFlow Browser contributor instructions

XyFlow carries out authorized browser work. The calling assistant applies its instructions when choosing the action. Report a refusal from Chrome, the destination, or the host for the action that returned it. Continue unrelated authorized work. An unexplained error or an old incident is evidence to inspect. It does not become new permission policy or block a new session. Use Chrome's normal Allow flow when Chrome requests it. Preserve the original result of any input whose outcome is still unknown.

Read `README.md`, `UPDATES.md`, and `TOOL-CATALOG.md` before changing behavior. This repository is the public source distribution. Private installations, state, browser profiles, and other checkouts are not test targets.

## Preserve the operating contracts

- Use the pinned Chrome DevTools MCP backend; preserve identity, ownership, observation, lease, epoch, and receipt checks.
- A timeout does not establish cancellation. Never replay an uncertain mutation automatically or erase its record to permit another request.
- Ordinary observation/transport failures differ from access denials and user stops. Do not route around explicit denials.
- Do not connect an existing Chrome profile, register an MCP client, add startup tasks, or change settings without authorization for that specific installation action.
- Never terminate the user's Chrome, client application, or Windows session as an incidental test or catalog-refresh step.

## Test and report accurately

Use deterministic fixtures and owned isolated Chrome for tests. Label synthetic, isolated-browser, native-fixture, and actual host-runtime evidence separately. Do not call a prepared source tree an installed connection. Public source verification is not proof of live Chrome consent.

For relevant checks use `scripts/run_validation.py`, `scripts/run_native_validation.py`, and the documented opt-in owned-Chrome runner. Keep generated test results and dependencies out of commits. Review the original failure and add a regression that reaches that branch.

## Documentation and release

Keep schema, tool catalog, capability notes, version, and validation scope consistent. Historical source imports are retrospective sanitized snapshots with real import dates; do not fabricate original commits or backdate new work.

Before publishing, scan current files and every new Git commit for private state, credentials, personal paths, session data, and private evidence. Original upstream dependencies retain their own licenses. Never bundle a host-provided native runtime as if it were XyFlow code.

## Continuous improvement

Use the shared local backlog described in `IMPROVEMENTS.md` for observed tool failures, limitations, workarounds, and suggestions. Distinguish observations from hypotheses. Do not store page contents, credentials, cookies, typed values, screenshots, window titles, or full URLs in feedback. A workaround does not prove a permanent repair; a suggestion does not authorize deployment.
