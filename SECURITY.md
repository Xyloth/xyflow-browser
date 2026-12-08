# Security and operating boundaries

XyFlow carries out authorized browser work. The calling assistant applies its instructions when choosing the action. Report a refusal from Chrome, the destination, or the host for the action that returned it. Continue unrelated authorized work. An unexplained error or an old incident is evidence to inspect. It does not become new permission policy or block a new session. Use Chrome's normal Allow flow when Chrome requests it. Preserve the original result of any input whose outcome is still unknown.

XyFlow is a local controller for authorized ordinary browser workflows. Its coordination checks help prevent stale or conflicting actions; they do not grant permission to access a website or override a browser, operating system, or host-runtime decision.

## Design boundaries

- The production control path uses a current-user Windows named pipe with remote-client rejection, not a public TCP listener.
- Browser enrollment records an explicitly selected website scope. Separate owner upload settings select chosen-local-file access, enrolled-folder restrictions, or disabled mode. Chosen-file access grants the pinned backend the exact canonical file for that upload; it does not enable unrestricted filesystem access or bypass destination checks.
- Chrome may require its normal consent prompt when its connection is replaced.
- The exposed browser tools do not offer generic page JavaScript execution, shell execution, cookie export, or password-vault operations.
- The optional native wrapper receives its runtime from the host and preserves that runtime's access and policy stops.
- Leases coordinate participating clients only. A human or unrelated automation can still change a page.

Treat source-release hashes as integrity checks, not signatures or independent attestations. A matching packaged source record does not prove a current browser connection or a secure host.

## Protect local state

Runtime state and enrollment configuration stay local and are excluded from the public source distribution. Action receipts use opaque identifiers and omit typed values. Feedback excludes page content, full URLs, screenshots, window titles, cookies, and credentials. Pattern redaction is a secondary defense, not permission to submit sensitive content.

Do not upload local state databases, raw tool traces, personal browser profiles, or private screenshots to issues. Keep your operating system, browser, dependencies, and AI host maintained according to their supported update processes.

## Unknown actions remain unknown

A timeout ends waiting; it does not prove input was cancelled. Inspect the original receipt and fresh evidence. Do not clear uncertain actions, delete their ledger, or change client identities to obtain another attempt.

The native helper currently cannot prove settlement after the issuing runtime disappears with an unsettled input. `UNPROVEN_NATIVE_SETTLEMENT` is a real limit, not a timer-based recovery condition.

## Reporting

For a suspected vulnerability, use GitHub private vulnerability reporting if it is enabled for this repository. Otherwise open a minimal issue requesting a private reporting channel without exploit details or sensitive data. Ordinary functional bugs can use a sanitized public issue with an isolated reproduction.

There is no promised response-time SLA. This is a personal project and the maintainer may need additional evidence to reproduce a report.
