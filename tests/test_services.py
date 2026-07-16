"""Deterministic tests for the pure Logitech Sync workflow services."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from logitech_sync_mcp.models import (
    CoverageOptions,
    DetailLevel,
    DeviceIssueOptions,
    EnvironmentThreshold,
    InventorySearchOptions,
    NetworkMode,
    SearchTarget,
    SensorMetric,
)
from logitech_sync_mcp.services import (
    coverage_report,
    device_issues,
    environment_report,
    inventory_summary,
    network_inventory,
    occupancy_report,
    search_inventory,
)

FIXTURE_FILE = Path(__file__).parent / "fixtures" / "places.json"


@pytest.fixture
def places() -> list[dict[str, object]]:
    """Load a fresh copy so a service cannot leak mutations into another test."""
    payload = json.loads(FIXTURE_FILE.read_text(encoding="utf-8"))
    return payload["places"]


def test_inventory_summary_aggregates_all_fixture_places(
    places: list[dict[str, object]],
) -> None:
    summary = inventory_summary(places, top_limit=2)

    assert summary == {
        "placeCount": 6,
        "placeTypes": {"Room": 5, "Desk": 1},
        "coveredPlaceCount": 5,
        "placesWithoutReturnedCoverage": 1,
        "licenses": {"Essential": 1, "Select": 1},
        "contractServices": {"SelectRoom": 2, "SelectDesk": 1},
        "deviceCount": 14,
        "deviceTypes": {"Logitech": 10, "Computer": 2, "Generic": 2},
        "deviceStatuses": {"Online": 6, "InUse": 4, "Offline": 4},
        "deviceHealthStatuses": {"NoIssues": 9, "Error": 4, "Warning": 1},
        "topDeviceModels": [
            {"value": "Rally Bar", "count": 2},
            {"value": "Sight", "count": 2},
        ],
        "topDeviceVersions": [
            {"value": "1.12.252", "count": 4},
            {"value": "3.3.176", "count": 2},
        ],
    }


def test_device_issues_combines_health_connectivity_and_peripheral_reasons(
    places: list[dict[str, object]],
) -> None:
    report = device_issues(places, DeviceIssueOptions())

    assert report["issueDeviceCount"] == 5
    assert report["returnedCount"] == 5
    assert report["truncated"] is False
    assert report["reasonCounts"] == {
        "health_error": 4,
        "offline": 4,
        "health_warning": 1,
        "peripheral_mismatch": 1,
    }
    assert [issue["device"]["id"] for issue in report["issues"]] == [
        "keyboard-desk-13",
        "bcc950-small-1",
        "computer-small-1",
        "tap-small-1",
        "rally-large-5",
    ]
    rally_issue = report["issues"][-1]
    assert {reason["code"] for reason in rally_issue["reasons"]} == {
        "health_warning",
        "peripheral_mismatch",
    }
    mismatch = next(
        reason for reason in rally_issue["reasons"] if reason["code"] == "peripheral_mismatch"
    )
    assert mismatch | {"message": "ignored"} == {
        "code": "peripheral_mismatch",
        "message": "ignored",
        "peripheral": "micPod",
        "expected": 2,
        "actual": 1,
    }


def test_occupancy_report_treats_zero_seats_as_unknown_capacity(
    places: list[dict[str, object]],
) -> None:
    report = occupancy_report(
        places,
        only_occupied=False,
        minimum_occupancy=0,
        minimum_utilization_percent=None,
        max_results=100,
    )

    assert report["matchingRoomCount"] == 4
    assert report["occupiedRoomCount"] == 2
    assert report["totalPeopleInMatchingRooms"] == 11
    assert report["knownSeatCountInMatchingRooms"] == 28
    # The room whose capacity is unknown must not inflate a known-capacity ratio.
    assert report["aggregateUtilizationPercent"] == 10.71
    assert [room["id"] for room in report["rooms"]] == [
        "room-boardroom",
        "room-executive",
        "room-large-5",
        "room-small-1",
    ]
    boardroom = report["rooms"][0]
    assert boardroom["capacityKnown"] is False
    assert boardroom["utilizationPercent"] is None
    assert boardroom["overCapacity"] is None


def test_occupancy_report_applies_utilization_filter_and_result_limit(
    places: list[dict[str, object]],
) -> None:
    filtered = occupancy_report(
        places,
        only_occupied=False,
        minimum_occupancy=0,
        minimum_utilization_percent=20,
        max_results=1,
    )

    assert filtered["matchingRoomCount"] == 1
    assert filtered["returnedCount"] == 1
    assert filtered["rooms"][0]["id"] == "room-executive"
    assert filtered["rooms"][0]["utilizationPercent"] == 25.0


def test_environment_report_aggregates_sensor_measurements(
    places: list[dict[str, object]],
) -> None:
    report = environment_report(places, EnvironmentThreshold(), max_results=100)

    assert report["sensorDeviceCount"] == 1
    assert report["returnedCount"] == 1
    assert report["readings"][0]["device"]["id"] == "spot-large-5"
    assert report["readings"][0]["latestTsIso"] == "2024-06-01T00:02:00Z"
    assert report["aggregates"]["co2"] == {
        "count": 1,
        "minimum": 650.0,
        "maximum": 650.0,
        "average": 650.0,
    }
    assert report["aggregates"]["temperature"]["average"] == 22.5
    assert "vocIndex" not in report["aggregates"]
    assert "not labeled safe or dangerous" in report["interpretation"].casefold()


def test_environment_report_uses_only_explicit_inclusive_thresholds(
    places: list[dict[str, object]],
) -> None:
    included = environment_report(
        places,
        EnvironmentThreshold(metric=SensorMetric.CO2, minimum=650, maximum=650),
        max_results=100,
    )
    excluded = environment_report(
        places,
        EnvironmentThreshold(metric=SensorMetric.CO2, minimum=651),
        max_results=100,
    )

    assert included["sensorDeviceCount"] == 1
    assert included["filter"] == {"metric": "co2", "minimum": 650.0, "maximum": 650.0}
    assert excluded["sensorDeviceCount"] == 0
    assert excluded["aggregates"] == {}


def test_environment_report_ignores_non_finite_api_measurements() -> None:
    places = [
        {
            "id": "room-invalid",
            "type": "Room",
            "devices": [
                {
                    "id": "sensor-invalid",
                    "sensors": {"co2": float("nan"), "temperature": float("inf")},
                }
            ],
        }
    ]

    report = environment_report(places, EnvironmentThreshold(), max_results=100)

    assert report["sensorDeviceCount"] == 0
    assert report["aggregates"] == {}


def test_coverage_report_classifies_contracts_licenses_and_warranties(
    places: list[dict[str, object]],
) -> None:
    report = coverage_report(
        places,
        CoverageOptions(
            as_of=date(2025, 6, 15),
            expiring_within_days=90,
            include_without_expiration=True,
        ),
        max_results=100,
    )

    assert report["asOf"] == "2025-06-15"
    assert report["matchingCoverageCount"] == 9
    assert report["statusCounts"] == {
        "unknown_expiration": 5,
        "active": 2,
        "expired": 1,
        "expiring": 1,
    }
    assert [item["status"] for item in report["items"]] == [
        "expired",
        "expiring",
        "active",
        "active",
        "unknown_expiration",
        "unknown_expiration",
        "unknown_expiration",
        "unknown_expiration",
        "unknown_expiration",
    ]
    expiring = report["items"][1]
    assert expiring["entityType"] == "place_contract"
    assert expiring["entity"]["id"] == "desk-13"
    assert expiring["daysFromAsOf"] == 78


def test_coverage_report_can_exclude_unknown_expiration_rows(
    places: list[dict[str, object]],
) -> None:
    report = coverage_report(
        places,
        CoverageOptions(
            as_of=date(2025, 6, 15),
            expiring_within_days=90,
            include_without_expiration=False,
        ),
        max_results=2,
    )

    assert report["matchingCoverageCount"] == 4
    assert report["returnedCount"] == 2
    assert report["truncated"] is True
    assert {item["status"] for item in report["items"]}.isdisjoint({"unknown_expiration"})


def test_coverage_report_includes_any_time_on_final_horizon_civil_date() -> None:
    expiration = datetime(2025, 1, 31, 23, 59, 59, tzinfo=UTC)
    places = [
        {
            "id": "room-final-day",
            "type": "Room",
            "contract": {"expiresAt": int(expiration.timestamp() * 1000)},
        }
    ]

    report = coverage_report(
        places,
        CoverageOptions(
            as_of=date(2025, 1, 1),
            expiring_within_days=30,
            include_without_expiration=False,
        ),
        max_results=100,
    )

    assert report["statusCounts"] == {"expiring": 1}
    assert report["items"][0]["status"] == "expiring"
    assert report["items"][0]["daysFromAsOf"] == 30


def test_network_inventory_aggregates_modes_and_filters_identifiers(
    places: list[dict[str, object]],
) -> None:
    report = network_inventory(places, query=None, interface_mode=None, max_results=100)
    filtered = network_inventory(
        places,
        query="dockflex-30vv78",
        interface_mode=NetworkMode.DHCP,
        max_results=100,
    )

    assert report["networkDeviceCount"] == 4
    assert report["interfaceModeCounts"] == {"dhcp": 2}
    assert {entry["device"]["id"] for entry in report["entries"]} == {
        "computer-large-5",
        "computer-small-1",
        "dock-flex-desk-13",
        "rallybar-boardroom",
    }
    assert filtered["networkDeviceCount"] == 1
    assert filtered["entries"][0]["device"]["id"] == "dock-flex-desk-13"
    assert filtered["entries"][0]["network"]["wired"]["mode"] == "dhcp"


def test_network_inventory_counts_interfaces_without_duplicating_filter_matches() -> None:
    places = [
        {
            "id": "room-dual-network",
            "type": "Room",
            "devices": [
                {
                    "id": "device-dual-network",
                    "network": {
                        "wired": {"mode": "dhcp"},
                        "wireless": {"mode": "dhcp"},
                    },
                }
            ],
        }
    ]

    report = network_inventory(
        places,
        query=None,
        interface_mode=NetworkMode.DHCP,
        max_results=100,
    )

    assert report["networkDeviceCount"] == 1
    assert report["interfaceModeCounts"] == {"dhcp": 2}


def test_search_inventory_matches_nested_device_identity_and_truncates(
    places: list[dict[str, object]],
) -> None:
    report = search_inventory(
        places,
        InventorySearchOptions(
            query="30vv78",
            target=SearchTarget.DEVICE,
            max_results=1,
        ),
        detail_level=DetailLevel.CONCISE,
    )

    assert report["matchedCount"] == 1
    assert report["returnedCount"] == 1
    assert report["truncated"] is False
    assert report["matches"][0]["device"]["id"] == "dock-flex-desk-13"
    assert report["matches"][0]["place"]["id"] == "desk-13"
