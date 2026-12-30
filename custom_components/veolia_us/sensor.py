"""Sensor entities for Veolia Water US (MyWater)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, PERCENTAGE, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    BASE_URL,
    DOMAIN,
    SESSION_CLOUDFLARE,
    SESSION_CONNECTED,
    SESSION_EXPIRED,
    UNIT_CCF,
)
from .coordinator import VeoliaUSCoordinator
from .models import VeoliaData
from .stats import consumption_statistic_id, cost_statistic_id, gallons_to_configured_unit


@dataclass(frozen=True, kw_only=True)
class VeoliaUSSensorDescription(SensorEntityDescription):
    """Describes a Veolia Water US sensor entity."""

    value_fn: Callable[[VeoliaData, str], Any]
    attrs_fn: Callable[[VeoliaData, str], dict[str, Any]] | None = None
    uses_volume_unit: bool = False


def _volume_unit(unit: str) -> str:
    return (
        UnitOfVolume.CENTUM_CUBIC_FEET
        if unit.upper() == UNIT_CCF
        else UnitOfVolume.GALLONS
    )


SENSORS: tuple[VeoliaUSSensorDescription, ...] = (
    VeoliaUSSensorDescription(
        key="current_bill_usage",
        translation_key="current_bill_usage",
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        uses_volume_unit=True,
        value_fn=lambda data, unit: gallons_to_configured_unit(
            data.summary.current_bill_gallons, unit
        ),
        attrs_fn=lambda data, _: {
            "gallons": data.summary.current_bill_gallons,
            "statistic_id": consumption_statistic_id(data.summary.account_id),
        },
    ),
    VeoliaUSSensorDescription(
        key="yesterday_usage",
        translation_key="yesterday_usage",
        device_class=SensorDeviceClass.WATER,
        uses_volume_unit=True,
        value_fn=lambda data, unit: gallons_to_configured_unit(
            data.yesterday_gallons, unit
        ),
        attrs_fn=lambda data, _: {"gallons": data.yesterday_gallons},
    ),
    VeoliaUSSensorDescription(
        key="last_7_days_usage",
        translation_key="last_7_days_usage",
        device_class=SensorDeviceClass.WATER,
        uses_volume_unit=True,
        value_fn=lambda data, unit: gallons_to_configured_unit(
            data.last_7d_gallons, unit
        ),
        attrs_fn=lambda data, _: {"gallons": data.last_7d_gallons},
    ),
    VeoliaUSSensorDescription(
        key="last_30_days_usage",
        translation_key="last_30_days_usage",
        device_class=SensorDeviceClass.WATER,
        uses_volume_unit=True,
        value_fn=lambda data, unit: gallons_to_configured_unit(
            data.last_30d_gallons, unit
        ),
        attrs_fn=lambda data, _: {"gallons": data.last_30d_gallons},
    ),
    VeoliaUSSensorDescription(
        key="daily_average_7d",
        translation_key="daily_average_7d",
        icon="mdi:chart-line",
        uses_volume_unit=True,
        value_fn=lambda data, unit: (
            gallons_to_configured_unit(data.analytics.daily_avg_7d_gallons, unit)
            if data.analytics
            else None
        ),
        attrs_fn=lambda data, _: (
            {
                "gallons": data.analytics.daily_avg_7d_gallons,
                "days_counted": data.analytics.days_in_7d,
            }
            if data.analytics
            else {}
        ),
    ),
    VeoliaUSSensorDescription(
        key="daily_average_30d",
        translation_key="daily_average_30d",
        icon="mdi:chart-line",
        uses_volume_unit=True,
        value_fn=lambda data, unit: (
            gallons_to_configured_unit(data.analytics.daily_avg_30d_gallons, unit)
            if data.analytics
            else None
        ),
        attrs_fn=lambda data, _: (
            {
                "gallons": data.analytics.daily_avg_30d_gallons,
                "days_counted": data.analytics.days_in_30d,
            }
            if data.analytics
            else {}
        ),
    ),
    VeoliaUSSensorDescription(
        key="week_over_week_change",
        translation_key="week_over_week_change",
        icon="mdi:trending-up",
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data, _: (
            data.analytics.week_over_week_change_pct if data.analytics else None
        ),
        attrs_fn=lambda data, _: (
            {
                "last_7d_gallons": data.last_7d_gallons,
                "prior_7d_gallons": data.analytics.prior_7d_gallons,
                "yesterday_vs_30d_avg_pct": data.analytics.yesterday_vs_30d_avg_pct,
            }
            if data.analytics
            else {}
        ),
    ),
    VeoliaUSSensorDescription(
        key="meter_register",
        translation_key="meter_register",
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfVolume.CENTUM_CUBIC_FEET,
        value_fn=lambda data, _: data.summary.meter.current_reading,
        attrs_fn=lambda data, _: {
            "previous_reading": data.summary.meter.previous_reading,
            "meter_number": data.summary.meter.meter_number,
            "read_type": data.summary.meter.read_type,
        },
    ),
    VeoliaUSSensorDescription(
        key="last_billed_usage",
        translation_key="last_billed_usage",
        device_class=SensorDeviceClass.WATER,
        uses_volume_unit=True,
        value_fn=lambda data, unit: (
            data.summary.meter.total_usage_ccf
            if unit.upper() == UNIT_CCF
            else data.summary.meter.total_usage_gallons
        ),
        attrs_fn=lambda data, _: {
            "ccf": data.summary.meter.total_usage_ccf,
            "gallons": data.summary.meter.total_usage_gallons,
            "service_start": (
                data.summary.service_start.isoformat() if data.summary.service_start else None
            ),
            "service_end": (
                data.summary.service_end.isoformat() if data.summary.service_end else None
            ),
        },
    ),
    VeoliaUSSensorDescription(
        key="balance_due",
        translation_key="balance_due",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        value_fn=lambda data, _: data.summary.balance_due,
        attrs_fn=lambda data, _: {
            "due_date": (
                data.summary.due_date.isoformat()
                if data.summary.due_date
                else data.summary.due_date_raw
            ),
            "bill_date": (
                data.summary.bill_date.isoformat() if data.summary.bill_date else None
            ),
            "service_start": (
                data.summary.service_start.isoformat() if data.summary.service_start else None
            ),
            "service_end": (
                data.summary.service_end.isoformat() if data.summary.service_end else None
            ),
        },
    ),
    VeoliaUSSensorDescription(
        key="due_date",
        translation_key="due_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda data, _: data.summary.due_date,
        attrs_fn=lambda data, _: {"raw": data.summary.due_date_raw},
    ),
    VeoliaUSSensorDescription(
        key="last_payment",
        translation_key="last_payment",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        value_fn=lambda data, _: data.summary.last_payment_amount,
        attrs_fn=lambda data, _: {
            "payment_date": (
                data.summary.last_payment_date.isoformat()
                if data.summary.last_payment_date
                else None
            )
        },
    ),
    VeoliaUSSensorDescription(
        key="bill_consumption_charge",
        translation_key="bill_consumption_charge",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        value_fn=lambda data, _: (
            data.bill_breakdown.consumption_charge if data.bill_breakdown else None
        ),
        attrs_fn=lambda data, _: {
            "effective_rate_per_gallon": (
                round(data.bill_breakdown.effective_rate_per_gallon, 5)
                if data.bill_breakdown and data.bill_breakdown.effective_rate_per_gallon
                else None
            ),
            "effective_rate_per_ccf": (
                round(data.bill_breakdown.effective_rate_per_ccf, 4)
                if data.bill_breakdown and data.bill_breakdown.effective_rate_per_ccf
                else None
            ),
            "cost_statistic_id": cost_statistic_id(data.summary.account_id),
        },
    ),
    VeoliaUSSensorDescription(
        key="bill_base_charge",
        translation_key="bill_base_charge",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        value_fn=lambda data, _: (
            data.bill_breakdown.base_charge if data.bill_breakdown else None
        ),
    ),
    VeoliaUSSensorDescription(
        key="bill_fees_taxes",
        translation_key="bill_fees_taxes",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        value_fn=lambda data, _: (
            data.bill_breakdown.fee_surcharge_tax if data.bill_breakdown else None
        ),
    ),
    VeoliaUSSensorDescription(
        key="latest_meter_reading_time",
        translation_key="latest_meter_reading_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data, _: data.last_valid_reading_utc,
        attrs_fn=lambda data, _: {
            "hourly_points_fetched": len(data.hourly_points),
            "valid_hourly_points": sum(1 for p in data.hourly_points if p.is_valid_reading),
            "statistic_id": consumption_statistic_id(data.summary.account_id),
        },
    ),
    VeoliaUSSensorDescription(
        key="unread_messages",
        translation_key="unread_messages",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:email-outline",
        value_fn=lambda data, _: data.unread_messages,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Veolia Water US sensors from a config entry."""
    coordinator: VeoliaUSCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        VeoliaUSSensor(coordinator, description) for description in SENSORS
    ]
    entities.append(VeoliaUSSessionStatusSensor(coordinator))
    async_add_entities(entities)


