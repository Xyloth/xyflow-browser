# Architecture

XyFlow is designed to keep AI browser tasks moving when page observations, connection state, or tool responses fail. It coordinates a Chrome DevTools MCP backend and preserves identity, ownership, and action evidence so independent clients can recover without repeatedly handing troubleshooting back to the user.

```mermaid
flowchart TB
    subgraph Clients[Independent MCP clients]
        A[Agent A adapter and actor ID]
        B[Agent B adapter and actor ID]
    end
    A --> P[Current-user Windows named pipe]
    B --> P
    P --> C[Shared Python pool supervisor]
    C <--> J[(SQLite affinity and request routing)]
    C --> W1[Independent worker A]
    C --> W2[Independent worker B]
    W1 <--> A1[(Original action journal A)]
    W2 <--> A2[(Original action journal B)]
    W1 --> I[Observation and document identity checks]
    W2 --> I
    C --> L[Shared stable-target leases and uncertainty]
    C --> R[Typed bounded recovery planner]
    C --> F[(Sanitized feedback store)]
    I --> D[Pinned Chrome DevTools MCP helpers]
    D --> CH[Chrome]
    R -. advisory fallback .-> N[Optional desktop wrapper]
    N --> H[Host-supplied supported native runtime]
    N --> NF[(Desktop lease and receipts)]
```

## A mutation through the system

1. **Identify.** List pages and bind the stable browser target. Numeric page IDs are scoped to a connection epoch.
2. **Observe.** Read fresh evidence. Its token binds the actor, page, document, and observation. An optional control UID must appear in that observation.
3. **Acquire.** Obtain the tab's short exclusive lease. This coordinates cooperating clients; it does not block human input.
4. **Validate and persist.** Present the actor, lease, observation, request ID, and action. Validate them and record intent before dispatch.
5. **Dispatch once.** Send input through the pinned backend. Duplicate requests return receipts. Unknown prior input fences its affected target until reconciled; it is not silently replayed on a replacement worker.
6. **Observe the result.** Separate acknowledgment from post-action observation. Navigation or closure can invalidate an observation without making input fail.
7. **Reconcile.** Record an outcome supported by fresh evidence. Complete the task only when its actual result is observed.

```mermaid
sequenceDiagram
    participant AI as MCP client
    participant X as Coordinator
    participant DB as Action journal
    participant C as Chrome backend
    AI->>X: Observe and acquire lease
    X-->>AI: Observation token, identity, lease
    AI->>X: Mutate(request ID, token, lease)
    X->>DB: Persist intent and dispatch state
    X->>C: Send input once
    C-->>X: Acknowledgment or uncertain response
    X->>DB: Preserve evidence
    X-->>AI: Receipt and available destination state
    AI->>X: Inspect receipt and fresh result
    Note over AI,C: Timeout never authorizes blind replay
```

## Why the identities are separate

| Identity | What it prevents |
|---|---|
| Actor/client ID | One client treating another's action as its own |
| Stable tab target | A reused numeric page ID selecting a different tab |
| Transport epoch | Old handles and leases being reused after reconnect |
| Frame/document/context evidence | Reloaded or replaced documents accepting stale input |
| Observation token and optional UID | Guessing a control not observed by that actor |
| Lease token | Cooperating clients mutating the same tab simultaneously |
| Request ID | Redispatch because an acknowledgment disappeared |

## Storage and transport

The production Windows transport is a local named pipe with a current-user DACL and remote-client rejection. The core does not expose a production TCP service. Isolated Chrome tests use their own loopback endpoint and disposable profile.

SQLite transactions and WAL/FULL durability preserve actions and shared state. Feedback differs from action durability: failure to log an idea need not stop unrelated work, but failure to persist an action receipt must prevent unsafe dispatch.

## Recovery is state classification

A stale page needs fresh observation. A pending read needs its handler tracked. A disconnected transport may need a reconciled reconnect. An unknown mutation needs outcome evidence.

The planner returns advice and bounds; it does not execute retries or create another independent recovery allowance. Late responses and unknown input protect the affected operation. A confirmed connector refusal can affect connection creation. A page-level failure never changes the global connection gate.

Stalled-read retirement requires matching actor/incident/epoch/read evidence and backend proof that remaining work is eligible read-only work. Owned-helper exit is verified before replacement. The path does not restart Chrome or the client application.

## Optional native component

Version 0.5.0 adds a pool supervisor above the per-worker controllers. Actor affinity, request routing and global stable-target coordination remain shared; helper processes, document observations and controller locks are independent. Thus a blocked backend call need not hold every agent's controller lock. Historical receipts remain in their original journals, including the primary journal from an earlier single-worker installation. See [concurrent recovery](CONCURRENT-RECOVERY.md).

`desktop/recovery.mjs` receives an initialized supported runtime from its host. It adds observation tokens, cooperative coordination, receipts, bounded diagnostics, and screenshot coordinate binding. It does not distribute the runtime, implement another driver, or override permissions.

It cannot prove native input settled after the issuing runtime disappears. That state remains `UNPROVEN_NATIVE_SETTLEMENT`; deleting its receipt is not recovery.

## Source map

| Area | Main files |
|---|---|
| MCP tools | `browser_workstation/mcp_server.py`, `run_mcp.py` |
| Coordinator and action contracts | `browser_workstation/core.py`, `broker.py` |
| Worker pool, affinity and shared target coordination | `browser_workstation/pool.py` |
| Browser connection and identity | `browser_workstation/backend.py`, `backend-entry.mjs` |
| Windows transport | `browser_workstation/ipc.py` |
| Release identity | `browser_workstation/build_info.py` |
| Recovery and feedback | `browser_workstation/recovery.py`, `feedback.py` |
| Native wrapper | `desktop/recovery.mjs` |
| Tests and pages | `tests/`, `fixtures/` |

See the [tool reference](../TOOL-CATALOG.md) and [validation record](../VALIDATION.md).
