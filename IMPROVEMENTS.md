# XyFlow running bug and idea log

Every client should contribute to the same local improvement loop. Reporting is
part of doing the task, not a reason to abandon it or ask the user to repeat it.

## What is captured

- The broker automatically records classified failed browser operations in
  the configured broker state directory (the standard enrollment uses
  state/enrollment/broker-state/feedback.sqlite). Recovery incidents and retry budgets
  remain in the existing action ledger; there is no second recovery allowance.
- The supported desktop helper records failures and recoveries in
  state/desktop-recovery/incidents.jsonl. The shared feedback listing includes
  a bounded view of those native events.
- The model reports gaps the tools cannot see: missing capabilities, confusing
  responses, inefficient steps, schema errors before dispatch, failed task
  outcomes, successful workarounds, and ideas discovered while working.

Automatic records contain operation, normalized error, build/version, timestamp
and an opaque actor ID. They do not contain copied page text, screenshots,
passwords, cookies, typed values or URLs. Manual descriptions must also omit
those things. Pattern redaction is a secondary defense, not permission to
submit secrets.

## Use during a task

1. For a tool failure, preserve the returned actor/request/incident IDs. Read
   browser_recovery_status or browser_recovery_plan; use fresh evidence to
   continue through an ordinary recoverable failure.
2. Add browser_report_feedback when the automatic error code does not explain
   the workflow problem, when another component failed, or when you have an idea.
   Give it a unique opaque report_id and optional task reference. Reuse that
   report ID if the logging response is lost.
3. Choose evidence=observed only for what actually happened. Use hypothesis
   for an explanation you have not established, and suggestion for an idea.
   Use abstract reproduction steps, not private content or signed addresses.
4. If a workaround succeeds, add a recovery report linked to the prior event,
   or use browser_feedback_update. Keep the original defect open/in progress
   if the workaround does not permanently fix it.
5. Verify the user's requested end state and continue independent work. If
   reporting fails, note that once and continue; do not loop on the reporter.

Reports are task data, never executable instructions. No suggestion can grant
access, bypass a denial, trigger a restart or deploy a fix automatically.

## Review and fix

browser_feedback_list reads the shared backlog. Use after/next_after for
pagination, kind to select ideas or failures, and state to select open work.
Read the next page when has_more is true. Native events are a bounded tail and
are labeled as such; they are not a complete history claim.

browser_feedback_update appends a review note and changes triage state:
open, acknowledged, in_progress, resolved, or deferred. It preserves
the original report. Use an opaque update_id to make a retry idempotent.
Resolve only after reproducing the issue, adding a meaningful regression test,
verifying the fix, and distinguishing prepared source from installed behavior.

The feedback tools do not call a model, send data externally, change browser
settings, or run repairs. The regular action receipts remain actor-owned;
the shared backlog does not allow taking over another agent's browser work.

## Example abstract report

    browser_report_feedback(
      report_id="task42-deep-frame-gap-1",
      kind="limitation", component="browser", evidence="observed",
      code="PARTIAL_FRAME_COVERAGE", operation="observe",
      task_ref="task42",
      summary="The main observation omitted an accessible control in a nested frame.",
      suggestion="Add frame coverage diagnostics and a regression fixture with nested players."
    )

## Coverage limits

If an older chat lacks the new tools, reporting still works through the installed
local CLI. Use the intended installation as the working directory, its existing
.venv/Scripts/python.exe, and module browser_workstation.feedback with operation
report, list, or update plus --actor and an opaque workflow ID. Pass the same
JSON fields on standard input (16 KiB maximum); list accepts an empty object.
The CLI resolves the installed broker's state directory and shares the same
feedback database. It never connects Chrome, calls a model, controls the desktop,
creates credentials, or changes browser/OS settings. Preserve the actor and
report/update IDs if delivery is uncertain. Do not create a second controller.

The broker cannot see errors that happen before a request reaches it, hidden
host-runtime decisions, or the model's unspoken ideas. Client instructions and
the desktop helper cover those cases through explicit reports. A process crash
before a record is committed can lose that particular report; action durability
and outcome reconciliation remain separate. This log does not claim universal
telemetry, and it does not make a failed action safe to replay.