class VeoliaUSSensor(CoordinatorEntity[VeoliaUSCoordinator], SensorEntity):
    """Representation of a Veolia Water US sensor."""

    entity_description: VeoliaUSSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: VeoliaUSCoordinator,
        description: VeoliaUSSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.account_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.account_id)},
            name=f"Veolia Water ({coordinator.account_id[-4:]})",
            manufacturer="Veolia North America",
            model="MyWater AMI Portal",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=f"{BASE_URL}/account-summary/{coordinator.account_id}",
        )

    @property
    def native_unit_of_measurement(self) -> str | None:
        if self.entity_description.uses_volume_unit:
            return _volume_unit(self.coordinator.configured_unit)
        return self.entity_description.native_unit_of_measurement

    @property
    def native_value(self) -> Any:
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(
            self.coordinator.data, self.coordinator.configured_unit
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.coordinator.data is None or self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(
            self.coordinator.data, self.coordinator.configured_unit
        )


class VeoliaUSSessionStatusSensor(CoordinatorEntity[VeoliaUSCoordinator], SensorEntity):
    """Diagnostic sensor reporting current MyWater portal session health."""

    _attr_has_entity_name = True
    _attr_translation_key = "session_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [SESSION_CONNECTED, SESSION_EXPIRED, SESSION_CLOUDFLARE]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: VeoliaUSCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.account_id}_session_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.account_id)},
            name=f"Veolia Water ({coordinator.account_id[-4:]})",
            manufacturer="Veolia North America",
            model="MyWater AMI Portal",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=f"{BASE_URL}/account-summary/{coordinator.account_id}",
        )

    @property
    def available(self) -> bool:
        return True

    @property
    def icon(self) -> str:
        if self.coordinator.session_status == SESSION_CONNECTED:
            return "mdi:check-circle-outline"
        return "mdi:alert-circle-outline"

    @property
    def native_value(self) -> str:
        return self.coordinator.session_status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        fetched = (
            self.coordinator.data.fetched_at_utc.isoformat()
            if self.coordinator.data and self.coordinator.data.fetched_at_utc
            else None
        )
        return {
            "last_error": self.coordinator.last_auth_error,
            "last_successful_sync": fetched,
            "keepalive_interval_seconds": self.coordinator.effective_keepalive_seconds,
            "account_id": self.coordinator.account_id,
        }
