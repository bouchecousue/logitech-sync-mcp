"""Unit tests for environment-backed Logitech Sync configuration."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from logitech_sync_mcp.config import DEFAULT_API_BASE_URL, Settings
from logitech_sync_mcp.errors import ConfigurationError

ENVIRONMENT_KEYS = (
    "LOGITECH_SYNC_ORG_ID",
    "LOGITECH_SYNC_API_BASE_URL",
    "LOGITECH_SYNC_CERT_FILE",
    "LOGITECH_SYNC_KEY_FILE",
    "LOGITECH_SYNC_CA_FILE",
    "LOGITECH_SYNC_TIMEOUT_SECONDS",
    "LOGITECH_SYNC_CACHE_TTL_SECONDS",
    "LOGITECH_SYNC_MAX_RETRIES",
    "LOGITECH_SYNC_MIN_REQUEST_INTERVAL_SECONDS",
    "LOGITECH_SYNC_TRUST_ENV",
    "LOGITECH_SYNC_FIXTURE_FILE",
)


@pytest.fixture(autouse=True)
def clear_logitech_sync_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep local shell credentials and settings out of every unit test."""
    for key in ENVIRONMENT_KEYS:
        monkeypatch.delenv(key, raising=False)


def make_settings(**overrides: object) -> Settings:
    """Build settings without consulting a repository-level .env file."""
    return Settings(_env_file=None, **overrides)


def test_defaults_are_conservative_and_do_not_require_file_access() -> None:
    settings = make_settings()

    assert settings.org_id is None
    assert settings.api_base_url == DEFAULT_API_BASE_URL
    assert settings.cert_file.name == "certificate.pem"
    assert settings.key_file.name == "privateKey.pem"
    assert settings.timeout_seconds == 30.0
    assert settings.cache_ttl_seconds == 60.0
    assert settings.max_retries == 3
    assert settings.min_request_interval_seconds == 1.0
    assert settings.trust_env is False


def test_settings_load_and_normalize_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOGITECH_SYNC_ORG_ID", "  organization-123  ")
    monkeypatch.setenv("LOGITECH_SYNC_API_BASE_URL", "https://sync.example.test/custom/v1///")
    monkeypatch.setenv("LOGITECH_SYNC_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("LOGITECH_SYNC_CACHE_TTL_SECONDS", "0")
    monkeypatch.setenv("LOGITECH_SYNC_MAX_RETRIES", "2")
    monkeypatch.setenv("LOGITECH_SYNC_TRUST_ENV", "true")

    settings = make_settings()

    assert settings.org_id == "organization-123"
    assert settings.api_base_url == "https://sync.example.test/custom/v1"
    assert settings.timeout_seconds == 12.5
    assert settings.cache_ttl_seconds == 0
    assert settings.max_retries == 2
    assert settings.trust_env is True


@pytest.mark.parametrize(
    "org_id",
    ["with space", "with\ttab", "nested/org", r"nested\org", ".", "..", "x" * 129],
)
def test_org_id_rejects_unsafe_path_values(org_id: str) -> None:
    with pytest.raises(ValidationError, match=r"path separators|non-whitespace"):
        make_settings(org_id=org_id)


@pytest.mark.parametrize(
    "url",
    [
        "http://sync.example.test/v1",
        "sync.example.test/v1",
        "https:///missing-host",
        "https://user:secret@sync.example.test/v1",
        "https://sync.example.test/v1?debug=true",
        "https://sync.example.test/v1#fragment",
    ],
)
def test_api_base_url_rejects_unsafe_values(url: str) -> None:
    with pytest.raises(ValidationError, match=r"HTTPS URL|credentials"):
        make_settings(api_base_url=url)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timeout_seconds", 0.99),
        ("timeout_seconds", 121),
        ("cache_ttl_seconds", -0.1),
        ("cache_ttl_seconds", 3601),
        ("max_retries", -1),
        ("max_retries", 7),
        ("min_request_interval_seconds", 0.99),
        ("min_request_interval_seconds", 61),
    ],
)
def test_numeric_safety_bounds_are_enforced(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        make_settings(**{field: value})


def test_fixture_mode_only_requires_a_regular_fixture_file(tmp_path: Path) -> None:
    fixture_file = tmp_path / "places.json"
    fixture_file.write_text('{"places": []}', encoding="utf-8")
    settings = make_settings(
        fixture_file=fixture_file,
        org_id=None,
        cert_file=tmp_path / "absent-certificate.pem",
        key_file=tmp_path / "absent-key.pem",
    )

    settings.validate_runtime()


@pytest.mark.parametrize("as_directory", [False, True])
def test_fixture_mode_rejects_missing_or_non_file_path(
    tmp_path: Path,
    as_directory: bool,
) -> None:
    fixture_path = tmp_path / "fixture"
    if as_directory:
        fixture_path.mkdir()
    settings = make_settings(fixture_file=fixture_path)

    expected = "not a regular file" if as_directory else "does not exist"
    with pytest.raises(ConfigurationError, match=expected):
        settings.validate_runtime()


def test_live_mode_requires_an_organization_id() -> None:
    with pytest.raises(ConfigurationError, match="LOGITECH_SYNC_ORG_ID is missing"):
        make_settings(org_id=None).validate_runtime()


def test_runtime_can_validate_org_without_touching_credentials(tmp_path: Path) -> None:
    settings = make_settings(
        org_id="organization-123",
        cert_file=tmp_path / "absent-certificate.pem",
        key_file=tmp_path / "absent-key.pem",
    )

    settings.validate_runtime(require_credentials=False)


def test_live_mode_accepts_regular_credential_files_with_private_key_permissions(
    tmp_path: Path,
) -> None:
    certificate = tmp_path / "certificate.pem"
    private_key = tmp_path / "key-under-test.pem"
    ca_bundle = tmp_path / "ca.pem"
    for path in (certificate, private_key, ca_bundle):
        path.touch()
    private_key.chmod(0o600)

    make_settings(
        org_id="organization-123",
        cert_file=certificate,
        key_file=private_key,
        ca_file=ca_bundle,
    ).validate_runtime()


def test_live_mode_reports_the_missing_credential_kind(tmp_path: Path) -> None:
    private_key = tmp_path / "key-under-test.pem"
    private_key.touch()
    private_key.chmod(0o600)
    settings = make_settings(
        org_id="organization-123",
        cert_file=tmp_path / "absent-certificate.pem",
        key_file=private_key,
    )

    with pytest.raises(ConfigurationError, match="configured client certificate does not exist"):
        settings.validate_runtime()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits are required")
def test_live_mode_rejects_group_or_world_readable_private_key(tmp_path: Path) -> None:
    certificate = tmp_path / "certificate.pem"
    private_key = tmp_path / "key-under-test.pem"
    certificate.touch()
    private_key.touch()
    private_key.chmod(0o644)
    settings = make_settings(
        org_id="organization-123",
        cert_file=certificate,
        key_file=private_key,
    )

    with pytest.raises(ConfigurationError, match="readable by users other than its owner"):
        settings.validate_runtime()
