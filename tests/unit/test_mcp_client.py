from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock, call

import pytest
from pydantic import BaseModel

from agent_runtime.core.bus.events import ToolCallFailedEvent, ToolCallFinishedEvent
from agent_runtime.core.config import McpServerConfig
from agent_runtime.core.context import ExecutionContext
from agent_runtime.core.events.bus import EventBus
from agent_runtime.core.llm.types import LlmResponse, ToolCallBlock
from agent_runtime.core.loop import AgentLoop
from agent_runtime.core.mcp.client import McpClient, McpToolDef, McpToolError
from agent_runtime.core.mcp.server import McpServerManager
from agent_runtime.core.mcp.tool import McpTool
from agent_runtime.core.tools import invocation
from agent_runtime.core.tools.registry import ToolRegistry

# Exercise the actual stdio JSON-RPC boundary, including initialization and discovery.
_SERVER = r"""
import json
import sys

initialized = False
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    if method == "notifications/initialized":
        initialized = True
        continue
    response = {"jsonrpc": "2.0", "id": request["id"]}
    if method == "initialize":
        response["result"] = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "regression", "version": "1"},
        }
    elif method == "tools/list":
        assert initialized
        response["result"] = {"tools": [{
            "name": "echo", "description": "Return a configured result",
            "inputSchema": {"type": "object", "properties": {}},
        }]}
    elif method == "tools/call":
        assert initialized
        arguments = request["params"]["arguments"]
        if arguments.pop("ping", False):
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "method": "ping"}), flush=True)
            reply = json.loads(sys.stdin.readline())
            assert reply == {"jsonrpc": "2.0", "id": request["id"], "result": {}}
        if arguments.get("rpc_error"):
            response["error"] = {"code": -32602, "message": "invalid arguments"}
        else:
            response["result"] = arguments
    else:
        raise AssertionError(method)
    print(json.dumps(response), flush=True)
"""


@pytest.mark.parametrize(
    ("method", "server_id", "expected"),
    [
        ("ping", "1", {"result": {}}),
        ("ping", 0, {"result": {}}),
        ("roots/list", 1, {"error": {"code": -32601, "message": "Method not found"}}),
    ],
)
async def test_list_tools_replies_to_server_requests_before_matching_response(
    method: str, server_id: str | int, expected: dict[str, object]
) -> None:
    client = McpClient()
    client._write_line = AsyncMock()
    client._read_line = AsyncMock(
        side_effect=[
            json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}),
            json.dumps({"jsonrpc": "2.0", "method": method, "id": server_id}),
            json.dumps({"jsonrpc": "2.0", "id": "1", "result": {"tools": [{"name": "echo"}]}}),
        ]
    )

    assert await client.list_tools() == [McpToolDef("echo", "")]
    request, reply = [json.loads(c.args[0]) for c in client._write_line.await_args_list]
    assert request["method"] == "tools/list"
    assert reply == {"jsonrpc": "2.0", "id": server_id, **expected}


async def test_list_tools_follows_opaque_cursors_across_empty_page() -> None:
    client = McpClient()
    schema = {"type": "object", "properties": {"text": {"type": "string"}}}
    client._call = AsyncMock(
        side_effect=[
            {"tools": [{"name": "first"}], "nextCursor": " a/b+= "},
            {"tools": [], "nextCursor": ""},
            {"tools": [{"name": "last", "description": "Echo", "inputSchema": schema}]},
        ]
    )

    assert await client.list_tools() == [
        McpToolDef("first", ""),
        McpToolDef("last", "Echo", schema),
    ]
    assert client._call.await_args_list == [
        call("tools/list", {}),
        call("tools/list", {"cursor": " a/b+= "}),
        call("tools/list", {"cursor": ""}),
    ]


@pytest.mark.parametrize("cursors", [["a", "b", "a"], [42]])
async def test_list_tools_rejects_repeated_or_invalid_cursor(cursors: list[object]) -> None:
    client = McpClient()
    client._call = AsyncMock(side_effect=[{"tools": [], "nextCursor": c} for c in cursors])
    with pytest.raises(McpToolError, match="nextCursor"):
        await client.list_tools()
    assert client._call.await_count == len(cursors)


async def test_list_tools_bounds_pages_even_when_cursors_keep_changing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = McpClient()
    monkeypatch.setattr(client, "_MAX_TOOL_PAGES", 2)
    client._call = AsyncMock(side_effect=[{"tools": [], "nextCursor": c} for c in ("a", "b")])
    with pytest.raises(McpToolError, match="exceeded 2 pages"):
        await client.list_tools()
    assert client._call.await_count == 2


async def test_cancelled_discovery_closes_client_and_propagates_cancellation() -> None:
    manager = McpServerManager()
    client = AsyncMock(spec=McpClient)
    client.list_tools.side_effect = asyncio.CancelledError
    manager._connect = AsyncMock(return_value=client)
    with pytest.raises(asyncio.CancelledError):
        await manager.start_all([McpServerConfig("cancelled")])
    client.close.assert_awaited_once()


