"""Pure workflow functions for searching and summarizing Logitech Sync data."""

from __future__ import annotations

import copy
import math
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, time, timedelta
from statistics import fmean
from typing import Any

from logitech_sync_mcp.models import (
    CoverageOptions,
    DetailLevel,
    DeviceIssueOptions,
    EnvironmentThreshold,
    InventorySearchOptions,
    NetworkMode,
    PlaceType,
    SearchTarget,
)

TIMESTAMP_FIELDS = frozenset({"createdAt", "lastSeen", "expiresAt", "latestTs"})
SENSOR_METRICS = (
    "co2",
    "pressure",
    "temperature",
    "humidity",
    "tvoc",
    "vocIndex",
    "pm10",
    "pm25",
    "presence",
)


def epoch_to_datetime(value: Any) -> datetime | None:
    """Convert Sync epoch seconds or milliseconds to an aware UTC datetime."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    seconds = float(value) / 1000 if abs(float(value)) >= 100_000_000_000 else float(value)
    try:
        return datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def epoch_to_iso(value: Any) -> str | None:
    """Return a stable ISO-8601 form while callers retain the raw epoch value."""
    parsed = epoch_to_datetime(value)
    return parsed.isoformat().replace("+00:00", "Z") if parsed is not None else None


def enrich_timestamps(value: Any) -> Any:
    """Deep-copy API data and add ``<field>Iso`` beside known epoch fields."""
    if isinstance(value, list):
        return [enrich_timestamps(item) for item in value]
    if not isinstance(value, dict):
        return copy.deepcopy(value)

    enriched: dict[str, Any] = {}
    for key, child in value.items():
        enriched[key] = enrich_timestamps(child)
        if key in TIMESTAMP_FIELDS:
            iso_value = epoch_to_iso(child)
            if iso_value is not None:
                enriched[f"{key}Iso"] = iso_value
    return enriched


def concise_place(place: Mapping[str, Any], *, include_devices: bool = True) -> dict[str, Any]:
    """Select the high-signal place fields used in concise list output."""
    result = _select_present(
        place,
        (
            "id",
            "type",
            "name",
            "group",
            "location",
            "seatCount",
            "occupancy",
            "license",
            "createdAt",
        ),
    )
    if "createdAt" in result:
        result["createdAtIso"] = epoch_to_iso(result["createdAt"])
    contract = place.get("contract")
    if isinstance(contract, Mapping):
        result["contract"] = _select_present(
            contract,
            ("service", "name", "number", "expiresAt"),
        )
        if "expiresAt" in result["contract"]:
            result["contract"]["expiresAtIso"] = epoch_to_iso(result["contract"]["expiresAt"])
    devices = place.get("devices")
    if isinstance(devices, list):
        result["deviceCount"] = len(devices)
        if include_devices:
            result["devices"] = [
                concise_device(device) for device in devices if isinstance(device, dict)
            ]
    return result


def concise_device(device: Mapping[str, Any]) -> dict[str, Any]:
    """Select the high-signal device identity and health fields."""
    result = _select_present(
        device,
        ("id", "type", "name", "version", "serial", "status", "healthStatus", "lastSeen"),
    )
    if "lastSeen" in result:
        result["lastSeenIso"] = epoch_to_iso(result["lastSeen"])
    network = device.get("network")
    if isinstance(network, Mapping):
        result["network"] = _select_present(network, ("ip", "mac", "hostName"))
    return result


def present_place(place: Mapping[str, Any], detail_level: DetailLevel) -> dict[str, Any]:
    """Render a place at the requested detail level."""
    if detail_level == DetailLevel.DETAILED:
        return enrich_timestamps(dict(place))
    return concise_place(place)


def search_inventory(
    places: list[dict[str, Any]],
    options: InventorySearchOptions,
    *,
    detail_level: DetailLevel,
) -> dict[str, Any]:
    """Search place and device identity, location, contract, network, and version fields."""
    query = options.query.casefold()
    matches: list[dict[str, Any]] = []

    for place in places:
        if options.place_type is not None and place.get("type") != options.place_type.value:
            continue

        place_matches = query in " ".join(_scalar_strings(_place_search_document(place))).casefold()
        if options.target in {SearchTarget.ANY, SearchTarget.PLACE} and place_matches:
            matches.append(
                {
                    "matchType": "place",
                    "place": present_place(place, detail_level),
                }
            )

        if options.target not in {SearchTarget.ANY, SearchTarget.DEVICE}:
            continue
        devices = place.get("devices")
        if not isinstance(devices, list):
            continue
        for device in devices:
            if not isinstance(device, dict):
                continue
            if options.device_type is not None and device.get("type") != options.device_type.value:
                continue
            if (
                options.device_status is not None
                and device.get("status") != options.device_status.value
            ):
                continue
            if (
                options.health_status is not None
                and device.get("healthStatus") != options.health_status.value
            ):
                continue
            if query not in " ".join(_scalar_strings(device)).casefold():
                continue
            matches.append(
                {
                    "matchType": "device",
                    "place": concise_place(place, include_devices=False),
                    "device": (
                        enrich_timestamps(device)
                        if detail_level == DetailLevel.DETAILED
                        else concise_device(device)
                    ),
                }
            )

    total = len(matches)
    returned, next_offset = _result_window(
        matches,
        result_offset=options.result_offset,
        max_results=options.max_results,
    )
    return {
        "query": options.query,
        "matches": returned,
        "matchedCount": total,
        "resultOffset": options.result_offset,
        "nextResultOffset": next_offset,
        "returnedCount": len(returned),
        "truncated": len(returned) < total,
    }


def inventory_summary(places: list[dict[str, Any]], *, top_limit: int = 25) -> dict[str, Any]:
    """Aggregate place, device, model, version, status, and coverage counts."""
    place_types: Counter[str] = Counter()
    licenses: Counter[str] = Counter()
    contract_services: Counter[str] = Counter()
    device_types: Counter[str] = Counter()
    device_models: Counter[str] = Counter()
    device_versions: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    health_statuses: Counter[str] = Counter()
    device_count = 0
    covered_place_count = 0

    for place in places:
        place_types[str(place.get("type", "Unknown"))] += 1
        if place.get("license"):
            licenses[str(place["license"])] += 1
        contract = place.get("contract")
        if isinstance(contract, Mapping) and contract.get("service"):
            contract_services[str(contract["service"])] += 1
        if place.get("license") or isinstance(contract, Mapping):
            covered_place_count += 1
        for device in _devices(place):
            device_count += 1
            device_types[str(device.get("type", "Unknown"))] += 1
            if device.get("name"):
                device_models[str(device["name"])] += 1
            if device.get("version"):
                device_versions[str(device["version"])] += 1
            if device.get("status"):
                statuses[str(device["status"])] += 1
            if device.get("healthStatus"):
                health_statuses[str(device["healthStatus"])] += 1

    return {
        "placeCount": len(places),
        "placeTypes": _counter_dict(place_types),
        "coveredPlaceCount": covered_place_count,
        "placesWithoutReturnedCoverage": max(len(places) - covered_place_count, 0),
        "licenses": _counter_dict(licenses),
        "contractServices": _counter_dict(contract_services),
        "deviceCount": device_count,
        "deviceTypes": _counter_dict(device_types),
        "deviceStatuses": _counter_dict(statuses),
        "deviceHealthStatuses": _counter_dict(health_statuses),
        "topDeviceModels": _counter_items(device_models, top_limit),
        "topDeviceVersions": _counter_items(device_versions, top_limit),
    }


def device_issues(
    places: list[dict[str, Any]],
    options: DeviceIssueOptions,
) -> dict[str, Any]:
    """Find offline/unhealthy/stale devices and peripheral count mismatches."""
    issues: list[dict[str, Any]] = []
    reason_counts: Counter[str] = Counter()
    cutoff = (
        _aware_utc(options.last_disconnection_before) if options.last_disconnection_before else None
    )

    for place in places:
        for device in _devices(place):
            reasons: list[dict[str, Any]] = []
            if options.include_offline and device.get("status") == "Offline":
                reasons.append({"code": "offline", "message": "Device status is Offline."})
            if options.include_warning and device.get("healthStatus") == "Warning":
                reasons.append({"code": "health_warning", "message": "Health status is Warning."})
            if options.include_error and device.get("healthStatus") == "Error":
                reasons.append({"code": "health_error", "message": "Health status is Error."})
            if cutoff is not None and device.get("status") == "Offline":
                last_disconnection = epoch_to_datetime(device.get("lastSeen"))
                if last_disconnection is not None and last_disconnection < cutoff:
                    reasons.append(
                        {
                            "code": "disconnected_before_cutoff",
                            "message": (
                                "Offline device's last disconnection event occurred before "
                                f"{cutoff.isoformat()}."
                            ),
                        }
                    )
            if options.include_peripheral_mismatches:
                for peripheral_name, expected, actual in _peripheral_mismatches(device):
                    reasons.append(
                        {
                            "code": "peripheral_mismatch",
                            "message": (
                                f"{peripheral_name}: expected {expected}, actual {actual}."
                            ),
                            "peripheral": peripheral_name,
                            "expected": expected,
                            "actual": actual,
                        }
                    )
            if not reasons:
                continue
            reason_counts.update(str(reason["code"]) for reason in reasons)
            issues.append(
                {
                    "place": concise_place(place, include_devices=False),
                    "device": concise_device(device),
                    "reasons": reasons,
                }
            )

    issues.sort(key=_issue_sort_key)
    total = len(issues)
    returned, next_offset = _result_window(
        issues,
        result_offset=options.result_offset,
        max_results=options.max_results,
    )
    return {
        "issueDeviceCount": total,
        "resultOffset": options.result_offset,
        "nextResultOffset": next_offset,
        "returnedCount": len(returned),
        "reasonCounts": _counter_dict(reason_counts),
        "issues": returned,
        "truncated": len(returned) < total,
    }


def occupancy_report(
    places: list[dict[str, Any]],
    *,
    only_occupied: bool,
    minimum_occupancy: int,
    minimum_utilization_percent: float | None,
    max_results: int,
    result_offset: int = 0,
) -> dict[str, Any]:
    """Report live room occupancy without treating seatCount=0 as actual capacity."""
    rooms: list[dict[str, Any]] = []
    total_people = 0
    people_in_known_capacity_rooms = 0
    known_seats = 0
    occupied_room_count = 0

    for place in places:
        if place.get("type") != PlaceType.ROOM.value:
            continue
        occupancy = place.get("occupancy")
        if isinstance(occupancy, bool) or not isinstance(occupancy, int):
            continue
        seat_count = place.get("seatCount")
        capacity_known = (
            not isinstance(seat_count, bool) and isinstance(seat_count, int) and seat_count > 0
        )
        utilization = (occupancy / seat_count * 100) if capacity_known else None
        if only_occupied and occupancy <= 0:
            continue
        if occupancy < minimum_occupancy:
            continue
        if minimum_utilization_percent is not None:
            if utilization is None or utilization < minimum_utilization_percent:
                continue

        total_people += occupancy
        occupied_room_count += int(occupancy > 0)
        if capacity_known:
            known_seats += seat_count
            people_in_known_capacity_rooms += occupancy
        rooms.append(
            {
                "id": place.get("id"),
                "name": place.get("name"),
                "group": place.get("group"),
                "location": place.get("location"),
                "occupancy": occupancy,
                "seatCount": seat_count,
                "capacityKnown": capacity_known,
                "utilizationPercent": round(utilization, 2) if utilization is not None else None,
                "overCapacity": occupancy > seat_count if capacity_known else None,
            }
        )

    rooms.sort(key=lambda room: (-room["occupancy"], str(room.get("name") or room["id"])))
    total = len(rooms)
    returned, next_offset = _result_window(
        rooms,
        result_offset=result_offset,
        max_results=max_results,
    )
    aggregate_utilization = (
        people_in_known_capacity_rooms / known_seats * 100 if known_seats else None
    )
    return {
        "matchingRoomCount": total,
        "resultOffset": result_offset,
        "nextResultOffset": next_offset,
        "returnedCount": len(returned),
        "occupiedRoomCount": occupied_room_count,
        "totalPeopleInMatchingRooms": total_people,
        "knownSeatCountInMatchingRooms": known_seats,
        "aggregateUtilizationPercent": (
            round(aggregate_utilization, 2) if aggregate_utilization is not None else None
        ),
        "rooms": returned,
        "truncated": len(returned) < total,
        "note": "seatCount=0 is treated as unknown capacity, as documented by Logitech Sync.",
    }


def environment_report(
    places: list[dict[str, Any]],
    threshold: EnvironmentThreshold,
    *,
    max_results: int,
    result_offset: int = 0,
) -> dict[str, Any]:
    """Return sensor measurements filtered only by caller-provided numeric thresholds."""
    readings: list[dict[str, Any]] = []
    metric_values: dict[str, list[float]] = {metric: [] for metric in SENSOR_METRICS}

    for place in places:
        for device in _devices(place):
            sensors = device.get("sensors")
            if not isinstance(sensors, Mapping) or not sensors:
                continue
            if threshold.metric is not None:
                value = sensors.get(threshold.metric.value)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                ):
                    continue
                if threshold.minimum is not None and value < threshold.minimum:
                    continue
                if threshold.maximum is not None and value > threshold.maximum:
                    continue

            measurements = {
                metric: value
                for metric in SENSOR_METRICS
                if (value := sensors.get(metric)) is not None
                and not isinstance(value, bool)
                and isinstance(value, (int, float))
                and math.isfinite(float(value))
            }
            if not measurements:
                continue
            for metric, value in measurements.items():
                metric_values[metric].append(float(value))
            readings.append(
                {
                    "place": concise_place(place, include_devices=False),
                    "device": concise_device(device),
                    "latestTs": sensors.get("latestTs"),
                    "latestTsIso": epoch_to_iso(sensors.get("latestTs")),
                    "measurements": measurements,
                }
            )

    readings.sort(key=lambda item: str(item["place"].get("name") or item["place"].get("id")))
    aggregates = {
        metric: {
            "count": len(values),
            "minimum": min(values),
            "maximum": max(values),
            "average": round(fmean(values), 3),
        }
        for metric, values in metric_values.items()
        if values
    }
    total = len(readings)
    returned, next_offset = _result_window(
        readings,
        result_offset=result_offset,
        max_results=max_results,
    )
    return {
        "sensorDeviceCount": total,
        "resultOffset": result_offset,
        "nextResultOffset": next_offset,
        "returnedCount": len(returned),
        "filter": {
            "metric": threshold.metric.value if threshold.metric else None,
            "minimum": threshold.minimum,
            "maximum": threshold.maximum,
        },
        "aggregates": aggregates,
        "readings": returned,
        "truncated": len(returned) < total,
        "interpretation": (
            "Measurements are not labeled safe or dangerous; only caller-provided thresholds "
            "are applied."
        ),
    }


def coverage_report(
    places: list[dict[str, Any]],
    options: CoverageOptions,
    *,
    max_results: int,
    result_offset: int = 0,
) -> dict[str, Any]:
    """Classify place contracts/licenses and device warranties at an explicit point in time."""
    as_of_date = options.as_of or datetime.now(UTC).date()
    as_of = datetime.combine(as_of_date, time.min, tzinfo=UTC)
    horizon = as_of + timedelta(days=options.expiring_within_days)
    items: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()

    for place in places:
        place_identity = concise_place(place, include_devices=False)
        contract = place.get("contract")
        if isinstance(contract, Mapping):
            item = _coverage_item(
                entity_type="place_contract",
                entity=place_identity,
                coverage=contract,
                as_of=as_of,
                horizon=horizon,
            )
            if options.include_without_expiration or item["status"] != "unknown_expiration":
                status_counts[item["status"]] += 1
                items.append(item)
        elif place.get("license"):
            item = {
                "entityType": "place_license",
                "entity": place_identity,
                "coverage": {"license": place["license"]},
                "status": "unknown_expiration",
                "expiresAt": None,
                "expiresAtIso": None,
                "daysFromAsOf": None,
            }
            if options.include_without_expiration:
                status_counts[item["status"]] += 1
                items.append(item)

        for device in _devices(place):
            warranty = device.get("warranty")
            if not isinstance(warranty, Mapping):
                continue
            item = _coverage_item(
                entity_type="device_warranty",
                entity={"place": place_identity, "device": concise_device(device)},
                coverage=warranty,
                as_of=as_of,
                horizon=horizon,
            )
            if options.include_without_expiration or item["status"] != "unknown_expiration":
                status_counts[item["status"]] += 1
                items.append(item)

    items.sort(key=_coverage_sort_key)
    total = len(items)
    returned, next_offset = _result_window(
        items,
        result_offset=result_offset,
        max_results=max_results,
    )
    return {
        "asOf": as_of_date.isoformat(),
        "expiringWithinDays": options.expiring_within_days,
        "statusCounts": _counter_dict(status_counts),
        "matchingCoverageCount": total,
        "resultOffset": result_offset,
        "nextResultOffset": next_offset,
        "returnedCount": len(returned),
        "items": returned,
        "truncated": len(returned) < total,
    }


def network_inventory(
    places: list[dict[str, Any]],
    *,
    query: str | None,
    interface_mode: NetworkMode | None,
    max_results: int,
    result_offset: int = 0,
) -> dict[str, Any]:
    """List device IP, MAC, hostname and wired/wireless interface details."""
    normalized_query = query.casefold() if query else None
    entries: list[dict[str, Any]] = []
    mode_counts: Counter[str] = Counter()

    for place in places:
        for device in _devices(place):
            network = device.get("network")
            if not isinstance(network, Mapping):
                continue
            interface_modes = [
                str(interface.get("mode"))
                for key in ("wired", "wireless")
                if isinstance((interface := network.get(key)), Mapping)
                and interface.get("mode") is not None
            ]
            mode_set = set(interface_modes)
            if interface_mode is not None and interface_mode.value not in mode_set:
                continue
            candidate = {
                "place": concise_place(place, include_devices=False),
                "device": concise_device(device),
                "network": enrich_timestamps(dict(network)),
            }
            if normalized_query is not None:
                haystack = " ".join(_scalar_strings(candidate)).casefold()
                if normalized_query not in haystack:
                    continue
            # Count physical interfaces, not only distinct modes per device.  The set above is
            # intentionally used only for the device-level membership filter.
            mode_counts.update(interface_modes)
            entries.append(candidate)

    entries.sort(
        key=lambda item: (
            str(item["place"].get("name") or item["place"].get("id")),
            str(item["device"].get("name") or item["device"].get("id")),
        )
    )
    total = len(entries)
    returned, next_offset = _result_window(
        entries,
        result_offset=result_offset,
        max_results=max_results,
    )
    return {
        "networkDeviceCount": total,
        "resultOffset": result_offset,
        "nextResultOffset": next_offset,
        "returnedCount": len(returned),
        "interfaceModeCounts": _counter_dict(mode_counts),
        "entries": returned,
        "truncated": len(returned) < total,
    }


def _coverage_item(
    *,
    entity_type: str,
    entity: dict[str, Any],
    coverage: Mapping[str, Any],
    as_of: datetime,
    horizon: datetime,
) -> dict[str, Any]:
    expiration = epoch_to_datetime(coverage.get("expiresAt"))
    if expiration is None:
        status = "unknown_expiration"
        days = None
    # Coverage windows are expressed as civil dates. An expiration at any time on the final
    # horizon day is therefore still expiring, and one on the as-of day is not yet expired.
    elif expiration.date() < as_of.date():
        status = "expired"
        days = (expiration.date() - as_of.date()).days
    elif expiration.date() <= horizon.date():
        status = "expiring"
        days = (expiration.date() - as_of.date()).days
    else:
        status = "active"
        days = (expiration.date() - as_of.date()).days
    return {
        "entityType": entity_type,
        "entity": entity,
        "coverage": enrich_timestamps(dict(coverage)),
        "status": status,
        "expiresAt": coverage.get("expiresAt"),
        "expiresAtIso": epoch_to_iso(coverage.get("expiresAt")),
        "daysFromAsOf": days,
    }


def _coverage_sort_key(item: Mapping[str, Any]) -> tuple[int, float, str]:
    status_order = {"expired": 0, "expiring": 1, "active": 2, "unknown_expiration": 3}
    expiration = epoch_to_datetime(item.get("expiresAt"))
    timestamp = expiration.timestamp() if expiration is not None else float("inf")
    return status_order.get(str(item.get("status")), 4), timestamp, str(item.get("entity"))


def _issue_sort_key(item: Mapping[str, Any]) -> tuple[int, str, str]:
    codes = {str(reason.get("code")) for reason in item.get("reasons", [])}
    if "health_error" in codes:
        severity = 0
    elif "offline" in codes:
        severity = 1
    elif "health_warning" in codes:
        severity = 2
    elif "peripheral_mismatch" in codes:
        severity = 3
    else:
        severity = 4
    place = item.get("place", {})
    device = item.get("device", {})
    return (
        severity,
        str(place.get("name") or place.get("id")),
        str(device.get("name") or device.get("id")),
    )


def _peripheral_mismatches(device: Mapping[str, Any]) -> Iterable[tuple[str, int, int]]:
    peripherals = device.get("peripherals")
    if not isinstance(peripherals, Mapping):
        return []
    mismatches: list[tuple[str, int, int]] = []
    for name, peripheral in peripherals.items():
        if not isinstance(peripheral, Mapping):
            continue
        count = peripheral.get("count")
        if not isinstance(count, Mapping):
            continue
        expected = count.get("expected")
        actual = count.get("actual")
        if (
            not isinstance(expected, bool)
            and isinstance(expected, int)
            and not isinstance(actual, bool)
            and isinstance(actual, int)
            and expected != actual
        ):
            mismatches.append((str(name), expected, actual))
    return mismatches


def _place_search_document(place: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in place.items()
        if key not in {"devices", "occupancy", "seatCount"}
    }


def _devices(place: Mapping[str, Any]) -> Iterable[dict[str, Any]]:
    devices = place.get("devices")
    if not isinstance(devices, list):
        return []
    return [device for device in devices if isinstance(device, dict)]


def _scalar_strings(value: Any) -> Iterable[str]:
    if isinstance(value, Mapping):
        for child in value.values():
            yield from _scalar_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _scalar_strings(child)
    elif value is not None and not isinstance(value, (dict, list)):
        yield str(value)


def _select_present(source: Mapping[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    return {field: source[field] for field in fields if field in source}


def _counter_dict(counter: Counter[str]) -> dict[str, int]:
    return dict(sorted(counter.items(), key=lambda item: (-item[1], item[0])))


def _counter_items(counter: Counter[str], limit: int) -> list[dict[str, Any]]:
    return [
        {"value": value, "count": count}
        for value, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:limit]
    ]


def _result_window(
    items: list[dict[str, Any]],
    *,
    result_offset: int,
    max_results: int,
) -> tuple[list[dict[str, Any]], int | None]:
    """Return a reproducible local result window and the next offset, if any."""
    returned = items[result_offset : result_offset + max_results]
    next_offset = result_offset + len(returned)
    return returned, next_offset if next_offset < len(items) else None


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
