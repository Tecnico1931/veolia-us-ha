"""Diagnostics support for Veolia Water US with PII redaction."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACCOUNT_ID,
    CONF_ACCOUNT_LABEL,
    CONF_COOKIES,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
)
from .coordinator import VeoliaUSCoordinator

TO_REDACT = {
    CONF_COOKIES,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_ACCOUNT_ID,
    CONF_ACCOUNT_LABEL,
    "meter_number",
    "display_account_number",
    "latest_bill_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a config entry."""
    coordinator: VeoliaUSCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data

    snapshot: dict[str, Any] = {}
    if data is not None:
        snapshot = {
            "balance_due": data.summary.balance_due,
            "due_date": (
                data.summary.due_date.isoformat()
                if data.summary.due_date
                else data.summary.due_date_raw
            ),
            "bill_date": (
                data.summary.bill_date.isoformat() if data.summary.bill_date else None
            ),
            "current_bill_gallons": data.summary.current_bill_gallons,
            "meter_reading": data.summary.meter.current_reading,
            "previous_reading": data.summary.meter.previous_reading,
            "billed_ccf": data.summary.meter.total_usage_ccf,
            "read_type": data.summary.meter.read_type,
            "yesterday_gallons": data.yesterday_gallons,
            "last_7d_gallons": data.last_7d_gallons,
            "last_30d_gallons": data.last_30d_gallons,
            "hourly_points_count": len(data.hourly_points),
            "valid_hourly_points_count": sum(
                1 for p in data.hourly_points if p.is_valid_reading
            ),
            "last_valid_reading_utc": (
                data.last_valid_reading_utc.isoformat()
                if data.last_valid_reading_utc
                else None
            ),
            "fetched_at_utc": (
                data.fetched_at_utc.isoformat() if data.fetched_at_utc else None
            ),
            "autologout_timeout_seconds": data.summary.autologout_timeout_seconds,
            "cookie_names": sorted(coordinator.client.export_cookies().keys()),
        }

    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "session": {
            "status": coordinator.session_status,
            "last_auth_error": coordinator.last_auth_error,
            "effective_keepalive_seconds": coordinator.effective_keepalive_seconds,
            "backfill_completed": coordinator._backfill_completed,  # noqa: SLF001
        },
        "data": snapshot,
    }
