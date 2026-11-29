"""MCP stdio adapter to the one shared local browser broker.

The adapter never launches a browser/broker and never edits Codex settings.
"""
from __future__ import annotations

import argparse
import atexit
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from .ipc import PipeClient

PageId = Annotated[int, Field(ge=0)]
ShortId = Annotated[str, Field(min_length=1, max_length=128)]
URL = Annotated[str, Field(min_length=1, max_length=8192)]


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Annotated[str, Field(min_length=1, max_length=100)]
    name: Annotated[str, Field(max_length=4096)]
    exact: Literal[True] = True


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: URL | None = None
    text: Annotated[str, Field(min_length=1, max_length=4000)] | None = None


def create_server(client=None) -> FastMCP:
    connection = client or PipeClient()
    server = FastMCP(
        "XyFlow Browser",
        instructions=("Local browser tools for authorized workflows. Use status, list_pages and observe before acting. "
                      "Mutations need a live page lease, epoch, observation token and unique request_id. "
                      "Never blindly repeat an unknown mutation; observe and reconcile it. "
                      "Use existing signed-in sessions. Do not invoke saved-password autofill, reveal/copy stored passwords, "
                      "or trigger password-manager/Windows authentication prompts; James has paused those workflows. "
                      "These tools do not override browser, OS or agent access denials. "
                      "No native authentication, arbitrary script execution or credential export tools are exposed."),
        log_level="WARNING",
    )
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    control = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
    web_write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)

    @server.tool(annotations=read)
    def browser_status() -> dict:
        """Read connection, mode and recovery status; does not connect a signed-in profile."""
        return connection.call("status", {})

    @server.tool(annotations=read)
    def browser_list_pages() -> dict:
        """List pages from this broker's enrolled/test browser, not all Windows browsers."""
        return connection.call("list_pages", {})

    @server.tool(annotations=read)
    def browser_observe(page_id: PageId, role: Annotated[str, Field(min_length=1,max_length=100)] | None = None,
                        name_contains: Annotated[str, Field(min_length=1,max_length=1000)] | None = None) -> dict:
        """Get a bounded fresh snapshot and token. Literal role/name filters narrow large pages."""
        params = {"page_id":page_id}
        if role is not None: params['role'] = role
        if name_contains is not None: params['name_contains'] = name_contains
        return connection.call("observe", params)

    @server.tool(annotations=read)
    def browser_receipt(request_id: ShortId) -> dict:
        """Read the durable outcome for a request; never executes or repeats the action."""
        return connection.call("receipt", {"request_id":request_id})

    @server.tool(annotations=control)
    def browser_acquire(page_id: PageId, ttl: Annotated[int, Field(ge=1, le=120)] = 60) -> dict:
        """Acquire exclusive mutation ownership for a page; another agent may own it."""
        return connection.call("acquire", {"page_id":page_id,"ttl":ttl})

    @server.tool(annotations=control)
    def browser_release(page_id: PageId, lease_token: ShortId) -> dict:
        """Release exactly this client's page lease."""
        return connection.call("release", {"page_id":page_id,"lease_token":lease_token})

    @server.tool(annotations=web_write)
    def browser_open_page(url: URL, expected_epoch: ShortId, request_id: ShortId) -> dict:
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
                         observation_token: ShortId, request_id: ShortId, expect: Expectation | None = None) -> dict:
        """Navigate an owned page after validating its current observation."""
        return mutation("navigate",page_id,lease_token,expected_epoch,observation_token,request_id,url=url,expect=expect)

    @server.tool(annotations=web_write)
    def browser_click(page_id: PageId, target: Target, lease_token: ShortId, expected_epoch: ShortId,
                      observation_token: ShortId, request_id: ShortId, expect: Expectation | None = None) -> dict:
        """Click one uniquely matching fresh role/name target. Unknown outcomes are not retried."""
        return mutation("click",page_id,lease_token,expected_epoch,observation_token,request_id,target=target.model_dump(),expect=expect)

    @server.tool(annotations=web_write)
    def browser_fill(page_id: PageId, target: Target, value: Annotated[str, Field(max_length=65536)],
                     lease_token: ShortId, expected_epoch: ShortId, observation_token: ShortId,
                     request_id: ShortId, expect: Expectation | None = None) -> dict:
        """Fill a unique authorized web field. Values are not retained in broker logs."""
        return mutation("fill",page_id,lease_token,expected_epoch,observation_token,request_id,target=target.model_dump(),value=value,expect=expect)

    @server.tool(annotations=web_write)
    def browser_upload(page_id: PageId, target: Target, file_path: Annotated[str, Field(min_length=1,max_length=32768)],
                       lease_token: ShortId, expected_epoch: ShortId, observation_token: ShortId,
                       request_id: ShortId, expect: Expectation | None = None) -> dict:
        """Upload an explicitly authorized file within the broker's configured file roots."""
        return mutation("upload",page_id,lease_token,expected_epoch,observation_token,request_id,target=target.model_dump(),file_path=file_path,expect=expect)

    @server.tool(annotations=read)
    def browser_screenshot(page_id: PageId) -> dict:
        """Capture a page through the browser backend; does not capture the Windows desktop."""
        return connection.call("screenshot", {"page_id":page_id})

    @server.tool(annotations=control)
    def browser_reconcile(request_id: ShortId, observed_outcome: Literal["succeeded","failed","not_executed"],
                          page_id: PageId, expected_epoch: ShortId, observation_token: ShortId,
                          expect: Expectation | None = None) -> dict:
        """Record a reconciled outcome only after independently observing the destination; never replays it."""
        params={"request_id":request_id,"observed_outcome":observed_outcome,
            "page_id":page_id,"expected_epoch":expected_epoch,"observation_token":observation_token}
        if expect is not None: params["expect"]=expect.model_dump(exclude_none=True)
        return connection.call("reconcile", params)

    @server.tool(annotations=control)
    def browser_pause() -> dict:
        """Pause new mutations while preserving current browser work."""
        return connection.call("pause", {})

    @server.tool(annotations=control)
    def browser_resume() -> dict:
        """Resume broker mutations after an authorized pause; does not override access denials."""
        return connection.call("resume", {})

    @server.tool(annotations=control)
    def browser_reconnect() -> dict:
        """Reconnect this broker's browser backend; invalidates stale observations and leases."""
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
