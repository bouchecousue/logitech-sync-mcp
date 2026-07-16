"""Domain errors with safe, actionable messages for MCP clients."""


class LogitechSyncError(Exception):
    """Base class for expected Logitech Sync failures."""


class ConfigurationError(LogitechSyncError):
    """The local server configuration is incomplete or unsafe."""


class ApiError(LogitechSyncError):
    """The Logitech Sync API rejected or could not fulfill a request."""


class PaginationError(LogitechSyncError):
    """Pagination could not safely continue."""


class ResponseTooLargeError(LogitechSyncError):
    """A primitive response exceeded the safe MCP context limit."""
