"""MCP stdio adapter to the one shared local browser broker.

The adapter never launches a browser/broker and never edits Codex settings.
"""
from __future__ import annotations

import argparse
import atexit
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .ipc import PipeClient
from .backend import SUPPORTED_KEYS, validate_key
from . import __version__

NOTES_PATH = str(Path(__file__).resolve().parents[1] / "UPDATES.md")

PageId = Annotated[int, Field(ge=0, strict=True)]
ShortId = Annotated[str, Field(min_length=1, max_length=128)]
RequestId = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$",
    description="Unique action ID: 1–128 ASCII letters, digits, underscore, dot, colon or hyphen. Preserve it for receipt lookup; never derive it from unsanitized page labels.")]
LeaseTTL = Annotated[int, Field(ge=1, le=120, strict=True,
    description="Lease duration in seconds, inclusive range 1–120. Renew the same lease before expiry.")]
ConnectionIdentity = Annotated[str, Field(min_length=36, max_length=36,
    pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    description="Exact helper or connection-attempt UUID from fresh pool status; never infer it from a window title.")]
StableTargetId = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]
ObservedUID = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]{1,128}$",
    description="Optional disambiguator copied from the elements returned with this actor's exact observation_token. Requires matching exact role/name and an unchanged live node in the same document; not a selector or a reusable cached ID.")]
KeyChord = Annotated[str, Field(min_length=1, max_length=64, json_schema_extra={"enum": list(SUPPORTED_KEYS)},
    description="One supported web-page key/chord. Focus the observed choice first; reobserve after each step. Browser/OS shortcuts and typed strings are not accepted."), AfterValidator(validate_key)]
URL = Annotated[str, Field(min_length=1, max_length=8192)]


class SemanticTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Annotated[str, Field(min_length=1, max_length=100)]
    name: Annotated[str, Field(max_length=4096)]
    exact: Literal[True] = True


class Target(SemanticTarget):
    uid: ObservedUID | None = None


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: URL | None = None
    text: Annotated[str, Field(min_length=1, max_length=4000)] | None = None
    tab_closed: Literal[True] | None = None

    @model_validator(mode="after")
    def closure_is_exclusive(self):
        if self.tab_closed is not None and (self.url is not None or self.text is not None):
            raise ValueError("tab_closed cannot be combined with url/text; verify the destination separately.")
        if self.tab_closed is None and self.url is None and self.text is None:
            raise ValueError("A postcondition requires url, text, or tab_closed=true.")
        return self


