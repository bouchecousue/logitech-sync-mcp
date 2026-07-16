"""Pydantic and enum models shared by tools and workflows."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ResponseFormat(StrEnum):
    """Text representation returned alongside structured MCP content."""

    MARKDOWN = "markdown"
    JSON = "json"


class DetailLevel(StrEnum):
    """Amount of raw API detail included in item lists."""

    CONCISE = "concise"
    DETAILED = "detailed"


class ProjectionField(StrEnum):
    """Fields accepted by the Logitech Sync ``projection`` query parameter."""

    PLACE_INFO = "place.info"
    PLACE_OCCUPANCY = "place.occupancy"
    PLACE_CONTRACT = "place.contract"
    PLACE_DEVICE = "place.device"
    DEVICE_INFO = "place.device.info"
    DEVICE_STATUS = "place.device.status"
    DEVICE_SENSORS = "place.device.sensors"
    DEVICE_WARRANTY = "place.device.warranty"


class PlaceType(StrEnum):
    """Known place types."""

    ROOM = "Room"
    DESK = "Desk"


class SearchTarget(StrEnum):
    """Entity types searched by the inventory search workflow."""

    ANY = "any"
    PLACE = "place"
    DEVICE = "device"


class DeviceType(StrEnum):
    """Known Logitech Sync device families."""

    LOGITECH = "Logitech"
    COMPUTER = "Computer"
    GENERIC = "Generic"


class DeviceStatus(StrEnum):
    """Connection/use states returned by Logitech Sync."""

    OFFLINE = "Offline"
    ONLINE = "Online"
    IN_USE = "InUse"


class HealthStatus(StrEnum):
    """Health states returned by Logitech Sync."""

    NO_ISSUES = "NoIssues"
    WARNING = "Warning"
    ERROR = "Error"


class SensorMetric(StrEnum):
    """Environmental measurement keys exposed by compatible devices."""

    CO2 = "co2"
    PRESSURE = "pressure"
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    TVOC = "tvoc"
    VOC_INDEX = "vocIndex"
    PM10 = "pm10"
    PM25 = "pm25"
    PRESENCE = "presence"


class NetworkMode(StrEnum):
    """Network interface modes documented by Logitech Sync."""

    AUTO = "auto"
    DHCP = "dhcp"
    MANUAL = "manual"
    NONE = "none"


class StrictInputModel(BaseModel):
    """Base for cross-field validation performed inside flat-schema tools."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FetchScope(StrictInputModel):
    """Validated scope shared by multi-page workflows."""

    rooms: bool = True
    desks: bool = True
    unlicensed: bool = False
    page_size: int = Field(default=1000, ge=1, le=1000)
    max_pages: int = Field(default=10, ge=1, le=50)

    @model_validator(mode="after")
    def require_place_type(self) -> FetchScope:
        if not self.rooms and not self.desks:
            raise ValueError("at least one of rooms or desks must be true")
        return self


class EnvironmentThreshold(StrictInputModel):
    """Validated optional threshold range for one sensor metric."""

    metric: SensorMetric | None = None
    minimum: float | None = Field(default=None, allow_inf_nan=False)
    maximum: float | None = Field(default=None, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_threshold(self) -> EnvironmentThreshold:
        if (self.minimum is not None or self.maximum is not None) and self.metric is None:
            raise ValueError("metric is required when minimum or maximum is set")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum cannot be greater than maximum")
        return self


class ApiPlace(BaseModel):
    """Tolerant representation of a projection-dependent place response."""

    model_config = ConfigDict(extra="allow")

    id: str
    type: PlaceType | None = None
    name: str | None = None
    group: str | None = None
    location: str | None = None
    seatCount: int | None = None
    occupancy: int | None = None
    contract: dict[str, Any] | None = None
    license: str | None = None
    devices: list[dict[str, Any]] | None = None
    createdAt: int | None = None


class ResultMeta(BaseModel):
    """Consistent metadata returned by every tool."""

    organization_id: str | None = None
    fetched_pages: int = 0
    fetched_items: int = 0
    matched_count: int | None = None
    returned_count: int | None = None
    next_continuation: str | None = None
    complete: bool = True
    truncated: bool = False
    partial_reasons: list[str] = Field(default_factory=list)
    projection: list[str] | None = None
    cache_hits: int = 0


class SyncToolResult(BaseModel):
    """Structured output envelope shared by all Logitech Sync tools."""

    ok: bool = True
    summary: str
    data: dict[str, Any]
    meta: ResultMeta = Field(default_factory=ResultMeta)


class InventorySearchOptions(StrictInputModel):
    """Validated filters for inventory search."""

    query: str = Field(min_length=1, max_length=300)
    target: SearchTarget = SearchTarget.ANY
    place_type: PlaceType | None = None
    device_type: DeviceType | None = None
    device_status: DeviceStatus | None = None
    health_status: HealthStatus | None = None
    result_offset: int = Field(default=0, ge=0, le=1_000_000)
    max_results: int = Field(default=50, ge=1, le=250)


class DeviceIssueOptions(StrictInputModel):
    """Validated issue categories and cutoff for device diagnostics."""

    include_offline: bool = True
    include_warning: bool = True
    include_error: bool = True
    include_peripheral_mismatches: bool = True
    last_disconnection_before: datetime | None = None
    result_offset: int = Field(default=0, ge=0, le=1_000_000)
    max_results: int = Field(default=100, ge=1, le=500)

    @model_validator(mode="after")
    def require_issue_category(self) -> DeviceIssueOptions:
        if not any(
            (
                self.include_offline,
                self.include_warning,
                self.include_error,
                self.include_peripheral_mismatches,
                self.last_disconnection_before is not None,
            )
        ):
            raise ValueError(
                "enable at least one issue category or provide last_disconnection_before"
            )
        return self


class CoverageOptions(StrictInputModel):
    """Validated point-in-time options for contract and warranty reporting."""

    as_of: date | None = None
    expiring_within_days: int = Field(default=90, ge=0, le=3650)
    include_without_expiration: bool = True
