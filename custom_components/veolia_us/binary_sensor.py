"""Binary sensor alert entities for Veolia Water US (MyWater)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    BASE_URL,
    DEFAULT_LEAK_ELEVATED_DAYS,
    DEFAULT_LEAK_ELEVATED_PCT,
    DOMAIN,
)
from .coordinator import VeoliaUSCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Veolia Water US binary sensor alerts from a config entry."""
    coordinator: VeoliaUSCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            VeoliaUSPossibleLeakBinarySensor(coordinator),
            VeoliaUSHighUsageBinarySensor(coordinator),
            VeoliaUSStaleReadingBinarySensor(coordinator),
        ]
    )


class _VeoliaUSBaseBinarySensor(
    CoordinatorEntity[VeoliaUSCoordinator], BinarySensorEntity
):
    """Base binary sensor attached to the Veolia account device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: VeoliaUSCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.account_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.account_id)},
            name=f"Veolia Water ({coordinator.account_id[-4:]})",
            manufacturer="Veolia North America",
            model="MyWater AMI Portal",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=f"{BASE_URL}/account-summary/{coordinator.account_id}",
        )


class VeoliaUSPossibleLeakBinarySensor(_VeoliaUSBaseBinarySensor):
    """Alert when continuous hourly flow or 3-day sustained elevated usage suggests a leak."""

    _attr_translation_key = "possible_leak"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:pipe-leak"

    def __init__(self, coordinator: VeoliaUSCoordinator) -> None:
        super().__init__(coordinator, "possible_leak")

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None or self.coordinator.data.analytics is None:
            return None
        return self.coordinator.data.analytics.possible_leak

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.coordinator.data is None or self.coordinator.data.analytics is None:
            return None
        a = self.coordinator.data.analytics
        return {
            "reason": a.leak_reason,
            "consecutive_nonzero_hours": a.consecutive_nonzero_hours,
            "continuous_hours_threshold": self.coordinator.leak_continuous_hours,
            "min_continuous_flow_gph": a.min_continuous_flow_gph,
            "consecutive_elevated_days": a.consecutive_elevated_days,
            "elevated_days_threshold": DEFAULT_LEAK_ELEVATED_DAYS,
            "elevated_pct_threshold": DEFAULT_LEAK_ELEVATED_PCT,
            "baseline_30d_daily_avg_gal": a.baseline_30d_daily_avg_gallons,
            "excluded_days": a.excluded_days,
            "exclusion_entities": self.coordinator.exclusion_entities,
        }


class VeoliaUSHighUsageBinarySensor(_VeoliaUSBaseBinarySensor):
    """Alert when yesterday's water consumption spikes above the trailing 30-day average."""

    _attr_translation_key = "high_usage_alert"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:water-alert"

    def __init__(self, coordinator: VeoliaUSCoordinator) -> None:
        super().__init__(coordinator, "high_usage_alert")

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None or self.coordinator.data.analytics is None:
            return None
        return self.coordinator.data.analytics.high_usage_alert

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.coordinator.data is None or self.coordinator.data.analytics is None:
            return None
        a = self.coordinator.data.analytics
        return {
            "yesterday_gallons": self.coordinator.data.yesterday_gallons,
            "baseline_30d_daily_avg_gal": a.baseline_30d_daily_avg_gallons,
            "percent_vs_30d_avg": a.yesterday_vs_30d_avg_pct,
            "threshold_pct": self.coordinator.high_usage_threshold_pct,
            "excluded_days": a.excluded_days,
            "exclusion_entities": self.coordinator.exclusion_entities,
        }


class VeoliaUSStaleReadingBinarySensor(_VeoliaUSBaseBinarySensor):
    """Diagnostic alert when no new AMI meter reading has been published within the threshold."""

    _attr_translation_key = "stale_reading_alert"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:clock-alert-outline"

    def __init__(self, coordinator: VeoliaUSCoordinator) -> None:
        super().__init__(coordinator, "stale_reading_alert")

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        last_valid = self.coordinator.data.last_valid_reading_utc
        if last_valid is None:
            return None
        age_hours = (datetime.now(timezone.utc) - last_valid).total_seconds() / 3600.0
        return age_hours > self.coordinator.stale_reading_hours

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.coordinator.data is None:
            return None
        last_valid = self.coordinator.data.last_valid_reading_utc
        age_hours = (
            round((datetime.now(timezone.utc) - last_valid).total_seconds() / 3600.0, 1)
            if last_valid is not None
            else None
        )
        return {
            "latest_reading_utc": last_valid.isoformat() if last_valid else None,
            "hours_since_reading": age_hours,
            "threshold_hours": self.coordinator.stale_reading_hours,
        }
