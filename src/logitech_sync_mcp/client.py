"""Async, rate-limited mTLS client for the Logitech Sync Cloud API."""

from __future__ import annotations

import asyncio
import json
import math
import random
import ssl
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import certifi
import httpx

from logitech_sync_mcp.config import Settings
from logitech_sync_mcp.errors import ApiError, ConfigurationError, PaginationError
from logitech_sync_mcp.models import ProjectionField

RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})
MAX_RETRY_SLEEP_SECONDS = 60.0
MAX_CACHE_ENTRIES = 256
DEVICE_CHILD_PROJECTIONS = frozenset(
    {
        ProjectionField.DEVICE_INFO.value,
        ProjectionField.DEVICE_STATUS.value,
        ProjectionField.DEVICE_SENSORS.value,
        ProjectionField.DEVICE_WARRANTY.value,
    }
)
DEFAULT_PROJECTION = (
    ProjectionField.PLACE_INFO.value,
    ProjectionField.PLACE_OCCUPANCY.value,
    ProjectionField.PLACE_DEVICE.value,
    ProjectionField.DEVICE_INFO.value,
    ProjectionField.DEVICE_STATUS.value,
)

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class PlacesPage:
    """One page returned by the Logitech Sync API."""

    places: list[dict[str, Any]]
    continuation: str | None
    cache_hit: bool = False


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Bounded result of following Logitech continuation cursors."""

    places: list[dict[str, Any]]
    fetched_pages: int
    cache_hits: int
    next_continuation: str | None
    complete: bool
    partial_reasons: list[str]


@dataclass(slots=True)
class _CacheEntry:
    expires_at: float
    page: PlacesPage


class _RateLimiter:
    """Serialize attempts and keep a conservative sustained one-request/second rate."""

    def __init__(self, minimum_interval: float, *, sleep: Sleep) -> None:
        self._minimum_interval = minimum_interval
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_started_at: float | None = None

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._last_started_at is not None:
                delay = self._minimum_interval - (now - self._last_started_at)
                if delay > 0:
                    await self._sleep(delay)
            self._last_started_at = time.monotonic()


class LogitechSyncClient:
    """Client for the sole read-only endpoint in Sync Cloud API 0.1.4."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
        random_value: Callable[[], float] = random.random,
    ) -> None:
        self.settings = settings
        self._http_client = http_client
        self._owns_http_client = http_client is None
        self._sleep = sleep
        self._random_value = random_value
        self._rate_limiter = _RateLimiter(
            settings.min_request_interval_seconds,
            sleep=sleep,
        )
        self._cache: dict[tuple[tuple[str, str], ...], _CacheEntry] = {}
        self._cache_lock = asyncio.Lock()
        self._fixture_places: list[dict[str, Any]] | None = None
        self._fixture_unlicensed_ids: set[str] = set()

    async def close(self) -> None:
        """Close the shared HTTP client owned by this instance."""
        if self._owns_http_client and self._http_client is not None:
            await self._http_client.aclose()
        self._http_client = None

    @staticmethod
    def normalize_projection(
        projection: Sequence[ProjectionField | str] | None,
    ) -> list[str] | None:
        """Validate projection values and add the required device parent field."""
        if projection is None:
            return None

        allowed = {field.value for field in ProjectionField}
        normalized: list[str] = []
        for raw_field in projection:
            field = raw_field.value if isinstance(raw_field, ProjectionField) else str(raw_field)
            if field not in allowed:
                accepted = ", ".join(sorted(allowed))
                raise ApiError(f"Unknown projection field '{field}'. Accepted values: {accepted}.")
            if field not in normalized:
                normalized.append(field)

        if any(field in DEVICE_CHILD_PROJECTIONS for field in normalized):
            if ProjectionField.PLACE_DEVICE.value not in normalized:
                first_child = min(
                    normalized.index(field)
                    for field in normalized
                    if field in DEVICE_CHILD_PROJECTIONS
                )
                normalized.insert(first_child, ProjectionField.PLACE_DEVICE.value)
        return normalized

    async def get_places_page(
        self,
        *,
        continuation: str | None = None,
        limit: int = 1000,
        rooms: bool = True,
        desks: bool = True,
        unlicensed: bool = False,
        projection: Sequence[ProjectionField | str] | None = None,
        use_cache: bool = True,
    ) -> PlacesPage:
        """Fetch one page while preserving the API's opaque continuation cursor."""
        if not rooms and not desks:
            raise ApiError("At least one of rooms or desks must be true.")
        if not 1 <= limit <= 1000:
            raise ApiError("limit must be between 1 and 1000.")

        normalized_projection = self.normalize_projection(projection)
        params: dict[str, str] = {
            "limit": str(limit),
            "rooms": str(rooms).lower(),
            "desks": str(desks).lower(),
            "unlicensed": str(unlicensed).lower(),
        }
        if continuation is not None:
            params["continuation"] = continuation
        if normalized_projection is not None:
            params["projection"] = ",".join(normalized_projection)

        cache_key = tuple(sorted(params.items()))
        if use_cache:
            cached = await self._get_cached(cache_key)
            if cached is not None:
                return replace(cached, cache_hit=True)

        if self.settings.fixture_file is not None:
            page = await self._get_fixture_page(
                continuation=continuation,
                limit=limit,
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                projection=normalized_projection,
            )
        else:
            page = await self._get_remote_page(params)

        if use_cache:
            await self._set_cached(cache_key, page)
        return page

    async def get_all_places(
        self,
        *,
        rooms: bool = True,
        desks: bool = True,
        unlicensed: bool = False,
        projection: Sequence[ProjectionField | str] | None = None,
        page_size: int = 1000,
        max_pages: int = 10,
        continuation: str | None = None,
    ) -> FetchResult:
        """Follow at most ``max_pages`` cursors and detect cursor loops."""
        if not 1 <= max_pages <= 50:
            raise ApiError("max_pages must be between 1 and 50.")

        places: list[dict[str, Any]] = []
        cursor = continuation
        seen_cursors: set[str] = set()
        cache_hits = 0

        for page_number in range(1, max_pages + 1):
            if cursor is not None:
                if cursor in seen_cursors:
                    raise PaginationError(
                        "Logitech Sync returned a repeated continuation cursor. Pagination was "
                        "stopped to prevent a request loop. Retry later or use list_places with "
                        "the last known cursor."
                    )
                seen_cursors.add(cursor)

            page = await self.get_places_page(
                continuation=cursor,
                limit=page_size,
                rooms=rooms,
                desks=desks,
                unlicensed=unlicensed,
                projection=projection,
            )
            places.extend(page.places)
            cache_hits += int(page.cache_hit)
            cursor = page.continuation
            if cursor is None:
                return FetchResult(
                    places=places,
                    fetched_pages=page_number,
                    cache_hits=cache_hits,
                    next_continuation=None,
                    complete=True,
                    partial_reasons=[],
                )

        return FetchResult(
            places=places,
            fetched_pages=max_pages,
            cache_hits=cache_hits,
            next_continuation=cursor,
            complete=cursor is None,
            partial_reasons=(
                []
                if cursor is None
                else [
                    f"Stopped after max_pages={max_pages}; pass next_continuation to "
                    "logitech_sync_list_places or increase max_pages."
                ]
            ),
        )

    async def _get_remote_page(self, params: Mapping[str, str]) -> PlacesPage:
        self.settings.validate_runtime(require_credentials=self._owns_http_client)
        if not self.settings.org_id:
            raise ConfigurationError("LOGITECH_SYNC_ORG_ID is required.")
        client = await self._ensure_http_client()
        path = f"/org/{quote(self.settings.org_id, safe='')}/place"

        response: httpx.Response | None = None
        for attempt in range(self.settings.max_retries + 1):
            await self._rate_limiter.wait()
            try:
                response = await client.get(path, params=params)
            except httpx.TimeoutException as error:
                if attempt < self.settings.max_retries:
                    await self._sleep(self._backoff_seconds(attempt, None))
                    continue
                raise ApiError(
                    "The Logitech Sync API timed out after retries. Try again later or reduce "
                    "the requested projection."
                ) from error
            except httpx.TransportError as error:
                if attempt < self.settings.max_retries:
                    await self._sleep(self._backoff_seconds(attempt, None))
                    continue
                raise ApiError(
                    "Could not establish the verified mTLS connection to Logitech Sync. Check "
                    "the API server, network, certificate/key paths, key permissions, and that "
                    "the certificate is active."
                ) from error

            if (
                response.status_code in RETRYABLE_STATUS_CODES
                and attempt < self.settings.max_retries
            ):
                retry_delay = self._backoff_seconds(attempt, response.headers.get("Retry-After"))
                if retry_delay > MAX_RETRY_SLEEP_SECONDS:
                    raise ApiError(
                        "Logitech Sync requested a retry delay longer than 60 seconds. No early "
                        "retry was sent; wait for the Retry-After period before calling again."
                    )
                await self._sleep(retry_delay)
                continue
            break

        if response is None:  # pragma: no cover - defensive; loop always sets or raises
            raise ApiError("The Logitech Sync request did not produce a response.")
        self._raise_for_status(response)

        try:
            payload = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
            raise ApiError(
                "Logitech Sync returned a non-JSON response. Retry later; the response body was "
                "not exposed for safety."
            ) from error
        return self._parse_page(payload)

    async def _ensure_http_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client

        try:
            ssl_context = ssl.create_default_context(
                cafile=str(self.settings.ca_file or certifi.where())
            )
            ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
            ssl_context.load_cert_chain(
                certfile=str(self.settings.cert_file),
                keyfile=str(self.settings.key_file),
            )
        except (OSError, ssl.SSLError) as error:
            raise ConfigurationError(
                "Unable to load the Logitech Sync mTLS certificate and private key. Verify the "
                "PEM files form a pair, are readable by the current user, and the key is not "
                "password-protected."
            ) from error

        timeout = httpx.Timeout(
            self.settings.timeout_seconds,
            connect=min(10.0, self.settings.timeout_seconds),
        )
        self._http_client = httpx.AsyncClient(
            base_url=self.settings.api_base_url,
            verify=ssl_context,
            timeout=timeout,
            trust_env=self.settings.trust_env,
            follow_redirects=False,
            headers={
                "Accept": "application/json",
                "User-Agent": "logitech-sync-mcp/0.1.0",
            },
        )
        return self._http_client

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status = response.status_code
        if status == 400:
            raise ApiError(
                "Logitech Sync rejected the query (400 Bad Request). Check limit, continuation, "
                "and projection values; nested device fields require place.device."
            )
        if status == 403:
            raise ApiError(
                "Logitech Sync denied access (403). Confirm the organization has a Select, "
                "Essential, or Sync Plus license and that the client certificate is active and "
                "not expired."
            )
        if status == 429:
            raise ApiError(
                "Logitech Sync rate or daily quota is still exceeded after retries (429). Wait "
                "before retrying; the documented quota is 14,400 requests/day and 1 request/sec "
                "sustained."
            )
        if 300 <= status < 400:
            raise ApiError(
                "Logitech Sync returned a redirect. It was not followed so the client certificate "
                "cannot be disclosed to another host. Verify LOGITECH_SYNC_API_BASE_URL."
            )
        if status >= 500:
            raise ApiError(
                f"Logitech Sync returned a server error ({status}) after retries. Try again later."
            )
        if status < 200 or status >= 300:
            raise ApiError(
                f"Logitech Sync returned unexpected HTTP status {status}. Check the API server "
                "and organization configuration."
            )

    @staticmethod
    def _parse_page(payload: Any) -> PlacesPage:
        if not isinstance(payload, dict) or not isinstance(payload.get("places"), list):
            raise ApiError(
                "Logitech Sync returned an invalid page: expected an object containing a places "
                "array. Retry later or update the MCP server if the API schema changed."
            )
        places: list[dict[str, Any]] = []
        for item in payload["places"]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ApiError(
                    "Logitech Sync returned a place without a string id. The response was not "
                    "exposed; retry later or check for an API schema change."
                )
            places.append(dict(item))
        continuation = payload.get("continuation")
        if continuation is not None and not isinstance(continuation, str):
            raise ApiError("Logitech Sync returned a non-string continuation cursor.")
        return PlacesPage(places=places, continuation=continuation)

    def _backoff_seconds(self, attempt: int, retry_after: str | None) -> float:
        parsed_retry_after = self._parse_retry_after(retry_after)
        if parsed_retry_after is not None:
            return max(parsed_retry_after, 0.0)
        return min((2**attempt) + (self._random_value() * 0.25), 30.0)

    @staticmethod
    def _parse_retry_after(value: str | None) -> float | None:
        if not value:
            return None
        try:
            seconds = float(value)
            return seconds if math.isfinite(seconds) else None
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                seconds = (parsed - datetime.now(UTC)).total_seconds()
                return seconds if math.isfinite(seconds) else None
            except (TypeError, ValueError, OverflowError):
                return None

    async def _get_cached(self, key: tuple[tuple[str, str], ...]) -> PlacesPage | None:
        if self.settings.cache_ttl_seconds <= 0:
            return None
        async with self._cache_lock:
            now = time.monotonic()
            self._purge_expired_cache_entries(now)
            entry = self._cache.get(key)
            if entry is None:
                return None
            return entry.page

    async def _set_cached(
        self,
        key: tuple[tuple[str, str], ...],
        page: PlacesPage,
    ) -> None:
        if self.settings.cache_ttl_seconds <= 0:
            return
        async with self._cache_lock:
            now = time.monotonic()
            self._purge_expired_cache_entries(now)
            self._cache[key] = _CacheEntry(
                expires_at=now + self.settings.cache_ttl_seconds,
                page=replace(page, cache_hit=False),
            )
            while len(self._cache) > MAX_CACHE_ENTRIES:
                oldest_key = min(
                    self._cache,
                    key=lambda cache_key: self._cache[cache_key].expires_at,
                )
                self._cache.pop(oldest_key)

    def _purge_expired_cache_entries(self, now: float) -> None:
        expired_keys = [key for key, entry in self._cache.items() if entry.expires_at <= now]
        for key in expired_keys:
            self._cache.pop(key, None)

    async def _load_fixture(self, path: Path) -> None:
        def load() -> Any:
            return json.loads(path.read_text(encoding="utf-8"))

        try:
            payload = await asyncio.to_thread(load)
        except (OSError, json.JSONDecodeError) as error:
            raise ConfigurationError(
                "The configured Logitech Sync fixture could not be read as JSON."
            ) from error
        if isinstance(payload, dict):
            raw_places = payload.get("places")
        else:
            raw_places = payload
        if not isinstance(raw_places, list):
            raise ConfigurationError("The fixture must contain a top-level places array.")

        places: list[dict[str, Any]] = []
        unlicensed_ids: set[str] = set()
        for item in raw_places:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ConfigurationError("Every fixture place must be an object with a string id.")
            copied = dict(item)
            if copied.pop("_unlicensed", False):
                unlicensed_ids.add(copied["id"])
            places.append(copied)
        self._fixture_places = places
        self._fixture_unlicensed_ids = unlicensed_ids

    async def _get_fixture_page(
        self,
        *,
        continuation: str | None,
        limit: int,
        rooms: bool,
        desks: bool,
        unlicensed: bool,
        projection: list[str] | None,
    ) -> PlacesPage:
        fixture_file = self.settings.fixture_file
        if fixture_file is None:  # pragma: no cover - guarded by caller
            raise ConfigurationError("Fixture mode is not configured.")
        self.settings.validate_runtime()
        if self._fixture_places is None:
            await self._load_fixture(fixture_file)
        assert self._fixture_places is not None

        filtered = [
            place
            for place in self._fixture_places
            if (rooms and place.get("type") == "Room") or (desks and place.get("type") == "Desk")
        ]
        if not unlicensed:
            filtered = [
                place for place in filtered if place["id"] not in self._fixture_unlicensed_ids
            ]

        offset = 0
        if continuation is not None:
            prefix = "fixture:"
            if not continuation.startswith(prefix):
                raise ApiError("Invalid fixture continuation cursor.")
            try:
                offset = int(continuation.removeprefix(prefix))
            except ValueError as error:
                raise ApiError("Invalid fixture continuation cursor.") from error
            if offset < 0:
                raise ApiError("Invalid fixture continuation cursor.")

        selected = filtered[offset : offset + limit]
        projected = [self._project_fixture_place(place, projection) for place in selected]
        next_offset = offset + len(selected)
        next_cursor = f"fixture:{next_offset}" if next_offset < len(filtered) else None
        return PlacesPage(places=projected, continuation=next_cursor)

    @staticmethod
    def _project_fixture_place(
        place: dict[str, Any],
        projection: list[str] | None,
    ) -> dict[str, Any]:
        """Approximate API projection behavior for deterministic tests/evaluations."""
        fields = list(DEFAULT_PROJECTION) if projection is None else projection
        result: dict[str, Any] = {"id": place["id"]}
        if ProjectionField.PLACE_INFO.value in fields:
            for key in ("type", "name", "group", "location", "seatCount", "createdAt"):
                if key in place:
                    result[key] = place[key]
        if ProjectionField.PLACE_OCCUPANCY.value in fields and "occupancy" in place:
            result["occupancy"] = place["occupancy"]
        if ProjectionField.PLACE_CONTRACT.value in fields:
            for key in ("contract", "license"):
                if key in place:
                    result[key] = place[key]

        if ProjectionField.PLACE_DEVICE.value in fields and isinstance(place.get("devices"), list):
            devices: list[dict[str, Any]] = []
            for device in place["devices"]:
                projected_device: dict[str, Any] = {"id": device["id"]}
                if ProjectionField.DEVICE_INFO.value in fields:
                    for key in (
                        "type",
                        "name",
                        "version",
                        "serial",
                        "peripherals",
                        "network",
                        "createdAt",
                    ):
                        if key in device:
                            projected_device[key] = device[key]
                if ProjectionField.DEVICE_STATUS.value in fields:
                    for key in ("status", "healthStatus", "lastSeen"):
                        if key in device:
                            projected_device[key] = device[key]
                if ProjectionField.DEVICE_SENSORS.value in fields and "sensors" in device:
                    projected_device["sensors"] = device["sensors"]
                if ProjectionField.DEVICE_WARRANTY.value in fields and "warranty" in device:
                    projected_device["warranty"] = device["warranty"]
                devices.append(projected_device)
            result["devices"] = devices
        return result
