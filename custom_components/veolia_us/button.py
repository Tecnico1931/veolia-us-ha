"""Button entities for Veolia Water US (MyWater)."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import BASE_URL, DOMAIN
from .coordinator import VeoliaUSCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Veolia Water US button entities."""
    coordinator: VeoliaUSCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            VeoliaUSRefreshButton(coordinator),
            VeoliaUSBackfillButton(coordinator),
        ]
    )


class _VeoliaUSBaseButton(CoordinatorEntity[VeoliaUSCoordinator], ButtonEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Keep diagnostic refresh/backfill buttons pressable even after transient errors."""
        return True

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


class VeoliaUSRefreshButton(_VeoliaUSBaseButton):
    """Trigger an immediate incremental refresh."""

    _attr_translation_key = "refresh"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: VeoliaUSCoordinator) -> None:
        super().__init__(coordinator, "refresh")

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class VeoliaUSBackfillButton(_VeoliaUSBaseButton):
    """Trigger a full historical hourly backfill into HA Recorder."""

    _attr_translation_key = "full_backfill"
    _attr_icon = "mdi:history"

    def __init__(self, coordinator: VeoliaUSCoordinator) -> None:
        super().__init__(coordinator, "full_backfill")

    async def async_press(self) -> None:
        await self.coordinator.async_request_full_backfill()
