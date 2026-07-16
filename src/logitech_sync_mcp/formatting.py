"""Context-safe JSON/Markdown and structured MCP result rendering."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from mcp.types import CallToolResult, TextContent

from logitech_sync_mcp.errors import ResponseTooLargeError
from logitech_sync_mcp.models import ResponseFormat, SyncToolResult

CHARACTER_LIMIT = 25_000
PROTOCOL_OVERHEAD_RESERVE = 1_000
MARKDOWN_CONTROL_CHARACTERS = frozenset("\\`*_{}[]<>()#+-.!|>~")


def build_call_tool_result(
    result: SyncToolResult,
    *,
    response_format: ResponseFormat,
    allow_truncation: bool,
) -> CallToolResult:
    """Return text plus structured content, bounded for an agent context window."""
    bounded = _fit_to_character_limit(
        result,
        response_format=response_format,
        allow_truncation=allow_truncation,
    )
    structured = bounded.model_dump(mode="json", exclude_none=False)
    text = _serialize_text(structured, response_format)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent=structured,
    )


def _fit_to_character_limit(
    result: SyncToolResult,
    *,
    response_format: ResponseFormat,
    allow_truncation: bool,
) -> SyncToolResult:
    candidate = result.model_copy(deep=True)
    while True:
        structured = candidate.model_dump(mode="json")
        display_text = _serialize_text(structured, response_format)
        structured_text = _compact_json(structured)
        payload_characters = len(display_text) + len(structured_text)
        if payload_characters <= CHARACTER_LIMIT - PROTOCOL_OVERHEAD_RESERVE:
            return candidate
        if not allow_truncation:
            raise ResponseTooLargeError(
                f"The text plus structured response would contain {payload_characters:,} "
                f"characters, above the safe {CHARACTER_LIMIT:,}-character MCP payload limit. "
                "Reduce limit or request a smaller projection, then use next_continuation for "
                "the following page."
            )
        result_list = _reducible_result_list(candidate.data)
        if result_list is None:
            raise ResponseTooLargeError(
                f"The response still exceeds {CHARACTER_LIMIT:,} characters after bounded "
                "workflow truncation. Use concise detail, narrower filters, or fewer results."
            )
        del result_list[max(1, len(result_list) // 2) :]
        _refresh_returned_count(candidate)
        candidate.meta.truncated = True
        message = (
            "Response detail was truncated to fit the 25,000-character MCP context limit. "
            "Use narrower filters or a smaller max_results value."
        )
        if message not in candidate.meta.partial_reasons:
            candidate.meta.partial_reasons.append(message)


def _serialize_text(structured: dict[str, Any], response_format: ResponseFormat) -> str:
    if response_format == ResponseFormat.JSON:
        return json.dumps(structured, indent=2, ensure_ascii=False, sort_keys=True)
    return _to_markdown(structured)


def _to_markdown(structured: dict[str, Any]) -> str:
    summary = _markdown_text(str(structured.get("summary", "Logitech Sync result")))
    lines = [f"# {summary}", ""]
    data = structured.get("data", {})
    if isinstance(data, Mapping):
        lines.extend(_markdown_mapping(data, level=2))
    meta = structured.get("meta", {})
    if isinstance(meta, Mapping):
        lines.extend(["", "## Request metadata", ""])
        for key, value in meta.items():
            if value not in (None, [], {}):
                lines.append(f"- **{_humanize(key)}:** {_inline(value)}")
    return "\n".join(lines).rstrip()


def _markdown_mapping(mapping: Mapping[str, Any], *, level: int) -> list[str]:
    lines: list[str] = []
    scalars = [(key, value) for key, value in mapping.items() if _is_scalar(value)]
    nested = [(key, value) for key, value in mapping.items() if not _is_scalar(value)]
    if scalars:
        lines.append(f"{'#' * level} Overview")
        lines.append("")
        for key, value in scalars:
            lines.append(f"- **{_humanize(key)}:** {_inline(value)}")
    for key, value in nested:
        lines.extend(["", f"{'#' * level} {_humanize(key)}", ""])
        if isinstance(value, list):
            if not value:
                lines.append("_None._")
                continue
            for index, item in enumerate(value, start=1):
                if index > 1 and lines[-1] != "":
                    lines.append("")
                if isinstance(item, Mapping):
                    label = _item_label(item, index)
                    lines.append(f"{'#' * min(level + 1, 6)} {label}")
                    lines.append("")
                    lines.extend(_markdown_item(item, indent=0, depth=0))
                else:
                    lines.append(f"- {_inline(item)}")
        elif isinstance(value, Mapping):
            lines.extend(_markdown_item(value, indent=0, depth=0))
        else:
            lines.append(_inline(value))
    return lines


def _markdown_item(mapping: Mapping[str, Any], *, indent: int, depth: int) -> list[str]:
    lines: list[str] = []
    prefix = "  " * indent
    for key, value in mapping.items():
        if _is_scalar(value):
            lines.append(f"{prefix}- **{_humanize(key)}:** {_inline(value)}")
        elif isinstance(value, list):
            lines.append(f"{prefix}- **{_humanize(key)}:**")
            for index, child in enumerate(value, start=1):
                if isinstance(child, Mapping) and depth < 3:
                    label = _item_label(child, index)
                    lines.append(f"{prefix}  - **{label}**")
                    lines.extend(_markdown_item(child, indent=indent + 2, depth=depth + 1))
                else:
                    lines.append(f"{prefix}  - {_inline(child)}")
        elif isinstance(value, Mapping) and depth < 3:
            lines.append(f"{prefix}- **{_humanize(key)}:**")
            lines.extend(_markdown_item(value, indent=indent + 1, depth=depth + 1))
        else:
            lines.append(f"{prefix}- **{_humanize(key)}:** {_inline(value)}")
    return lines


def _reducible_result_list(data: Mapping[str, Any]) -> list[Any] | None:
    """Select only a top-level pageable list so context fitting never drops nested facts."""
    for key in ("places", "matches", "issues", "rooms", "readings", "items", "entries"):
        value = data.get(key)
        if isinstance(value, list) and len(value) > 1:
            return value
    return None


def _refresh_returned_count(result: SyncToolResult) -> None:
    """Keep count metadata honest when context fitting trims a top-level detail list."""
    for key in ("places", "matches", "issues", "rooms", "readings", "items", "entries"):
        value = result.data.get(key)
        if isinstance(value, list):
            if "returnedCount" in result.data:
                result.data["returnedCount"] = len(value)
            if "truncated" in result.data:
                result.data["truncated"] = True
            result_offset = result.data.get("resultOffset")
            if (
                "nextResultOffset" in result.data
                and isinstance(result_offset, int)
                and not isinstance(result_offset, bool)
            ):
                result.data["nextResultOffset"] = result_offset + len(value)
            result.meta.returned_count = len(value)
            return


def _item_label(item: Mapping[str, Any], index: int) -> str:
    for key in ("name", "deviceName", "placeName", "id", "matchType", "entityType"):
        value = item.get(key)
        if isinstance(value, (str, int, float)):
            return _markdown_text(str(value))
    place = item.get("place")
    if isinstance(place, Mapping):
        for key in ("name", "id"):
            if place.get(key):
                return _markdown_text(str(place[key]))
    return f"Item {index}"


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _inline(value: Any) -> str:
    if value is None:
        return "not returned"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        return _markdown_text(value)
    if isinstance(value, (int, float)):
        return str(value)
    return _markdown_text(_compact_json(value))


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _humanize(value: str) -> str:
    characters: list[str] = []
    for character in value:
        if character.isupper() and characters:
            characters.append(" ")
        characters.append(character)
    humanized = "".join(characters).replace("_", " ").strip().capitalize()
    return _markdown_text(humanized)


def _markdown_text(value: str) -> str:
    """Render untrusted API text on one escaped Markdown line."""
    flattened = value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return "".join(
        f"\\{character}" if character in MARKDOWN_CONTROL_CHARACTERS else character
        for character in flattened
    )
