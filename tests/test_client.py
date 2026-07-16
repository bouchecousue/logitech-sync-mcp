"""Offline tests for the Logitech Sync API client and fixture adapter."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

import logitech_sync_mcp.client as client_module
from logitech_sync_mcp.client import MAX_CACHE_ENTRIES, LogitechSyncClient, PlacesPage
from logitech_sync_mcp.config import Settings
from logitech_sync_mcp.errors import ApiError, ConfigurationError, PaginationError
from logitech_sync_mcp.models import ProjectionField


def make_settings(**overrides: object) -> Settings:
    """Return deterministic settings that never load local credentials or .env."""
    values: dict[str, object] = {
        "org_id": "organization+test",
        "api_base_url": "https://sync.example.test/v1",
        "cache_ttl_seconds": 0,
        "max_retries": 0,
        "min_request_interval_seconds": 1,
        "trust_env": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def write_fixture(tmp_path: Path, places: list[dict[str, Any]]) -> Path:
    fixture_file = tmp_path / "places.json"
    fixture_file.write_text(json.dumps({"places": places}), encoding="utf-8")
    return fixture_file


async def unexpected_sleep(seconds: float) -> None:
    raise AssertionError(f"unexpected sleep of {seconds} seconds")


def test_projection_none_preserves_api_default() -> None:
    assert LogitechSyncClient.normalize_projection(None) is None


def test_projection_deduplicates_and_inserts_device_parent_before_first_child() -> None:
    projection = LogitechSyncClient.normalize_projection(
        [
            ProjectionField.PLACE_INFO,
            ProjectionField.DEVICE_STATUS,
            ProjectionField.DEVICE_SENSORS.value,
            ProjectionField.DEVICE_STATUS.value,
        ]
    )

    assert projection == [
        "place.info",
        "place.device",
        "place.device.status",
        "place.device.sensors",
    ]


def test_projection_keeps_an_explicit_device_parent_position() -> None:
    projection = LogitechSyncClient.normalize_projection(
        [ProjectionField.DEVICE_WARRANTY, ProjectionField.PLACE_DEVICE]
    )

    assert projection == ["place.device.warranty", "place.device"]


def test_projection_rejects_unknown_field_with_actionable_choices() -> None:
    with pytest.raises(ApiError, match=r"Unknown projection field 'place.secret'.*place.info"):
        LogitechSyncClient.normalize_projection(["place.secret"])


@pytest.mark.asyncio
async def test_fixture_filters_types_and_unlicensed_places_and_paginates(tmp_path: Path) -> None:
    fixture_file = write_fixture(
        tmp_path,
        [
            {"id": "room-1", "type": "Room", "name": "Room 1"},
            {
                "id": "room-unlicensed",
                "type": "Room",
                "name": "Training",
                "_unlicensed": True,
            },
            {"id": "desk-1", "type": "Desk", "name": "Desk 1"},
        ],
    )
    client = LogitechSyncClient(
        make_settings(fixture_file=fixture_file),
        sleep=unexpected_sleep,
    )

    licensed_rooms = await client.get_places_page(rooms=True, desks=False, unlicensed=False)
    first_page = await client.get_places_page(
        rooms=True,
        desks=False,
        unlicensed=True,
        limit=1,
    )
    second_page = await client.get_places_page(
        rooms=True,
        desks=False,
        unlicensed=True,
        limit=1,
        continuation=first_page.continuation,
    )
    desks = await client.get_places_page(rooms=False, desks=True)

    assert [place["id"] for place in licensed_rooms.places] == ["room-1"]
    assert [place["id"] for place in first_page.places] == ["room-1"]
    assert first_page.continuation == "fixture:1"
    assert [place["id"] for place in second_page.places] == ["room-unlicensed"]
    assert second_page.continuation is None
    assert [place["id"] for place in desks.places] == ["desk-1"]


@pytest.mark.asyncio
async def test_fixture_projection_only_exposes_requested_nested_fields(tmp_path: Path) -> None:
    fixture_file = write_fixture(
        tmp_path,
        [
            {
                "id": "room-1",
                "type": "Room",
                "name": "Room 1",
                "occupancy": 3,
                "contract": {"service": "SelectRoom"},
                "devices": [
                    {
                        "id": "spot-1",
                        "type": "Logitech",
                        "name": "Spot",
                        "status": "Online",
                        "sensors": {"co2": 650},
                        "warranty": {"type": "StandardWarranty"},
                    }
                ],
            }
        ],
    )
    client = LogitechSyncClient(make_settings(fixture_file=fixture_file))

    page = await client.get_places_page(projection=[ProjectionField.DEVICE_SENSORS])

    assert page.places == [
        {
            "id": "room-1",
            "devices": [{"id": "spot-1", "sensors": {"co2": 650}}],
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", ["remote-cursor", "fixture:not-an-integer", "fixture:-1"])
async def test_fixture_rejects_invalid_continuation(tmp_path: Path, cursor: str) -> None:
    fixture_file = write_fixture(tmp_path, [{"id": "room-1", "type": "Room"}])
    client = LogitechSyncClient(make_settings(fixture_file=fixture_file))

    with pytest.raises(ApiError, match="Invalid fixture continuation cursor"):
        await client.get_places_page(continuation=cursor)


@pytest.mark.asyncio
async def test_invalid_fixture_json_is_a_safe_configuration_error(tmp_path: Path) -> None:
    fixture_file = tmp_path / "places.json"
    fixture_file.write_text("not JSON", encoding="utf-8")
    client = LogitechSyncClient(make_settings(fixture_file=fixture_file))

    with pytest.raises(ConfigurationError, match="could not be read as JSON"):
        await client.get_places_page()


@pytest.mark.asyncio
async def test_cache_reuses_identical_page_until_ttl_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr(client_module.time, "monotonic", lambda: clock[0])
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"places": [{"id": "room-1"}]})

    settings = make_settings(cache_ttl_seconds=10)
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client, sleep=unexpected_sleep)

        first = await client.get_places_page(limit=25)
        clock[0] = 105.0
        cached = await client.get_places_page(limit=25)
        clock[0] = 111.0
        refreshed = await client.get_places_page(limit=25)

    assert calls == 2
    assert first.cache_hit is False
    assert cached.cache_hit is True
    assert refreshed.cache_hit is False


@pytest.mark.asyncio
async def test_cache_purges_expired_pages_opportunistically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr(client_module.time, "monotonic", lambda: clock[0])
    client = LogitechSyncClient(make_settings(cache_ttl_seconds=10))
    expired_key = (("continuation", "expired"),)
    live_key = (("continuation", "live"),)

    await client._set_cached(expired_key, PlacesPage(places=[], continuation=None))
    clock[0] = 111.0
    await client._set_cached(live_key, PlacesPage(places=[], continuation=None))

    assert expired_key not in client._cache
    assert live_key in client._cache


@pytest.mark.asyncio
async def test_cache_never_exceeds_bounded_page_count() -> None:
    client = LogitechSyncClient(make_settings(cache_ttl_seconds=60))

    for index in range(MAX_CACHE_ENTRIES + 5):
        key = (("continuation", str(index)),)
        await client._set_cached(
            key,
            PlacesPage(places=[{"id": f"room-{index}"}], continuation=None),
        )

    assert len(client._cache) == MAX_CACHE_ENTRIES
    assert (("continuation", "0"),) not in client._cache
    assert (("continuation", str(MAX_CACHE_ENTRIES + 4)),) in client._cache


@pytest.mark.asyncio
async def test_explicit_cache_bypass_always_performs_a_fresh_request() -> None:
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(200, json={"places": [{"id": "room-1"}]})

    settings = make_settings(cache_ttl_seconds=60)
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client)
        client._rate_limiter.wait = AsyncMock()
        first = await client.get_places_page(limit=1, projection=[], use_cache=False)
        second = await client.get_places_page(limit=1, projection=[], use_cache=False)

    assert request_count == 2
    assert first.cache_hit is False
    assert second.cache_hit is False
    assert client._cache == {}


@pytest.mark.asyncio
async def test_mock_transport_receives_encoded_org_and_query_parameters() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"places": [{"id": "room-1"}], "continuation": "opaque+/="},
        )

    settings = make_settings()
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client, sleep=unexpected_sleep)
        page = await client.get_places_page(
            continuation="cursor+/=",
            limit=37,
            rooms=True,
            desks=False,
            unlicensed=True,
            projection=[ProjectionField.DEVICE_STATUS],
        )

    assert page.continuation == "opaque+/="
    assert len(requests) == 1
    request = requests[0]
    assert request.url.path == "/v1/org/organization+test/place"
    assert request.url.raw_path.startswith(b"/v1/org/organization%2Btest/place?")
    assert dict(request.url.params) == {
        "continuation": "cursor+/=",
        "limit": "37",
        "rooms": "true",
        "desks": "false",
        "unlicensed": "true",
        "projection": "place.device,place.device.status",
    }


@pytest.mark.asyncio
async def test_get_all_places_follows_opaque_continuation_to_completion() -> None:
    seen_cursors: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params.get("continuation")
        seen_cursors.append(cursor)
        if cursor is None:
            return httpx.Response(
                200,
                json={"places": [{"id": "room-1"}], "continuation": "opaque+/="},
            )
        assert cursor == "opaque+/="
        return httpx.Response(200, json={"places": [{"id": "desk-1"}]})

    settings = make_settings()
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client)
        client._rate_limiter.wait = AsyncMock()
        result = await client.get_all_places(page_size=1, max_pages=3)

    assert seen_cursors == [None, "opaque+/="]
    assert [place["id"] for place in result.places] == ["room-1", "desk-1"]
    assert result.fetched_pages == 2
    assert result.next_continuation is None
    assert result.complete is True
    assert result.partial_reasons == []


@pytest.mark.asyncio
async def test_get_all_places_reports_bounded_partial_result() -> None:
    async def scripted_page(**kwargs: Any) -> PlacesPage:
        cursor = kwargs["continuation"]
        number = 1 if cursor is None else 2
        return PlacesPage(
            places=[{"id": f"room-{number}"}],
            continuation=f"cursor-{number}",
        )

    client = LogitechSyncClient(make_settings())
    client.get_places_page = scripted_page  # type: ignore[method-assign]

    result = await client.get_all_places(page_size=1, max_pages=2)

    assert [place["id"] for place in result.places] == ["room-1", "room-2"]
    assert result.fetched_pages == 2
    assert result.next_continuation == "cursor-2"
    assert result.complete is False
    assert result.partial_reasons == [
        "Stopped after max_pages=2; pass next_continuation to "
        "logitech_sync_list_places or increase max_pages."
    ]


@pytest.mark.asyncio
async def test_get_all_places_stops_before_requesting_a_repeated_cursor() -> None:
    calls = 0

    async def looping_page(**kwargs: Any) -> PlacesPage:
        nonlocal calls
        calls += 1
        return PlacesPage(places=[{"id": f"room-{calls}"}], continuation="loop")

    client = LogitechSyncClient(make_settings())
    client.get_places_page = looping_page  # type: ignore[method-assign]

    with pytest.raises(PaginationError, match="repeated continuation cursor"):
        await client.get_all_places(max_pages=10)

    assert calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "400 Bad Request"),
        (403, r"denied access \(403\)"),
        (429, r"quota is still exceeded after retries \(429\)"),
    ],
)
async def test_http_errors_are_safe_and_actionable(status: int, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="sensitive upstream response")

    settings = make_settings(max_retries=0)
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client)

        with pytest.raises(ApiError, match=message) as caught:
            await client.get_places_page()

    assert "sensitive upstream response" not in str(caught.value)


@pytest.mark.asyncio
async def test_retryable_statuses_use_retry_after_then_exponential_backoff() -> None:
    responses = [
        (429, {"Retry-After": "2"}, None),
        (503, {}, None),
        (200, {}, {"places": [{"id": "room-1"}]}),
    ]
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        status, headers, payload = responses.pop(0)
        return httpx.Response(status, headers=headers, json=payload)

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    settings = make_settings(max_retries=2)
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(
            settings,
            http_client=http_client,
            sleep=record_sleep,
            random_value=lambda: 0,
        )
        client._rate_limiter.wait = AsyncMock()
        page = await client.get_places_page()

    assert page.places == [{"id": "room-1"}]
    assert responses == []
    assert sleeps == [2.0, 2.0]
    assert client._rate_limiter.wait.await_count == 3


@pytest.mark.asyncio
async def test_long_retry_after_is_never_retried_early() -> None:
    request_count = 0
    sleep = AsyncMock()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(429, headers={"Retry-After": "120"})

    settings = make_settings(max_retries=2)
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client, sleep=sleep)
        client._rate_limiter.wait = AsyncMock()

        with pytest.raises(ApiError, match="No early retry was sent"):
            await client.get_places_page()

    assert request_count == 1
    sleep.assert_not_awaited()


def test_non_finite_retry_after_is_treated_as_invalid() -> None:
    assert LogitechSyncClient._parse_retry_after("NaN") is None
    assert LogitechSyncClient._parse_retry_after("Infinity") is None


@pytest.mark.asyncio
async def test_timeout_is_retried_and_can_recover() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("simulated timeout", request=request)
        return httpx.Response(200, json={"places": [{"id": "room-1"}]})

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    settings = make_settings(max_retries=1)
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(
            settings,
            http_client=http_client,
            sleep=record_sleep,
            random_value=lambda: 0,
        )
        client._rate_limiter.wait = AsyncMock()
        page = await client.get_places_page()

    assert page.places == [{"id": "room-1"}]
    assert calls == 2
    assert sleeps == [1.0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [None, {}, {"places": "not-a-list"}, {"places": [{}]}, {"places": [], "continuation": 1}],
)
async def test_invalid_success_payloads_are_rejected(payload: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    settings = make_settings()
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client)

        with pytest.raises(
            ApiError,
            match=r"non-JSON|invalid page|without a string id|non-string",
        ):
            await client.get_places_page()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.get_places_page(rooms=False, desks=False),
        lambda client: client.get_places_page(limit=0),
        lambda client: client.get_places_page(limit=1001),
        lambda client: client.get_all_places(max_pages=0),
        lambda client: client.get_all_places(max_pages=51),
    ],
)
async def test_request_bounds_fail_before_any_http_call(
    call: Callable[[LogitechSyncClient], Any],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP transport must not be reached")

    settings = make_settings()
    async with httpx.AsyncClient(
        base_url=settings.api_base_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = LogitechSyncClient(settings, http_client=http_client)

        with pytest.raises(ApiError):
            await call(client)