async def test_failed_next_page_closes_client_and_skips_partial_tools() -> None:
    manager = McpServerManager()
    failed = McpClient()
    failed._call = AsyncMock(
        side_effect=[
            {"tools": [{"name": "partial"}], "nextCursor": "more"},
            McpToolError("page unavailable"),
        ]
    )
    failed.close = AsyncMock()
    healthy = AsyncMock(spec=McpClient)
    healthy.list_tools.return_value = [McpToolDef("echo", "Echo")]
    manager._connect = AsyncMock(side_effect=[failed, healthy])
    await manager.start_all([McpServerConfig("failed"), McpServerConfig("healthy")])
    failed.close.assert_awaited_once()
    assert [tool.name for tool in manager.get_tools()] == ["healthy__echo"]
    healthy.close.assert_not_awaited()
    await manager.stop_all()
    healthy.close.assert_awaited_once()
    failed.close.assert_awaited_once()


@pytest.fixture
async def mcp_tool() -> AsyncIterator[McpTool]:
    client = McpClient()
    try:
        async with asyncio.timeout(5):
            await client.connect_stdio(sys.executable, ["-u", "-c", _SERVER])
            definitions = await client.list_tools()
        assert [definition.name for definition in definitions] == ["echo"]
        yield McpTool(client, "regression", definitions[0])
    finally:
        await client.close()


async def test_stdio_ping_with_same_id_does_not_hide_tool_error(mcp_tool: McpTool) -> None:
    async with asyncio.timeout(5):
        with pytest.raises(McpToolError, match="invalid arguments"):
            await mcp_tool._client.call_tool("echo", {"ping": True, "rpc_error": True})
        result = await mcp_tool.invoke({"content": [{"type": "text", "text": "recovered"}]})
    assert result.content == "recovered"


@pytest.mark.parametrize(
    ("response", "is_error", "text"),
    [
        (
            {
                "isError": True,
                "content": [
                    {"type": "text", "text": "failed"},
                    {"type": "text", "text": "try another input"},
                ],
            },
            True,
            "failed\ntry another input",
        ),
        ({"isError": True, "content": []}, True, "MCP tool returned isError=true"),
        ({"isError": False, "content": [{"type": "text", "text": "ok"}]}, False, "ok"),
        ({"content": [{"type": "text", "text": "legacy success"}]}, False, "legacy success"),
        ({"rpc_error": True}, True, "invalid arguments (code=-32602)"),
    ],
    ids=["tool-error", "empty-error", "explicit-success", "implicit-success", "rpc-error"],
)
async def test_protocol_result_preserves_error_semantics(
    mcp_tool: McpTool, response: dict[str, object], is_error: bool, text: str
) -> None:
    result = await asyncio.wait_for(mcp_tool.invoke(response), timeout=5)
    assert result.is_error is is_error
    assert result.error_type == ("runtime_error" if is_error else None)
    assert text in result.content
    if not is_error:
        assert result.content == text

    # An application error must not poison the transport or later successful calls.
    subsequent = await mcp_tool.invoke({"content": [{"type": "text", "text": "recovered"}]})
    assert subsequent.content == "recovered"
    assert not subsequent.is_error


async def test_client_raises_tool_error_for_error_result(mcp_tool: McpTool) -> None:
    with pytest.raises(McpToolError, match="execution failed"):
        await mcp_tool._client.call_tool(
            "echo", {"isError": True, "content": [{"type": "text", "text": "execution failed"}]}
        )


async def test_mcp_error_reaches_events_and_next_agent_step(
    mcp_tool: McpTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invocation, "_RETRY_BASE_S", 0)
    registry = ToolRegistry()
    registry.register(mcp_tool)
    bus = EventBus()
    events: list[BaseModel] = []

    async def collect(event: BaseModel) -> None:
        events.append(event)

    bus.subscribe(collect)
    calls: list[list[dict[str, Any]]] = []

    async def chat(**kwargs: Any) -> LlmResponse:
        calls.append(deepcopy(kwargs["messages"]))
        if len(calls) == 1:
            return LlmResponse(
                stop_reason="tool_use",
                tool_calls=[
                    ToolCallBlock(
                        id="call-error",
                        name=mcp_tool.name,
                        input={
                            "isError": True,
                            "content": [{"type": "text", "text": "execution failed"}],
                        },
                    )
                ],
            )
        return LlmResponse(stop_reason="end_turn", text="error handled")

    provider = AsyncMock()
    provider.chat.side_effect = chat
    context = ExecutionContext(run_id="mcp-error", goal="test", max_steps=2)
    await asyncio.wait_for(AgentLoop(provider, registry, bus).run(context), timeout=5)

    failures = [event for event in events if isinstance(event, ToolCallFailedEvent)]
    assert failures
    assert all(event.error_class == "runtime_error" for event in failures)
    assert all("execution failed" in event.error_message for event in failures)
    assert all(event.tool_use_id == "call-error" for event in failures)
    assert not any(isinstance(event, ToolCallFinishedEvent) for event in events)
    assert len(calls) == 2
    block = calls[1][-1]["content"][0]
    assert block["tool_use_id"] == "call-error"
    assert block["is_error"] is True
    assert "execution failed" in block["content"]
    assert context.status == "success"
