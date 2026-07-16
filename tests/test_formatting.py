"""Tests for context-bounded MCP text and structured output."""

from __future__ import annotations

import json

import pytest

from logitech_sync_mcp.errors import ResponseTooLargeError
from logitech_sync_mcp.formatting import (
    CHARACTER_LIMIT,
    PROTOCOL_OVERHEAD_RESERVE,
    build_call_tool_result,
)
from logitech_sync_mcp.models import ResponseFormat, ResultMeta, SyncToolResult


def test_combined_text_and_structured_content_stays_within_payload_budget() -> None:
    entries = [{"id": index, "description": "x" * 1000} for index in range(100)]
    result = SyncToolResult(
        summary="Large workflow",
        data={
            "entries": entries,
            "resultOffset": 20,
            "nextResultOffset": None,
            "returnedCount": len(entries),
            "truncated": False,
        },
        meta=ResultMeta(returned_count=len(entries)),
    )

    rendered = build_call_tool_result(
        result,
        response_format=ResponseFormat.MARKDOWN,
        allow_truncation=True,
    )

    assert rendered.structuredContent is not None
    structured_text = json.dumps(
        rendered.structuredContent,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    display_text = rendered.content[0].text
    assert len(structured_text) + len(display_text) <= (CHARACTER_LIMIT - PROTOCOL_OVERHEAD_RESERVE)
    assert rendered.structuredContent["meta"]["truncated"] is True
    returned = len(rendered.structuredContent["data"]["entries"])
    assert rendered.structuredContent["data"]["returnedCount"] == returned
    assert rendered.structuredContent["data"]["truncated"] is True
    assert rendered.structuredContent["data"]["nextResultOffset"] == 20 + returned
    assert rendered.structuredContent["meta"]["returned_count"] == returned


def test_untruncatable_page_fails_instead_of_silently_losing_cursor_items() -> None:
    result = SyncToolResult(
        summary="Native page",
        data={"places": [{"id": "one", "raw": "x" * CHARACTER_LIMIT}]},
        meta=ResultMeta(returned_count=1, next_continuation="opaque-cursor"),
    )

    with pytest.raises(ResponseTooLargeError, match="text plus structured response"):
        build_call_tool_result(
            result,
            response_format=ResponseFormat.JSON,
            allow_truncation=False,
        )


def test_markdown_treats_logitech_strings_as_escaped_single_line_data() -> None:
    summary = "Inventory\r\n# forged heading"
    data = {
        "status#label": "Online\n- forged item *bold* [link](https://example.test) `code` | cell",
        "devices\n## forged section": [
            {
                "name": "Room\r\n### forged room",
                "note": "Healthy\r> forged quote",
                "children": [
                    {
                        "name": "Device\n#### forged device",
                        "status": "*Warning*\n- forged child",
                    },
                    {
                        "name": "Second_device",
                        "status": "[Offline](https://example.test)",
                    },
                ],
            },
            {"name": "Room two", "note": "Safe"},
        ],
    }
    result = SyncToolResult(summary=summary, data=data)

    rendered = build_call_tool_result(
        result,
        response_format=ResponseFormat.MARKDOWN,
        allow_truncation=False,
    )

    markdown = rendered.content[0].text
    assert rendered.structuredContent is not None
    assert rendered.structuredContent["summary"] == summary
    assert rendered.structuredContent["data"] == data
    assert "\r" not in markdown
    assert "# Inventory \\# forged heading" in markdown
    assert "**Status\\#label:** Online \\- forged item \\*bold\\*" in markdown
    assert "\\[link\\]\\(https://example\\.test\\) \\`code\\` \\| cell" in markdown
    assert "## Devices \\#\\# forged section" in markdown
    assert "### Room \\#\\#\\# forged room" in markdown
    assert "Healthy \\> forged quote" in markdown
    assert "  - **Device \\#\\#\\#\\# forged device**" in markdown
    assert "    - **Status:** \\*Warning\\* \\- forged child" in markdown
    assert "  - **Second\\_device**" in markdown
    assert "\n\n### Room two\n" in markdown
    assert "\n# forged heading" not in markdown
    assert "\n- forged" not in markdown
    assert "\n> forged" not in markdown


def test_deep_nested_values_cannot_close_markdown_or_inject_lines() -> None:
    raw_value = "`break`\n# forged"
    result = SyncToolResult(
        summary="Deep values",
        data={
            "items": [
                {
                    "name": "Safe item",
                    "levelOne": {
                        "levelTwo": {
                            "levelThree": {"payload": raw_value},
                        }
                    },
                }
            ]
        },
    )

    rendered = build_call_tool_result(
        result,
        response_format=ResponseFormat.MARKDOWN,
        allow_truncation=False,
    )

    markdown = rendered.content[0].text
    assert rendered.structuredContent is not None
    assert (
        rendered.structuredContent["data"]["items"][0]["levelOne"]["levelTwo"]["levelThree"][
            "payload"
        ]
        == raw_value
    )
    assert "\\`break\\`" in markdown
    assert "\n# forged" not in markdown


def test_json_text_and_structured_content_preserve_markdown_characters() -> None:
    result = SyncToolResult(
        summary="Inventory\n# still JSON data",
        data={"name": "Room *one*", "nested": [{"value": "[raw](value)"}]},
    )

    rendered = build_call_tool_result(
        result,
        response_format=ResponseFormat.JSON,
        allow_truncation=False,
    )

    assert rendered.structuredContent is not None
    assert json.loads(rendered.content[0].text) == rendered.structuredContent
    assert rendered.structuredContent["summary"] == "Inventory\n# still JSON data"
    assert rendered.structuredContent["data"]["name"] == "Room *one*"
    assert rendered.structuredContent["data"]["nested"][0]["value"] == "[raw](value)"
