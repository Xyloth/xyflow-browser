# XyFlow Browser — 16 tools

Product name: **XyFlow Browser**. Author: **James Dye**. Stable MCP server ID: `xyflow-browser`; tool namespace: `mcp__xyflow_browser`.

These are the custom controller's tools. Chrome and the pinned Chrome DevTools MCP backend remain upstream dependencies.

| Tool | Purpose |
| --- | --- |
| `browser_status` | Check connection, active leases, unresolved actions and running source identity. Does not start a new Chrome connection. |
| `browser_list_pages` | List tabs visible to this controller. |
| `browser_observe` | Read a fresh bounded page snapshot and stable identity; obtain an observation token. |
| `browser_open_page` | Open an authorized HTTP(S) page with a durable action receipt. |
| `browser_navigate` | Navigate a tab after validating its lease and fresh observation. |
| `browser_click` | Click one exact, uniquely matched role/name element. |
| `browser_fill` | Fill an authorized web field; typed values are not written to the broker journal. Saved-password workflows are currently paused by James. |
| `browser_upload` | Select an explicitly authorized local file from an enrolled file root. No live file roots are currently enrolled. |
| `browser_screenshot` | Capture a browser page, not the Windows desktop. |
| `browser_acquire` | Obtain an exclusive, time-limited lease for changing a tab. |
| `browser_release` | Release this actor's exact lease. |
| `browser_receipt` | Retrieve the recorded result of this actor's request without repeating it. |
| `browser_reconcile` | Resolve an uncertain action after independently observing the destination. Never replays the action. |
| `browser_pause` | Block new controller mutations while permitting reads. Does not cancel input already sent. |
| `browser_resume` | Resume controller mutations after an authorized pause. |
| `browser_reconnect` | Replace the controller's browser transport and invalidate stale IDs/tokens/leases. Can trigger Chrome's normal existing-profile Allow dialog; not routine per-task initialization. |

Global operating instructions: `C:\Users\example-user\.codex\AGENTS.md`, section **XyFlow Browser default**. The project copy is `DEFAULT-BROWSER-NOTE.md`.

Suggested independent-instance check: discover the XyFlow Browser tools, call status and list pages, then observe an explicitly chosen ordinary tab. Confirm its actual URL/title, report the connection state and actor ID, and leave existing tabs and saved-password controls untouched. A full controlled test is `tests/integration_enrolled_browser.py --approved-live-profile`; it creates its own local fixture tab and verifies actual submission counts while preserving the existing HTTP tab URL inventory.
