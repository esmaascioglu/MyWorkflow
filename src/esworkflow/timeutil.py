"""Time helpers. All timestamps are UTC ISO 8601 strings with seconds."""

from datetime import UTC, datetime


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
