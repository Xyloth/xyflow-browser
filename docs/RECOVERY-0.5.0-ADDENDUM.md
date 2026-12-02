# 0.5.0 operator-guide clarification

The tagged 0.5.0 runtime already supports explicit recovery when an exact owned helper has exited but expired pure-read records remain. The initial source archive's generic pending-read wording omitted this documented exception. No runtime behavior changed in this clarification.

Normally, pending reads require non-starting status only. For the already-exited-helper case, fresh status must report both `read_recovery.state="fatal"` and `dead_helper_read_retirement_eligible=true`. Obtain a fresh recovery plan. Only if it selects `browser_repair_connection`, call that tool with the current epoch and a durable repair request ID.

The backend revalidates the complete eligible expired pure-read set, exact helper exit, reader drain and late terminal stops before replacement. Active leases, pause and access/authentication/consent stops still apply. The original uncertain action receipts are preserved. Do not use this exception for ordinary pending reads/input, infer settlement from elapsed time, or replace it with a blind reconnect.

The existing `browser_reconnect(retire_stalled_read=true, ...)` contract for a stalled live helper remains a separate, stricter path.

Current operator references:

- https://github.com/Xyloth/xyflow-browser/blob/main/UPDATES.md
- https://github.com/Xyloth/xyflow-browser/blob/main/TOOL-CATALOG.md

The 0.5.0 source ZIP and its manifest remain immutable at the tested release commit. This addendum accompanies that archive and is incorporated into the current repository and installed operator guides.
