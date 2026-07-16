"""FastMCP tool surface for Logitech Sync Cloud API workflows."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.session import ServerSession
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import ConfigDict, Field, ValidationError

from logitech_sync_mcp.client import FetchResult, LogitechSyncClient
from logitech_sync_mcp.config import Settings
from logitech_sync_mcp.errors import LogitechSyncError
from logitech_sync_mcp.formatting import build_call_tool_result
from logitech_sync_mcp.models import (
    CoverageOptions,
    DetailLevel,
    DeviceIssueOptions,
    DeviceStatus,
    DeviceType,
    EnvironmentThreshold,
    FetchScope,
    HealthStatus,
    InventorySearchOptions,
    NetworkMode,
    PlaceType,
    ProjectionField,
    ResponseFormat,
    ResultMeta,
    SearchTarget,
    SensorMetric,
    SyncToolResult,
)
from logitech_sync_mcp.services import (
    coverage_report,
    device_issues,
    environment_report,
    inventory_summary,
    network_inventory,
    occupancy_report,
    present_place,
    search_inventory,
)

_PROJECTIONS_REQUIRING_DETAILED_OUTPUT = frozenset(
    {
        ProjectionField.DEVICE_INFO.value,
        ProjectionField.DEVICE_SENSORS.value,
        ProjectionField.DEVICE_WARRANTY.value,
    }
)


@dataclass(slots=True)
class AppContext:
    """Long-lived dependencies shared by all tool calls in one MCP process."""

    settings: Settings
    client: LogitechSyncClient


def _read_only_annotations() -> ToolAnnotations:
    return ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=True,
    )


def build_server(settings: Settings | None = None) -> FastMCP:
    """Build a fresh, dependency-injectable FastMCP server."""
    configured_settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[AppContext]:
        client = LogitechSyncClient(configured_settings)
        try:
            yield AppContext(settings=configured_settings, client=client)
        finally:
            await client.close()

    server = FastMCP(
        "logitech_sync_mcp",
        lifespan=lifespan,
        instructions=(
            "Read-only access to Logitech Sync rooms, desks, devices, health, occupancy, "
            "environment, coverage, and network inventory. Start with check_connection, use "
            "concise output and bounded pagination, and never invent environmental thresholds."
        ),
    )

    @server.tool(
        name="logitech_sync_check_connection",
        title="Check Logitech Sync connection",
        annotations=_read_only_annotations(),
    )
    async def check_connection(
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view: markdown for people or json for programmatic use."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Verify live mTLS access, or validate the configured offline fixture.

        Makes exactly one minimal GET request with ``limit=1`` and an empty projection, so only
        a place id can be returned. In fixture mode no network connection or mTLS handshake is
        attempted, and the result says so explicitly. It does not modify Logitech Sync. Use this
        first after setup.

        Returns a structured success envelope plus Markdown/JSON text. Configuration, TLS, 403,
        throttling, and schema failures are returned as actionable MCP tool errors.
        """
        try:
            app = _app_context(ctx)
            page = await app.client.get_places_page(limit=1, projection=[], use_cache=False)
            fixture_mode = app.settings.fixture_file is not None
            if fixture_mode:
                summary = (
                    "Offline fixture loaded and parsed successfully; no mTLS handshake or "
                    "Logitech Sync API connection was attempted."
                )
            else:
                summary = "Logitech Sync mTLS connection and organization access succeeded."
            result = SyncToolResult(
                summary=summary,
                data={
                    "apiBaseUrl": app.settings.api_base_url,
                    "fixtureMode": fixture_mode,
                    "verificationMode": "offline_fixture" if fixture_mode else "live_api_mtls",
                    "mtlsVerified": not fixture_mode,
                    "liveApiReached": not fixture_mode,
                    "placesReturned": len(page.places),
                    "morePlacesAvailable": page.continuation is not None,
                },
                meta=ResultMeta(
                    organization_id=app.settings.org_id,
                    fetched_pages=1,
                    fetched_items=len(page.places),
                    returned_count=len(page.places),
                    next_continuation=page.continuation,
                    complete=page.continuation is None,
                    projection=[],
                    cache_hits=int(page.cache_hit),
                ),
            )
            return build_call_tool_result(
                result,
                response_format=response_format,
                allow_truncation=False,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_list_places",
        title="List Logitech Sync places",
        annotations=_read_only_annotations(),
    )
    async def list_places(
        continuation: Annotated[
            str | None,
            Field(
                description="Opaque cursor returned by a previous call; never decode or edit it.",
                max_length=8192,
            ),
        ] = None,
        limit: Annotated[
            int,
            Field(ge=1, le=1000, description="Maximum places for this single API page."),
        ] = 100,
        rooms: Annotated[bool, Field(description="Include rooms in this page.")] = True,
        desks: Annotated[bool, Field(description="Include desks in this page.")] = True,
        unlicensed: Annotated[
            bool,
            Field(description="Include unlicensed places, which only expose basic fields."),
        ] = False,
        projection: Annotated[
            list[ProjectionField] | None,
            Field(
                description=(
                    "Fields to request. Omit for the API default; pass [] for place ids only. "
                    "place.device is added automatically for nested device fields. Explicit "
                    "device info, sensors, or warranty projections automatically promote concise "
                    "output to detailed so requested fields are never discarded."
                ),
                max_length=8,
            ),
        ] = None,
        detail_level: Annotated[
            DetailLevel,
            Field(
                description=(
                    "concise selects high-signal fields; detailed preserves API fields. Concise "
                    "is automatically promoted to detailed when an explicit projection requests "
                    "device info (including peripherals/full network), sensors, or warranty."
                )
            ),
        ] = DetailLevel.CONCISE,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Fetch one controlled page of rooms/desks using the native continuation cursor.

        Use this primitive when exact API pagination or custom projections matter. It never follows
        the cursor automatically. If an explicit projection requests device info, sensors, or
        warranty while ``detail_level=concise``, the result is transparently promoted to detailed
        output and reports that adjustment. A response that is too large fails with guidance
        instead of silently discarding requested fields or inaccessible items.

        Returns ``places`` and metadata including ``next_continuation`` and the effective
        projection. Errors explain how to fix invalid scopes, projections, credentials, or quotas.
        """
        try:
            FetchScope(
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                page_size=limit,
                max_pages=1,
            )
            app = _app_context(ctx)
            normalized_projection = app.client.normalize_projection(projection)
            requires_detailed_output = bool(
                projection is not None
                and normalized_projection
                and _PROJECTIONS_REQUIRING_DETAILED_OUTPUT.intersection(normalized_projection)
            )
            detail_level_adjusted = detail_level == DetailLevel.CONCISE and requires_detailed_output
            effective_detail_level = DetailLevel.DETAILED if detail_level_adjusted else detail_level
            page = await app.client.get_places_page(
                continuation=continuation,
                limit=limit,
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                projection=projection,
            )
            places = [present_place(place, effective_detail_level) for place in page.places]
            summary = f"Fetched {len(places)} Logitech Sync place(s) from one page."
            if detail_level_adjusted:
                summary += (
                    " Concise output was automatically promoted to detailed to preserve all "
                    "explicitly projected device fields."
                )
            result = SyncToolResult(
                summary=summary,
                data={
                    "places": places,
                    "detailLevel": effective_detail_level.value,
                    "detailLevelAdjusted": detail_level_adjusted,
                },
                meta=ResultMeta(
                    organization_id=app.settings.org_id,
                    fetched_pages=1,
                    fetched_items=len(places),
                    matched_count=len(places),
                    returned_count=len(places),
                    next_continuation=page.continuation,
                    complete=page.continuation is None,
                    projection=normalized_projection,
                    cache_hits=int(page.cache_hit),
                ),
            )
            return build_call_tool_result(
                result,
                response_format=response_format,
                allow_truncation=False,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_search_inventory",
        title="Search Logitech Sync inventory",
        annotations=_read_only_annotations(),
    )
    async def search_inventory_tool(
        query: Annotated[
            str,
            Field(
                min_length=1,
                max_length=300,
                description=(
                    "Case-insensitive text matched across ids, names, serials, versions, groups, "
                    "locations, contracts, licenses, IPs, MACs, and hostnames."
                ),
            ),
        ],
        target: Annotated[
            SearchTarget,
            Field(description="Search places, devices, or both."),
        ] = SearchTarget.ANY,
        place_type: Annotated[
            PlaceType | None,
            Field(description="Optional Room or Desk filter."),
        ] = None,
        device_type: Annotated[
            DeviceType | None,
            Field(description="Optional Logitech, Computer, or Generic device filter."),
        ] = None,
        device_status: Annotated[
            DeviceStatus | None,
            Field(description="Optional Offline, Online, or InUse filter for device matches."),
        ] = None,
        health_status: Annotated[
            HealthStatus | None,
            Field(description="Optional NoIssues, Warning, or Error filter for device matches."),
        ] = None,
        rooms: Annotated[bool, Field(description="Search rooms.")] = True,
        desks: Annotated[bool, Field(description="Search desks.")] = True,
        unlicensed: Annotated[bool, Field(description="Include unlicensed places.")] = False,
        page_size: Annotated[
            int,
            Field(ge=1, le=1000, description="API page size; 1000 minimizes quota usage."),
        ] = 1000,
        max_pages: Annotated[
            int,
            Field(ge=1, le=50, description="Maximum API pages followed for this search."),
        ] = 10,
        result_offset: Annotated[
            int,
            Field(
                ge=0,
                le=1_000_000,
                description="Local match offset; reuse nextResultOffset with identical filters.",
            ),
        ] = 0,
        max_results: Annotated[
            int,
            Field(ge=1, le=250, description="Maximum matching entities returned."),
        ] = 50,
        detail_level: Annotated[
            DetailLevel,
            Field(description="concise or detailed match payloads."),
        ] = DetailLevel.CONCISE,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Search across place and device inventory as one agent-oriented workflow.

        This tool follows bounded pagination and dynamically requests identity, location, contract,
        network, version, and health fields needed for useful matches. Use an exact id/serial for a
        specific entity or partial text for discovery. It does not modify inventory.

        Returns matching place/device objects plus complete/partial pagination metadata. Increase
        ``max_pages`` only when ``next_continuation`` shows the API scan was partial. When
        ``nextResultOffset`` is returned, repeat the same filters with that ``result_offset``.
        """
        try:
            scope = FetchScope(
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                page_size=page_size,
                max_pages=max_pages,
            )
            options = InventorySearchOptions(
                query=query,
                target=target,
                place_type=place_type,
                device_type=device_type,
                device_status=device_status,
                health_status=health_status,
                result_offset=result_offset,
                max_results=max_results,
            )
            app, fetched, projection_fields = await _fetch_workflow(
                ctx,
                scope,
                (
                    ProjectionField.PLACE_INFO,
                    ProjectionField.PLACE_CONTRACT,
                    ProjectionField.PLACE_DEVICE,
                    ProjectionField.DEVICE_INFO,
                    ProjectionField.DEVICE_STATUS,
                ),
            )
            data = search_inventory(fetched.places, options, detail_level=detail_level)
            return _workflow_result(
                app=app,
                fetched=fetched,
                projection=projection_fields,
                summary=(
                    f"Found {data['matchedCount']} inventory match(es) for '{options.query}'."
                ),
                data=data,
                response_format=response_format,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_get_inventory_summary",
        title="Summarize Logitech Sync inventory",
        annotations=_read_only_annotations(),
    )
    async def get_inventory_summary(
        rooms: Annotated[bool, Field(description="Include rooms.")] = True,
        desks: Annotated[bool, Field(description="Include desks.")] = True,
        unlicensed: Annotated[bool, Field(description="Include unlicensed places.")] = False,
        page_size: Annotated[int, Field(ge=1, le=1000, description="API page size.")] = 1000,
        max_pages: Annotated[int, Field(ge=1, le=50, description="Maximum pages followed.")] = 10,
        top_limit: Annotated[
            int,
            Field(ge=1, le=100, description="Maximum model/version buckets returned."),
        ] = 25,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Aggregate rooms, desks, coverage, device types/models/versions, status, and health.

        Use this before deeper reports to understand inventory shape without returning every raw
        device. Pagination is bounded and all counts clearly indicate whether the scan completed.

        Returns counters and ranked model/version buckets. It is read-only and uses a projection
        optimized for identity, coverage, and health aggregation.
        """
        try:
            scope = FetchScope(
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                page_size=page_size,
                max_pages=max_pages,
            )
            app, fetched, projection_fields = await _fetch_workflow(
                ctx,
                scope,
                (
                    ProjectionField.PLACE_INFO,
                    ProjectionField.PLACE_CONTRACT,
                    ProjectionField.PLACE_DEVICE,
                    ProjectionField.DEVICE_INFO,
                    ProjectionField.DEVICE_STATUS,
                ),
            )
            data = inventory_summary(fetched.places, top_limit=top_limit)
            return _workflow_result(
                app=app,
                fetched=fetched,
                projection=projection_fields,
                summary=(
                    f"Summarized {data['placeCount']} place(s) and {data['deviceCount']} device(s)."
                ),
                data=data,
                response_format=response_format,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_list_device_issues",
        title="List Logitech Sync device issues",
        annotations=_read_only_annotations(),
    )
    async def list_device_issues(
        include_offline: Annotated[bool, Field(description="Include Offline devices.")] = True,
        include_warning: Annotated[
            bool,
            Field(description="Include devices with Warning health."),
        ] = True,
        include_error: Annotated[
            bool,
            Field(description="Include devices with Error health."),
        ] = True,
        include_peripheral_mismatches: Annotated[
            bool,
            Field(description="Include expected/actual camera, speaker, hub, and mic mismatches."),
        ] = True,
        last_disconnection_before: Annotated[
            datetime | None,
            Field(
                description=(
                    "Optional ISO-8601 cutoff; include Offline devices whose last documented "
                    "disconnection event occurred before it."
                )
            ),
        ] = None,
        rooms: Annotated[bool, Field(description="Inspect room devices.")] = True,
        desks: Annotated[bool, Field(description="Inspect desk devices.")] = True,
        unlicensed: Annotated[bool, Field(description="Include unlicensed places.")] = False,
        page_size: Annotated[int, Field(ge=1, le=1000, description="API page size.")] = 1000,
        max_pages: Annotated[int, Field(ge=1, le=50, description="Maximum pages followed.")] = 10,
        result_offset: Annotated[
            int,
            Field(
                ge=0,
                le=1_000_000,
                description="Local issue offset; reuse nextResultOffset with identical filters.",
            ),
        ] = 0,
        max_results: Annotated[
            int,
            Field(ge=1, le=500, description="Maximum issue devices returned."),
        ] = 100,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Diagnose offline, unhealthy, stale, or incomplete-peripheral devices.

        Each returned device includes explicit reason codes and its containing room/desk. A stale
        cutoff is only applied to Offline devices when the caller provides
        ``last_disconnection_before`` because Logitech defines ``lastSeen`` as the last
        disconnection event, not a heartbeat. Timestamps remain UTC and retain raw epoch values.

        Returns issue counts, reason counts, bounded issue details, and scan-completeness metadata.
        """
        try:
            scope = FetchScope(
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                page_size=page_size,
                max_pages=max_pages,
            )
            options = DeviceIssueOptions(
                include_offline=include_offline,
                include_warning=include_warning,
                include_error=include_error,
                include_peripheral_mismatches=include_peripheral_mismatches,
                last_disconnection_before=last_disconnection_before,
                result_offset=result_offset,
                max_results=max_results,
            )
            app, fetched, projection_fields = await _fetch_workflow(
                ctx,
                scope,
                (
                    ProjectionField.PLACE_INFO,
                    ProjectionField.PLACE_DEVICE,
                    ProjectionField.DEVICE_INFO,
                    ProjectionField.DEVICE_STATUS,
                ),
            )
            data = device_issues(fetched.places, options)
            return _workflow_result(
                app=app,
                fetched=fetched,
                projection=projection_fields,
                summary=f"Found {data['issueDeviceCount']} device(s) with selected issues.",
                data=data,
                response_format=response_format,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_get_occupancy_report",
        title="Get Logitech Sync occupancy report",
        annotations=_read_only_annotations(),
    )
    async def get_occupancy_report(
        only_occupied: Annotated[
            bool,
            Field(description="Return only rooms whose current occupancy is above zero."),
        ] = False,
        minimum_occupancy: Annotated[
            int,
            Field(ge=0, le=10000, description="Minimum current people count."),
        ] = 0,
        minimum_utilization_percent: Annotated[
            float | None,
            Field(
                ge=0,
                le=10000,
                description="Optional occupancy/seatCount percentage; excludes unknown capacity.",
            ),
        ] = None,
        unlicensed: Annotated[bool, Field(description="Include unlicensed rooms.")] = False,
        page_size: Annotated[int, Field(ge=1, le=1000, description="API page size.")] = 1000,
        max_pages: Annotated[int, Field(ge=1, le=50, description="Maximum pages followed.")] = 10,
        result_offset: Annotated[
            int,
            Field(
                ge=0,
                le=1_000_000,
                description="Local room offset; reuse nextResultOffset with identical filters.",
            ),
        ] = 0,
        max_results: Annotated[
            int,
            Field(ge=1, le=500, description="Maximum room rows returned."),
        ] = 100,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Report live room occupancy, known capacity, utilization, and over-capacity state.

        Logitech documents ``seatCount=0`` as unset, so this workflow marks capacity unknown and
        never divides by zero or labels such rooms over capacity. Results are sorted by current
        occupancy and can be filtered with caller-supplied thresholds.

        Returns bounded room rows and aggregate occupancy/capacity metrics. Live values may change.
        """
        try:
            scope = FetchScope(
                rooms=True,
                desks=False,
                unlicensed=unlicensed,
                page_size=page_size,
                max_pages=max_pages,
            )
            app, fetched, projection_fields = await _fetch_workflow(
                ctx,
                scope,
                (ProjectionField.PLACE_INFO, ProjectionField.PLACE_OCCUPANCY),
            )
            data = occupancy_report(
                fetched.places,
                only_occupied=only_occupied,
                minimum_occupancy=minimum_occupancy,
                minimum_utilization_percent=minimum_utilization_percent,
                max_results=max_results,
                result_offset=result_offset,
            )
            return _workflow_result(
                app=app,
                fetched=fetched,
                projection=projection_fields,
                summary=f"Reported occupancy for {data['matchingRoomCount']} matching room(s).",
                data=data,
                response_format=response_format,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_get_environment_report",
        title="Get Logitech Sync environment report",
        annotations=_read_only_annotations(),
    )
    async def get_environment_report(
        metric: Annotated[
            SensorMetric | None,
            Field(description="Optional sensor metric to filter (for example co2 or temperature)."),
        ] = None,
        minimum: Annotated[
            float | None,
            Field(
                allow_inf_nan=False,
                description="Optional finite inclusive minimum for the selected metric.",
            ),
        ] = None,
        maximum: Annotated[
            float | None,
            Field(
                allow_inf_nan=False,
                description="Optional finite inclusive maximum for the selected metric.",
            ),
        ] = None,
        rooms: Annotated[bool, Field(description="Inspect room sensors.")] = True,
        desks: Annotated[bool, Field(description="Inspect desk sensors.")] = True,
        unlicensed: Annotated[bool, Field(description="Include unlicensed places.")] = False,
        page_size: Annotated[int, Field(ge=1, le=1000, description="API page size.")] = 1000,
        max_pages: Annotated[int, Field(ge=1, le=50, description="Maximum pages followed.")] = 10,
        result_offset: Annotated[
            int,
            Field(
                ge=0,
                le=1_000_000,
                description="Local reading offset; reuse nextResultOffset with identical filters.",
            ),
        ] = 0,
        max_results: Annotated[
            int,
            Field(ge=1, le=500, description="Maximum sensor devices returned."),
        ] = 100,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Aggregate Spot/Rally Board sensor readings with explicit numeric filters.

        Supported measurements include CO2, pressure, temperature, humidity, TVOC, VOC index,
        PM10, PM2.5, and presence. The workflow never invents safety thresholds or labels readings
        dangerous; filtering only occurs when ``metric`` and caller-provided bounds are supplied.

        Returns device readings, UTC sample timestamps, per-metric min/max/average, and scan status.
        """
        try:
            scope = FetchScope(
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                page_size=page_size,
                max_pages=max_pages,
            )
            threshold = EnvironmentThreshold(metric=metric, minimum=minimum, maximum=maximum)
            app, fetched, projection_fields = await _fetch_workflow(
                ctx,
                scope,
                (
                    ProjectionField.PLACE_INFO,
                    ProjectionField.PLACE_DEVICE,
                    ProjectionField.DEVICE_INFO,
                    ProjectionField.DEVICE_SENSORS,
                ),
            )
            data = environment_report(
                fetched.places,
                threshold,
                max_results=max_results,
                result_offset=result_offset,
            )
            return _workflow_result(
                app=app,
                fetched=fetched,
                projection=projection_fields,
                summary=f"Found {data['sensorDeviceCount']} device(s) with matching sensor data.",
                data=data,
                response_format=response_format,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_get_coverage_report",
        title="Get Logitech Sync coverage report",
        annotations=_read_only_annotations(),
    )
    async def get_coverage_report(
        as_of: Annotated[
            date | None,
            Field(description="Point-in-time date (YYYY-MM-DD); defaults to today's UTC date."),
        ] = None,
        expiring_within_days: Annotated[
            int,
            Field(ge=0, le=3650, description="Horizon for classifying coverage as expiring."),
        ] = 90,
        include_without_expiration: Annotated[
            bool,
            Field(description="Include licenses/warranties with no returned expiration date."),
        ] = True,
        rooms: Annotated[bool, Field(description="Inspect room coverage.")] = True,
        desks: Annotated[bool, Field(description="Inspect desk coverage.")] = True,
        unlicensed: Annotated[bool, Field(description="Include unlicensed places.")] = False,
        page_size: Annotated[int, Field(ge=1, le=1000, description="API page size.")] = 1000,
        max_pages: Annotated[int, Field(ge=1, le=50, description="Maximum pages followed.")] = 10,
        result_offset: Annotated[
            int,
            Field(
                ge=0,
                le=1_000_000,
                description="Local coverage offset; reuse nextResultOffset with identical filters.",
            ),
        ] = 0,
        max_results: Annotated[
            int,
            Field(ge=1, le=500, description="Maximum coverage rows returned."),
        ] = 100,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Audit room/desk contracts, licenses, and device warranties at a given date.

        Rows are classified as expired, expiring, active, or unknown expiration. Supply ``as_of``
        for reproducible historical/evaluation queries; otherwise today's UTC date is used. Raw
        epoch timestamps and ISO forms are both retained.

        Returns status counts and chronologically sorted coverage rows. No renewal action occurs.
        """
        try:
            scope = FetchScope(
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                page_size=page_size,
                max_pages=max_pages,
            )
            options = CoverageOptions(
                as_of=as_of,
                expiring_within_days=expiring_within_days,
                include_without_expiration=include_without_expiration,
            )
            app, fetched, projection_fields = await _fetch_workflow(
                ctx,
                scope,
                (
                    ProjectionField.PLACE_INFO,
                    ProjectionField.PLACE_CONTRACT,
                    ProjectionField.PLACE_DEVICE,
                    ProjectionField.DEVICE_INFO,
                    ProjectionField.DEVICE_WARRANTY,
                ),
            )
            data = coverage_report(
                fetched.places,
                options,
                max_results=max_results,
                result_offset=result_offset,
            )
            return _workflow_result(
                app=app,
                fetched=fetched,
                projection=projection_fields,
                summary=(
                    f"Classified {data['matchingCoverageCount']} coverage item(s) as of "
                    f"{data['asOf']}."
                ),
                data=data,
                response_format=response_format,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    @server.tool(
        name="logitech_sync_list_network_inventory",
        title="List Logitech Sync network inventory",
        annotations=_read_only_annotations(),
    )
    async def list_network_inventory(
        query: Annotated[
            str | None,
            Field(
                min_length=1,
                max_length=300,
                description="Optional partial IP, MAC, hostname, device, or place text.",
            ),
        ] = None,
        interface_mode: Annotated[
            NetworkMode | None,
            Field(description="Optional wired/wireless interface mode filter."),
        ] = None,
        rooms: Annotated[bool, Field(description="Include room devices.")] = True,
        desks: Annotated[bool, Field(description="Include desk devices.")] = True,
        unlicensed: Annotated[bool, Field(description="Include unlicensed places.")] = False,
        page_size: Annotated[int, Field(ge=1, le=1000, description="API page size.")] = 1000,
        max_pages: Annotated[int, Field(ge=1, le=50, description="Maximum pages followed.")] = 10,
        result_offset: Annotated[
            int,
            Field(
                ge=0,
                le=1_000_000,
                description="Local device offset; reuse nextResultOffset with identical filters.",
            ),
        ] = 0,
        max_results: Annotated[
            int,
            Field(ge=1, le=500, description="Maximum network devices returned."),
        ] = 100,
        response_format: Annotated[
            ResponseFormat,
            Field(description="Text view returned alongside structured content."),
        ] = ResponseFormat.MARKDOWN,
        ctx: Context[ServerSession, AppContext] = None,  # type: ignore[assignment]
    ) -> Annotated[CallToolResult, SyncToolResult]:
        """Inventory reported device IPs, MACs, hostnames, and network interfaces.

        Search by network identifier, place, or device, and optionally filter by interface mode.
        Missing network fields remain absent rather than being invented because reporting varies by
        device model and firmware. This tool does not scan the network or change configuration.

        Returns bounded entries, interface-mode counts, and scan-completeness metadata.
        """
        try:
            scope = FetchScope(
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                page_size=page_size,
                max_pages=max_pages,
            )
            app, fetched, projection_fields = await _fetch_workflow(
                ctx,
                scope,
                (
                    ProjectionField.PLACE_INFO,
                    ProjectionField.PLACE_DEVICE,
                    ProjectionField.DEVICE_INFO,
                ),
            )
            data = network_inventory(
                fetched.places,
                query=query,
                interface_mode=interface_mode,
                max_results=max_results,
                result_offset=result_offset,
            )
            return _workflow_result(
                app=app,
                fetched=fetched,
                projection=projection_fields,
                summary=f"Found network data for {data['networkDeviceCount']} device(s).",
                data=data,
                response_format=response_format,
            )
        except (LogitechSyncError, ValidationError) as error:
            raise _tool_error(error) from error

    _forbid_unknown_tool_arguments(server)
    return server


def _forbid_unknown_tool_arguments(server: FastMCP) -> None:
    """Make MCP 1.x tool inputs strict and publish that constraint in JSON Schema.

    FastMCP 1.x builds an internal Pydantic model for every decorated function, but its
    default model configuration silently ignores unexpected arguments. That is unsafe for
    agent-generated calls because a typo can otherwise look successful while changing the
    requested operation. Rebuild each generated model with ``extra='forbid'`` and refresh the
    already-cached input schema so clients also see ``additionalProperties: false``.
    """
    for tool in server._tool_manager._tools.values():  # type: ignore[attr-defined]
        argument_model = tool.fn_metadata.arg_model
        argument_model.model_config = ConfigDict(
            **argument_model.model_config,
            extra="forbid",
        )
        argument_model.model_rebuild(force=True)
        tool.parameters = argument_model.model_json_schema(by_alias=True)


async def _fetch_workflow(
    ctx: Context[ServerSession, AppContext],
    scope: FetchScope,
    projection: Sequence[ProjectionField],
) -> tuple[AppContext, FetchResult, list[str]]:
    app = _app_context(ctx)
    normalized_projection = app.client.normalize_projection(projection)
    await ctx.report_progress(progress=0.0, total=1.0, message="Fetching Logitech Sync inventory")
    fetched = await app.client.get_all_places(
        rooms=scope.rooms,
        desks=scope.desks,
        unlicensed=scope.unlicensed,
        projection=projection,
        page_size=scope.page_size,
        max_pages=scope.max_pages,
    )
    await ctx.report_progress(progress=1.0, total=1.0, message="Inventory fetch complete")
    return app, fetched, normalized_projection or []


def _workflow_result(
    *,
    app: AppContext,
    fetched: FetchResult,
    projection: list[str],
    summary: str,
    data: dict[str, Any],
    response_format: ResponseFormat,
) -> CallToolResult:
    matched_count = _first_int(
        data,
        (
            "matchedCount",
            "placeCount",
            "issueDeviceCount",
            "matchingRoomCount",
            "sensorDeviceCount",
            "matchingCoverageCount",
            "networkDeviceCount",
        ),
    )
    returned_count = _first_int(data, ("returnedCount",))
    locally_truncated = bool(data.get("truncated", False))
    partial_reasons = list(fetched.partial_reasons)
    if locally_truncated:
        next_result_offset = data.get("nextResultOffset")
        if isinstance(next_result_offset, int) and not isinstance(next_result_offset, bool):
            partial_reasons.append(
                "Workflow details are windowed; repeat the same filters with "
                f"result_offset={next_result_offset} to continue."
            )
        else:
            partial_reasons.append(
                "Workflow details are a local result window selected by result_offset/max_results."
            )
    result = SyncToolResult(
        summary=summary,
        data=data,
        meta=ResultMeta(
            organization_id=app.settings.org_id,
            fetched_pages=fetched.fetched_pages,
            fetched_items=len(fetched.places),
            matched_count=matched_count,
            returned_count=returned_count,
            next_continuation=fetched.next_continuation,
            complete=fetched.complete,
            truncated=locally_truncated,
            partial_reasons=partial_reasons,
            projection=projection,
            cache_hits=fetched.cache_hits,
        ),
    )
    return build_call_tool_result(
        result,
        response_format=response_format,
        allow_truncation=True,
    )


def _app_context(ctx: Context[ServerSession, AppContext] | None) -> AppContext:
    if ctx is None:  # pragma: no cover - only possible when bypassing FastMCP injection
        raise ToolError("MCP request context is unavailable.")
    return ctx.request_context.lifespan_context


def _tool_error(error: LogitechSyncError | ValidationError) -> ToolError:
    if isinstance(error, ValidationError):
        messages = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors(include_url=False, include_context=False)
        )
        return ToolError(f"Invalid tool parameters: {messages}")
    return ToolError(str(error))


def _first_int(data: dict[str, Any], keys: Sequence[str]) -> int | None:
    for key in keys:
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


mcp = build_server()


def main() -> None:
    """Run the local MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
