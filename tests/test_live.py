"""One-request live smoke test, disabled unless explicitly opted in."""

from __future__ import annotations

import os
from datetime import timedelta

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from logitech_sync_mcp.config import Settings
from logitech_sync_mcp.server import build_server

RUN_LIVE = os.environ.get("LOGITECH_SYNC_RUN_LIVE") == "1"

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not RUN_LIVE,
        reason="set LOGITECH_SYNC_RUN_LIVE=1 to consume one Logitech Sync API request",
    ),
]


async def test_live_mtls_connection_with_one_minimal_request() -> None:
    """Call only check_connection, whose contract is exactly one GET with limit=1."""
    settings = Settings(fixture_file=None)
    settings.validate_runtime()

    async with create_connected_server_and_client_session(
        build_server(settings),
        read_timeout_seconds=timedelta(seconds=settings.timeout_seconds + 5),
        raise_exceptions=True,
    ) as session:
        result = await session.call_tool(
            "logitech_sync_check_connection",
            {"response_format": "json"},
        )

    error_text = result.content[0].text if result.content else "missing MCP response content"
    assert result.isError is False, error_text
    assert result.structuredContent is not None
    assert result.structuredContent["ok"] is True
    assert result.structuredContent["data"]["fixtureMode"] is False
    assert result.structuredContent["meta"]["fetched_pages"] == 1
