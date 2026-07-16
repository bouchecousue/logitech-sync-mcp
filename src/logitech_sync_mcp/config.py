"""Environment-backed configuration for the Logitech Sync MCP server."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from logitech_sync_mcp.errors import ConfigurationError

SOURCE_PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = Path.cwd() if (Path.cwd() / "client-certificate").is_dir() else SOURCE_PROJECT_ROOT
DEFAULT_CERT_FILE = PROJECT_ROOT / "client-certificate" / "certificate.pem"
DEFAULT_KEY_FILE = PROJECT_ROOT / "client-certificate" / "privateKey.pem"
DEFAULT_API_BASE_URL = "https://api.sync.logitech.com/v1"


class Settings(BaseSettings):
    """Administrative settings loaded once when the MCP process starts.

    Credential paths and the API base URL deliberately remain server-side
    configuration. They are never accepted as MCP tool arguments.
    """

    model_config = SettingsConfigDict(
        env_prefix="LOGITECH_SYNC_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        str_strip_whitespace=True,
    )

    org_id: str | None = Field(
        default=None,
        description="Organization ID copied from Logitech Sync Portal.",
    )
    api_base_url: str = Field(default=DEFAULT_API_BASE_URL)
    cert_file: Path = Field(default=DEFAULT_CERT_FILE)
    key_file: Path = Field(default=DEFAULT_KEY_FILE)
    ca_file: Path | None = Field(default=None)
    timeout_seconds: float = Field(default=30.0, ge=1.0, le=120.0)
    cache_ttl_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    max_retries: int = Field(default=3, ge=0, le=6)
    min_request_interval_seconds: float = Field(default=1.0, ge=1.0, le=60.0)
    trust_env: bool = Field(default=False)
    fixture_file: Path | None = Field(default=None)

    @field_validator("org_id")
    @classmethod
    def validate_org_id(cls, value: str | None) -> str | None:
        """Reject values that could alter the fixed API path."""
        if value is None or not value:
            return None
        if len(value) > 128 or any(character.isspace() for character in value):
            raise ValueError("must be 1-128 non-whitespace characters")
        if "/" in value or "\\" in value or value in {".", ".."}:
            raise ValueError("must not contain path separators")
        return value

    @field_validator("api_base_url")
    @classmethod
    def validate_api_base_url(cls, value: str) -> str:
        """Require HTTPS and a URL without embedded credentials or query data."""
        normalized = value.rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("must be an absolute HTTPS URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("must not contain credentials, query parameters, or fragments")
        return normalized

    def validate_runtime(self, *, require_credentials: bool = True) -> None:
        """Validate the settings needed for a real or fixture-backed request."""
        if self.fixture_file is not None:
            self._require_regular_file(self.fixture_file, "fixture file")
            return

        if not self.org_id:
            raise ConfigurationError(
                "LOGITECH_SYNC_ORG_ID is missing. Copy the organization ID from "
                "Logitech Sync Portal > Settings > Sync Cloud API, then restart the MCP server."
            )

        if not require_credentials:
            return

        self._require_regular_file(self.cert_file, "client certificate")
        self._require_regular_file(self.key_file, "private key")
        if self.ca_file is not None:
            self._require_regular_file(self.ca_file, "custom CA bundle")
        self._require_private_key_permissions(self.key_file)

    @staticmethod
    def _require_regular_file(path: Path, label: str) -> None:
        if not path.exists():
            raise ConfigurationError(
                f"The configured {label} does not exist. Check the corresponding "
                "LOGITECH_SYNC_*_FILE setting and use an absolute path."
            )
        if not path.is_file():
            raise ConfigurationError(f"The configured {label} is not a regular file.")

    @staticmethod
    def _require_private_key_permissions(path: Path) -> None:
        if os.name != "posix":
            return
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise ConfigurationError(
                "The Logitech Sync private key is readable by users other than its owner. "
                "Restrict it with chmod 600 and restart the MCP server."
            )