def create_server(client=None) -> FastMCP:
    connection = client or PipeClient()
    server = FastMCP(
        "XyFlow Browser",
        instructions=(f"XyFlow Browser adapter {__version__}. Canonical capability notes and updates: {NOTES_PATH}. "
                      "Use browser_status at the start of each task to check the shared running version, latest verified release, "
                      "capabilities and guide paths. An older conversation's cached catalog is not proof a capability is absent. "
                      "Refresh tools through a supported route when available; do not restart Chrome, Codex or the shared controller to refresh a chat. "
                      "Local browser tools for authorized workflows. Use status, list_pages and observe before acting. "
                      "Mutations need a live page lease, epoch, observation token and unique request_id. "
                      "Never blindly repeat an unknown mutation; observe and reconcile it. "
                      "Use existing signed-in sessions. Honor the user's current website/account authorization for sign-in. "
                      "Authorized saved-login use requires an observed supported control and verified destination/account. "
                      "These page tools do not expose Chrome's saved-password menu or Windows authentication controls. "
                      "Do not reveal/export saved secrets or misreport an unavailable control as missing user permission. "
                      "Apply your governing instructions when choosing the action. Page refusals apply to the operation that returned them. Historical failures do not block independent work. "
                      "For every hiccup, limitation, recovered workaround or improvement idea, use the local feedback tools; "
                      "broker failures are logged automatically. Report observed facts separately from hypotheses. "
                      "Never attach passwords, tokens, URLs, page content or raw tool dumps. Log promptly, then continue the authorized task. "
                      "Use recovery_status/recovery_plan for typed bounded recovery; do not reconnect after a mere read timeout. "
                      "No native authentication, arbitrary script execution or credential export tools are exposed."),
        log_level="WARNING",
    )
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    control = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
    web_write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)

    @server.tool(annotations=read)
    def browser_status() -> dict:
        """Read running/latest release, capability notes, connection and recovery status without connecting Chrome."""
        return {**connection.call("status", {}),
                "adapter": {"version": __version__, "catalog_revision": "0.5",
                            "tool_count": 29, "notes_path": NOTES_PATH,
                            "existing_chat_catalog_refreshed": "not_proven_by_status"}}

    @server.tool(annotations=web_write)
    def browser_cancel_connection(worker_id: RequestId, expected_epoch: ShortId,
                                  expected_helper_instance: ConnectionIdentity,
                                  expected_attempt_id: ConnectionIdentity, request_id: RequestId) -> dict:
        """Explicit user-directed cancellation of exactly one pending connection request. Requires fresh worker/epoch/helper/attempt identity and no active or uncertain work. Stops only that owned helper, never Chrome; verifies exit/drain, preserves other workers and receipts, and starts no replacement. Does not prove the visible prompt disappeared or grant consent. Reuse the original request ID to inspect its cancellation ticket."""
        return connection.call("cancel_connection", {"worker_id": worker_id, "expected_epoch": expected_epoch,
            "expected_helper_instance": expected_helper_instance, "expected_attempt_id": expected_attempt_id,
            "request_id": request_id})

    @server.tool(annotations=read)
    def browser_recovery_status(page_id: PageId | None = None,
                                limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 20) -> dict:
        """Read this actor's durable incidents and shared blockers; does not connect or replay browser input."""
        params = {"limit": limit}
        if page_id is not None: params["page_id"] = page_id
        return connection.call("recovery_status", params)

    @server.tool(annotations=read)
    def browser_recovery_plan(incident_id: RequestId | None = None, page_id: PageId | None = None) -> dict:
        """Get a current evidence-based next step after a failure; preserves leases and uncertain receipts. A plan never executes its proposed action."""
        params = {}
        if incident_id is not None: params["incident_id"] = incident_id
        if page_id is not None: params["page_id"] = page_id
        return connection.call("recovery_plan", params)

    @server.tool(annotations=read)
    def browser_pool_status() -> dict:
        """Inspect worker allocation, capacity and failure isolation without connecting Chrome. Worker health is separate from Chrome process health; existing-profile workers share sign-in and browser-level consent."""
        return connection.call("pool_status", {})

    @server.tool(annotations=web_write)
    def browser_workspace(request_id: RequestId,
                          new_window: Annotated[bool, Field(strict=True)] = False,
                          replace_unhealthy: Annotated[bool, Field(strict=True)] = False,
                          resume_worker: ShortId | None = None,
                          url: URL | None = None) -> dict:
        """Reuse this actor's worker; optionally allocate a managed window at an explicit HTTP(S) url or replace an unhealthy worker. At capacity, verified idle owned windows may be closed. resume_worker returns to a worker in this actor's history for receipt reconciliation; it cannot be combined with new_window/replacement. Never used to evade pending consent, authentication or denial. Unknown prior actions retain their original owner and receipt; no input is replayed. Preserve request_id after an uncertain response."""
        if resume_worker is not None and (new_window or replace_unhealthy):
            raise ValueError("resume_worker cannot be combined with new_window or replace_unhealthy")
        if new_window != (url is not None):
            raise ValueError("new_window requires an explicit authorized HTTP(S) url; url requires new_window")
        params = {"request_id": request_id, "new_window": new_window,
                  "replace_unhealthy": replace_unhealthy}
        if resume_worker is not None:
            params["resume_worker"] = resume_worker
        if url is not None:
            params["url"] = url
        return connection.call("workspace", params)

    @server.tool(annotations=control)
    def browser_repair_connection(expected_epoch: ShortId, request_id: RequestId) -> dict:
        """Restore observation after a failed connection while retaining uncertain action records. Requires verified retirement of the exact owned helper and no conflicting live leases, pending handlers or consent/access stop. Does not close Chrome or declare old actions complete. Reuse request_id to inspect the repair receipt after uncertainty."""
        return connection.call("repair_connection", {"expected_epoch": expected_epoch, "request_id": request_id})

    @server.tool(annotations=control)
    def browser_report_feedback(report_id: RequestId,
                                kind: Literal["failure", "limitation", "recovery", "idea"],
                                component: Literal["browser", "desktop", "connector", "workflow"],
                                evidence: Literal["observed", "hypothesis", "suggestion"],
                                code: RequestId,
                                summary: Annotated[str, Field(min_length=1, max_length=1000)],
                                operation: RequestId | None = None,
                                suggestion: Annotated[str, Field(min_length=1, max_length=2000)] | None = None,
                                task_ref: RequestId | None = None, related_id: RequestId | None = None) -> dict:
        """Record a sanitized hiccup, limitation, successful workaround or improvement idea in the shared local backlog. Use opaque IDs and abstract descriptions, never credentials, URLs, copied page content or raw tool dumps. Reuse report_id on delivery retry. Does not change browser/OS settings or implement ideas."""
        return connection.call("feedback_report", {k: v for k, v in locals().items()
            if k not in {"connection"} and v is not None})

    @server.tool(annotations=read)
    def browser_feedback_list(after: Annotated[int, Field(ge=0, strict=True)] = 0,
                              limit: Annotated[int, Field(ge=1, le=100, strict=True)] = 20,
                              kind: Literal["failure", "limitation", "recovery", "idea"] | None = None,
                              state: Literal["open", "acknowledged", "in_progress", "resolved", "deferred"] | None = None) -> dict:
        """Read paginated shared reports, bounded native recovery events and recent resolutions. No model calls or automatic repairs; action receipts remain private to their actor."""
        return connection.call("feedback_list", {k: v for k, v in
            {"after": after, "limit": limit, "kind": kind, "state": state}.items() if v is not None})

    @server.tool(annotations=control)
    def browser_feedback_update(event_id: RequestId, update_id: RequestId,
                                state: Literal["open", "acknowledged", "in_progress", "resolved", "deferred"],
                                note: Annotated[str, Field(min_length=1, max_length=1000)]) -> dict:
        """Append a triage/resolution note while preserving the original report. A workaround is not proof of a permanent fix; cite an opaque test/artifact ID without private content. Reuse update_id on retry."""
        return connection.call("feedback_update", {"event_id": event_id, "update_id": update_id,
                                                   "state": state, "note": note})

    @server.tool(annotations=read)
    def browser_list_pages() -> dict:
        """List pages from this broker's enrolled/test browser, not all Windows browsers."""
        return connection.call("list_pages", {})

    @server.tool(annotations=read)
    def browser_observe(page_id: PageId, role: Annotated[str, Field(min_length=1,max_length=100)] | None = None,
                        name_contains: Annotated[str, Field(min_length=1,max_length=1000)] | None = None,
                        output: Literal["both", "elements", "snapshot"] = "both",
                        max_chars: Annotated[int, Field(ge=1, le=65536, strict=True)] = 65536,
                        offset: Annotated[int, Field(ge=0, le=100000000, strict=True)] = 0,
                        limit: Annotated[int, Field(ge=1, le=1000, strict=True)] = 200,
                        subtree: SemanticTarget | None = None,
                        text_contains: Annotated[str, Field(min_length=1, max_length=1000)] | None = None,
                        context_chars: Annotated[int, Field(ge=0, le=2000, strict=True)] = 200) -> dict:
        """Read fresh page evidence and token. Use snapshot-only to avoid duplicate text; subtree selects one exact accessible region (e.g. role main). Offset counts characters for snapshot output and elements otherwise. Pagination is a fresh read, so check document identity between pages."""
        params = {"page_id":page_id}
        if role is not None: params['role'] = role
        if name_contains is not None: params['name_contains'] = name_contains
        for key, value, default in (("output", output, "both"), ("max_chars", max_chars, 65536),
                                    ("offset", offset, 0), ("limit", limit, 200),
                                    ("context_chars", context_chars, 200)):
            if value != default: params[key] = value
        if subtree is not None: params["subtree"] = subtree.model_dump()
        if text_contains is not None: params["text_contains"] = text_contains
        return connection.call("observe", params)

    @server.tool(annotations=read)
    def browser_receipt(request_id: ShortId) -> dict:
        """Read the durable outcome for a request; never executes or repeats the action."""
        return connection.call("receipt", {"request_id":request_id})

    @server.tool(annotations=control)
    def browser_acquire(page_id: PageId, ttl: LeaseTTL = 60) -> dict:
        """Acquire exclusive mutation ownership for 1–120 seconds; another agent may own it. Returns remaining expiry; use browser_renew before expiry."""
        return connection.call("acquire", {"page_id":page_id,"ttl":ttl})

    @server.tool(annotations=control)
    def browser_renew(page_id: PageId, lease_token: ShortId, expected_epoch: ShortId, ttl: LeaseTTL = 60) -> dict:
        """Extend this actor's exact live lease by 1–120 seconds from now. Does not steal, revive an expired lease, or refresh observations."""
        return connection.call("renew", {"page_id": page_id, "lease_token": lease_token,
            "expected_epoch": expected_epoch, "ttl": ttl})

    @server.tool(annotations=control)
    def browser_release(page_id: PageId, lease_token: ShortId) -> dict:
        """Release exactly this client's page lease."""
        return connection.call("release", {"page_id":page_id,"lease_token":lease_token})

    @server.tool(annotations=web_write)
    def browser_open_page(url: URL, expected_epoch: ShortId, request_id: RequestId) -> dict:
        """Open an authorized HTTP(S) page. Unique request_id prevents duplicate replay."""
        params={"url":url,"expected_epoch":expected_epoch,"request_id":request_id}
        return connection.call("open_page", params)

    def mutation(method, page_id, lease_token, expected_epoch, observation_token, request_id, **extra):
        expect=extra.pop("expect",None)
        if expect is not None: extra["expect"]=expect.model_dump(exclude_none=True)
        return connection.call(method, {"page_id":page_id,"lease_token":lease_token,
            "expected_epoch":expected_epoch,"observation_token":observation_token,"request_id":request_id,**extra})

    @server.tool(annotations=web_write)
    def browser_navigate(page_id: PageId, url: URL, lease_token: ShortId, expected_epoch: ShortId,
                         observation_token: ShortId, request_id: RequestId, expect: Expectation | None = None) -> dict:
        """Navigate an owned page after validating its current observation."""
        return mutation("navigate",page_id,lease_token,expected_epoch,observation_token,request_id,url=url,expect=expect)

    @server.tool(annotations=web_write)
    def browser_click(page_id: PageId, target: Target, lease_token: ShortId, expected_epoch: ShortId,
                      observation_token: ShortId, request_id: RequestId, expect: Expectation | None = None) -> dict:
        """Click an exact fresh target. If labels repeat, add the uid returned in this exact observation_token; role/name remain required. Declare expect.tab_closed=true when closure is intended. Navigation/closure evidence does not prove business success; unknown outcomes are never retried."""
        return mutation("click",page_id,lease_token,expected_epoch,observation_token,request_id,target=target.model_dump(exclude_none=True),expect=expect)

    @server.tool(annotations=web_write)
    def browser_press_key(page_id: PageId, key: KeyChord, lease_token: ShortId, expected_epoch: ShortId,
                          observation_token: ShortId, request_id: RequestId, expect: Expectation | None = None) -> dict:
        """Send one supported key/chord to the current web-page focus under a fresh lease and observation. For accessible reorder: click the choice, Space, ArrowDown, Space; reobserve between steps and inspect the final order before submitting. No browser/OS or password-manager shortcuts."""
        return mutation("press_key", page_id, lease_token, expected_epoch, observation_token, request_id, key=key, expect=expect)

    @server.tool(annotations=web_write)
    def browser_drag(page_id: PageId, source: Target, target: Target, lease_token: ShortId, expected_epoch: ShortId,
                     observation_token: ShortId, request_id: RequestId, expect: Expectation | None = None) -> dict:
        """Drag one exact fresh accessible source onto an exact target. Each may include a uid from this observation_token to disambiguate labels. Both are resolved in the same fresh document; verify resulting order/match before submitting."""
        return mutation("drag", page_id, lease_token, expected_epoch, observation_token, request_id,
                        source=source.model_dump(exclude_none=True), target=target.model_dump(exclude_none=True), expect=expect)

    @server.tool(annotations=web_write)
    def browser_fill(page_id: PageId, target: Target, value: Annotated[str, Field(max_length=65536)],
                     lease_token: ShortId, expected_epoch: ShortId, observation_token: ShortId,
                     request_id: RequestId, expect: Expectation | None = None) -> dict:
        """Fill an exact authorized web field; an optional uid must come from this observation_token. Values are not retained in broker logs."""
        return mutation("fill",page_id,lease_token,expected_epoch,observation_token,request_id,target=target.model_dump(exclude_none=True),value=value,expect=expect)

    @server.tool(annotations=web_write)
    def browser_upload(page_id: PageId, target: Target, file_path: Annotated[str, Field(min_length=1,max_length=32768)],
                       lease_token: ShortId, expected_epoch: ShortId, observation_token: ShortId,
                       request_id: RequestId, expect: Expectation | None = None) -> dict:
        """Upload an explicitly authorized local file to an observed field or chooser button. Owner-selected-file mode needs no folder enrollment; legacy folder mode uses enrolled roots. Inspect current status upload settings. An optional uid must come from this observation_token."""
        return mutation("upload",page_id,lease_token,expected_epoch,observation_token,request_id,target=target.model_dump(exclude_none=True),file_path=file_path,expect=expect)

    @server.tool(annotations=read)
    def browser_screenshot(page_id: PageId) -> dict:
        """Capture a page through the browser backend; does not capture the Windows desktop."""
        return connection.call("screenshot", {"page_id":page_id})

    @server.tool(annotations=control)
    def browser_reconcile(request_id: ShortId, observed_outcome: Literal["succeeded","failed","not_executed"],
                          page_id: PageId, expected_epoch: ShortId, observation_token: ShortId,
                          expect: Expectation | None = None) -> dict:
        """Record a reconciled outcome only after independently observing the destination; never replays it."""
        if expect is not None and expect.tab_closed is not None:
            raise ValueError("Use browser_reconcile_closed to prove tab closure; a live source observation cannot prove it.")
        params={"request_id":request_id,"observed_outcome":observed_outcome,
            "page_id":page_id,"expected_epoch":expected_epoch,"observation_token":observation_token}
        if expect is not None: params["expect"]=expect.model_dump(exclude_none=True)
        return connection.call("reconcile", params)

    @server.tool(annotations=control)
    def browser_reconcile_closed(request_id: ShortId, expected_epoch: ShortId, target_id: StableTargetId,
                                 destination_page_id: PageId | None = None,
                                 destination_observation_token: ShortId | None = None,
                                 expect: Expectation | None = None) -> dict:
        """Inspect an unknown action whose original stable target closed. Closure alone proves no submission/business result. Optional fresh destination observation and url/text postcondition verify only that destination state, never causation. Never replays the action."""
        params = {"request_id": request_id, "expected_epoch": expected_epoch, "target_id": target_id}
        destination_fields = (destination_page_id, destination_observation_token, expect)
        if any(value is not None for value in destination_fields):
            if any(value is None for value in destination_fields):
                raise ValueError("Destination reconciliation requires page ID, fresh observation token and url/text expectation together.")
            if expect.tab_closed is not None:
                raise ValueError("Destination reconciliation requires url/text, not tab_closed.")
            params.update(destination_page_id=destination_page_id,
                          destination_observation_token=destination_observation_token,
                          expect=expect.model_dump(exclude_none=True))
        return connection.call("reconcile_closed", params)

    @server.tool(annotations=control)
    def browser_pause() -> dict:
        """Pause new mutations while preserving current browser work."""
        return connection.call("pause", {})

    @server.tool(annotations=control)
    def browser_resume() -> dict:
        """Resume broker mutations after an authorized pause; does not override access denials."""
        return connection.call("resume", {})

    @server.tool(annotations=control)
    def browser_reconnect(retire_stalled_read: Annotated[bool, Field(strict=True)] = False,
                          expected_epoch: ShortId | None = None, incident_id: RequestId | None = None) -> dict:
        """Explicit shared connection recovery; never automatic after a read timeout. Ordinary reconnect requires settled handlers and shared-work checks. Opt-in retire_stalled_read requires the current epoch and this actor's incident: the broker must prove stalled pure reads, no uncertain input/foreign leases/late denial, and owned-helper exit before replacement. Chrome stays open; its consent may recur. No mutation is replayed."""
        if retire_stalled_read:
            if expected_epoch is None or incident_id is None:
                raise ValueError("Stalled-read retirement requires expected_epoch and this actor's incident_id.")
            return connection.call("reconnect", {"retire_stalled_read": True,
                "expected_epoch": expected_epoch, "incident_id": incident_id})
        if expected_epoch is not None or incident_id is not None:
            raise ValueError("Retirement proof fields require explicit retire_stalled_read=true.")
        return connection.call("reconnect", {})

    return server


def main():
    parser = argparse.ArgumentParser(description="Local browser workstation MCP stdio adapter")
    parser.add_argument("--pipe", default=None, help="Local current-user broker pipe")
    parser.add_argument("--client-id", default=None, help="Nonsecret stable actor name for one named adapter; omit for independent clients")
    parser.add_argument("--recover-client", action="store_true", help="Explicitly recover --client-id only after its former process has exited")
    args = parser.parse_args()
    if args.recover_client and not args.client_id:
        parser.error("--recover-client requires --client-id")
    client = PipeClient(args.pipe, client_id=args.client_id, recover_client=args.recover_client)
    atexit.register(client.close)
    create_server(client).run(transport="stdio")


if __name__ == "__main__":
    main()
