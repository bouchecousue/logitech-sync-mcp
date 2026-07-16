"""Protocol-level contract tests using the MCP SDK's in-memory transport."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from mcp.shared.memory import create_connected_server_and_client_session

from logitech_sync_mcp.config import Settings
from logitech_sync_mcp.server import build_server

if TYPE_CHECKING:
    from mcp import ClientSession

FIXTURE_FILE = Path(__file__).parent / "fixtures" / "places.json"
EXPECTED_TOOL_NAMES = {
    "logitech_sync_check_connection",
    "logitech_sync_list_places",
    "logitech_sync_search_inventory",
    "logitech_sync_get_inventory_summary",
    "logitech_sync_list_device_issues",
    "logitech_sync_get_occupancy_report",
    "logitech_sync_get_environment_report",
    "logitech_sync_get_coverage_report",
    "logitech_sync_list_network_inventory",
}


@asynccontextmanager
async def fixture_session() -> AsyncIterator[ClientSession]:
    """Run a real MCP client/server session with the offline API fixture."""
    settings = Settings(
        org_id="fixture-org",
        fixture_file=FIXTURE_FILE,
        cache_ttl_seconds=0,
    )
    server = build_server(settings)
    async with create_connected_server_and_client_session(
        server,
        read_timeout_seconds=timedelta(seconds=5),
        raise_exceptions=True,
    ) as session:
        yield session


async def test_tools_list_exposes_flat_schemas_output_schema_and_read_only_annotations() -> None:
    async with fixture_session() as session:
        listed = await session.list_tools()

    tools = {tool.name: tool for tool in listed.tools}
    assert set(tools) == EXPECTED_TOOL_NAMES

    search_schema = tools["logitech_sync_search_inventory"].inputSchema
    assert search_schema["type"] == "object"
    assert "query" in search_schema["properties"]
    assert "target" in search_schema["properties"]
    assert "params" not in search_schema["properties"]
    assert search_schema["required"] == ["query"]

    windowed_tools = EXPECTED_TOOL_NAMES - {
        "logitech_sync_check_connection",
        "logitech_sync_list_places",
        "logitech_sync_get_inventory_summary",
    }
    for name in windowed_tools:
        assert "result_offset" in tools[name].inputSchema["properties"]

    for tool in tools.values():
        assert tool.inputSchema["type"] == "object"
        assert tool.inputSchema["additionalProperties"] is False
        assert "params" not in tool.inputSchema.get("properties", {})
        assert tool.outputSchema is not None
        assert tool.outputSchema["type"] == "object"
        assert set(tool.outputSchema["properties"]) == {"ok", "summary", "data", "meta"}
        assert set(tool.outputSchema["required"]) == {"summary", "data"}
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False
        assert tool.annotations.idempotentHint is True
        assert tool.annotations.openWorldHint is True


async def test_unknown_tool_arguments_are_rejected_instead_of_ignored() -> None:
    async with fixture_session() as session:
        result = await session.call_tool(
            "logitech_sync_list_places",
            {"limt": 1},
        )

    assert result.isError is True
    assert result.structuredContent is None
    assert len(result.content) == 1
    error_content = result.content[0]
    assert error_content.type == "text"
    assert "limt" in error_content.text
    assert "Extra inputs are not permitted" in error_content.text


async def test_check_connection_identifies_fixture_without_claiming_live_mtls() -> None:
    async with fixture_session() as session:
        result = await session.call_tool(
            "logitech_sync_check_connection",
            {"response_format": "json"},
        )

    assert result.isError is False
    assert result.structuredContent is not None
    data = result.structuredContent["data"]
    assert data["fixtureMode"] is True
    assert data["verificationMode"] == "offline_fixture"
    assert data["mtlsVerified"] is False
    assert data["liveApiReached"] is False
    assert result.structuredContent["summary"] == (
        "Offline fixture loaded and parsed successfully; no mTLS handshake or Logitech Sync API "
        "connection was attempted."
    )


async def test_explicit_device_projections_promote_concise_output_without_field_loss() -> None:
    async with fixture_session() as session:
        result = await session.call_tool(
            "logitech_sync_list_places",
            {
                "projection": [
                    "place.device.info",
                    "place.device.sensors",
                    "place.device.warranty",
                ],
                "detail_level": "concise",
                "response_format": "json",
            },
        )

    assert result.isError is False
    assert result.structuredContent is not None
    structured = result.structuredContent
    assert structured["data"]["detailLevel"] == "detailed"
    assert structured["data"]["detailLevelAdjusted"] is True
    assert "automatically promoted to detailed" in structured["summary"]

    places = {place["id"]: place for place in structured["data"]["places"]}
    large_room_devices = {device["id"]: device for device in places["room-large-5"]["devices"]}
    assert large_room_devices["rally-large-5"]["peripherals"]["micPod"]["count"] == {
        "actual": 1,
        "expected": 2,
    }
    assert large_room_devices["spot-large-5"]["sensors"]["co2"] == 650

    desk_devices = {device["id"]: device for device in places["desk-13"]["devices"]}
    assert desk_devices["dock-flex-desk-13"]["warranty"] == {
        "type": "SelectDesk",
        "expiresAt": 1759852800000,
        "expiresAtIso": "2025-10-07T16:00:00Z",
    }


async def test_tool_call_returns_matching_text_and_structured_content() -> None:
    async with fixture_session() as session:
        result = await session.call_tool(
            "logitech_sync_get_inventory_summary",
            {"response_format": "json"},
        )

    assert result.isError is False
    assert result.structuredContent is not None
    assert result.structuredContent["ok"] is True
    assert result.structuredContent["data"]["placeCount"] == 5
    assert result.structuredContent["data"]["deviceCount"] == 14
    assert result.structuredContent["meta"] | {"projection": "ignored"} == {
        "organization_id": "fixture-org",
        "fetched_pages": 1,
        "fetched_items": 5,
        "matched_count": 5,
        "returned_count": None,
        "next_continuation": None,
        "complete": True,
        "truncated": False,
        "partial_reasons": [],
        "projection": "ignored",
        "cache_hits": 0,
    }
    assert len(result.content) == 1
    text_content = result.content[0]
    assert text_content.type == "text"
    assert json.loads(text_content.text) == result.structuredContent


async def test_workflow_results_can_be_resumed_with_next_result_offset() -> None:
    async with fixture_session() as session:
        first = await session.call_tool(
            "logitech_sync_list_device_issues",
            {"max_results": 2, "response_format": "json"},
        )
        assert first.structuredContent is not None
        next_offset = first.structuredContent["data"]["nextResultOffset"]
        second = await session.call_tool(
            "logitech_sync_list_device_issues",
            {
                "max_results": 2,
                "result_offset": next_offset,
                "response_format": "json",
            },
        )

    assert first.isError is False
    assert second.isError is False
    assert next_offset == 2
    assert second.structuredContent is not None
    first_ids = {issue["device"]["id"] for issue in first.structuredContent["data"]["issues"]}
    second_ids = {issue["device"]["id"] for issue in second.structuredContent["data"]["issues"]}
    assert first_ids.isdisjoint(second_ids)
    assert second.structuredContent["data"]["resultOffset"] == 2
    assert second.structuredContent["data"]["nextResultOffset"] == 4
    assert "result_offset=4" in " ".join(second.structuredContent["meta"]["partial_reasons"])


async def test_cross_field_validation_is_reported_as_mcp_tool_error() -> None:
    async with fixture_session() as session:
        result = await session.call_tool(
            "logitech_sync_get_environment_report",
            {"minimum": 600},
        )

    assert result.isError is True
    assert result.structuredContent is None
    assert len(result.content) == 1
    error_content = result.content[0]
    assert error_content.type == "text"
    assert "Invalid tool parameters" in error_content.text
    assert "metric is required when minimum or maximum is set" in error_content.text


async def test_non_finite_environment_threshold_is_rejected() -> None:
    async with fixture_session() as session:
        result = await session.call_tool(
            "logitech_sync_get_environment_report",
            {"metric": "co2", "minimum": "NaN"},
        )

    assert result.isError is True
    assert result.structuredContent is None
    assert len(result.content) == 1
    error_content = result.content[0]
    assert error_content.type == "text"
    assert "minimum" in error_content.text
    assert "finite number" in error_content.text
