# XyFlow recovery and continuous improvement

Current scope rule (0.5.3). The shared connection gate takes evidence from the Chrome connection lifecycle. Operation denials and late page results remain attached to the operation. An old record cannot supply a current block.

The recovery design introduced in 0.4.0 targets an observed failure chain: a slow browser read
was treated as a broken connection, replacement required Chrome consent, and the
desktop runtime could not observe the consent surface. It also gives every client
a shared, durable place to report limitations and ideas. It does not make an
unreachable or powered-off PC reachable.

## Architecture

The 0.5.0 extension adds independent connection workers and separates restoring observations from resolving prior input. Its production case, bounded allocation policy, ownership checks and verification contract are described in [concurrent-session recovery](docs/CONCURRENT-RECOVERY.md). The following slow-read procedure remains applicable to each worker.

```mermaid
flowchart TD
  A[Authorized task and verified outcome] --> B[Current XyFlow adapter]
  B --> C[One shared broker and action ledger]
  C --> D[Typed recovery planner and bounded retry budget]
  D --> E[Existing Chrome transport]
  E --> F[Fresh page and document evidence]
  D --> G[Supported desktop recovery helper]
  G --> H[Fresh window and screenshot evidence]
  C --> I[Durable incident and improvement log]
  G --> I
  I --> J[Reviewed fixes and regression tests]
  J --> B
```

The model chooses the task and interprets evidence. Local deterministic code
handles timeouts, request ownership, receipt lookup, retry limits, leases,
classification and logging without a model call for each heartbeat or retry.

## State and action rules

| Observed state | Permitted next step | Input replay |
|---|---|---|
| Read completed | Inspect fresh destination and verify task outcome | None |
| Observation became stale | Discard observation; bounded fresh read | Never inferred |
| Pure read deadline; handler still running | Retain transport; wait for its exact reply within bounds | None; do not overlap queued page input |
| Transport actually closed or protocol invalid | Inspect leases and unknown receipts; explicit supported reconnect | None |
| Chrome consent pending | One pending connection; inspect reachable native dialog | Only the observed, authorized consent action |
| Input response unknown | Preserve original request ID and actor; inspect receipt and destination | Never automatic |
| Runtime/access/policy stop | Preserve evidence and state; continue independent permitted work if allowed | No alternate control path around the stop |
| Work cannot progress after different supported recovery attempts | Log precise remaining blocker and next actionable step | No endless loop |

The optional native helper requires a supported computer-use runtime supplied by its host; XyFlow does not distribute that runtime. It does not
implement an alternative input driver, suppress consent, expose passwords, or
interpret a window title as proof of its URL. Native observation and input remain
separate: inspect the screenshot, then supply the matching observation token and
one intended action. A shared desktop lease and pending-action fence prevent two
cooperating wrapper clients from moving the same mouse at once. Physical input
and clients using other control paths do not participate in that lease.

## Continuous improvement

Browser failures and native recovery events are recorded locally without page
contents, credentials, screenshot pixels, typed values, cookies or URLs. Models
also report capability gaps, otherwise invisible workflow failures, and ideas.
Observed evidence and hypotheses are separate fields. Workaround success is a
resolution event, not proof the underlying defect is fixed.

Reporting must not obstruct the original task: record promptly and continue
authorized recovery. A logging failure is surfaced once; it does not turn an
ordinary task into an endless logging retry. Action receipt durability remains
mandatory for mutations. Suggestions never execute changes automatically.

The improvement loop is: observed failure → sanitized report → reproduction →
regression test → reviewed fix → isolated acceptance → installed version receipt.
Duplicate reports remain attributable without duplicating browser actions.

## Verification contract

Tests distinguish synthetic state-machine/fault tests, real isolated Chrome,
read-only checks of the user's existing controller, and actual native desktop
validation. No simulation counts as a successful user-profile consent action.
No browser acknowledgment alone counts as a task submission or completion.

An authorized activation must preserve the live journal, other actors' unresolved receipts,
active leases, user tabs, Chrome and the AI client. Prepared source is not a live
connection. Public 0.4.1 metadata describes a verified source release; historical
private-install records describe their prior connection validation. Source fingerprints
and current connection state must be checked independently. Static metadata cannot
prove that another user's Chrome is connected, and hashes are not digital signatures.
