"""Veolia Water US (MyWater) integration for Home Assistant."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from .const import (
    CONF_ACCOUNT_ID,
    CONF_COOKIES,
    CONF_USER_AGENT,
    DOMAIN,
    PLATFORMS,
    SESSION_CONNECTED,
)
from .parser import parse_cookie_input

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant, ServiceCall

_LOGGER = logging.getLogger(__name__)
SERVICE_UPDATE_SESSION = "update_session"
SERVICE_IMPORT_DATA = "import_data"

try:
    from homeassistant.helpers import config_validation as cv

    CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
except ImportError:  # Standalone unit tests run without homeassistant installed
    CONFIG_SCHEMA = None


def _normalize_account_id(raw: Any) -> str:
    """Normalize a 10-digit portal account ID or 14-digit display number (1000-prefixed)."""
    cleaned = str(raw or "").strip()
    if len(cleaned) == 14 and cleaned.startswith("1000") and cleaned.isdigit():
        return cleaned[4:]
    return cleaned


def normalize_service_cookies(
    raw_cookies: dict[str, Any] | str,
    user_agent: str | None = None,
) -> tuple[dict[str, str], str | None]:
    """Normalize cookies passed to the update_session service (dict, header, or cURL)."""
    if isinstance(raw_cookies, dict):
        cleaned = {
            str(k).strip(): str(v).strip()
            for k, v in raw_cookies.items()
            if str(k).strip() and str(v).strip()
        }
        return cleaned, (user_agent.strip() if user_agent else None)

    parsed, detected_ua = parse_cookie_input(str(raw_cookies))
    final_ua = (user_agent or detected_ua or "").strip() or None
    return parsed, final_ua


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register domain-level services (available even while an entry awaits reauth)."""
    import voluptuous as vol
    from homeassistant.exceptions import HomeAssistantError, Unauthorized
    from homeassistant.helpers import config_validation as cv

    if (
        hass.services.has_service(DOMAIN, SERVICE_UPDATE_SESSION)
        and hass.services.has_service(DOMAIN, SERVICE_IMPORT_DATA)
    ):
        return True

    async def _require_admin(call: ServiceCall) -> None:
        if call.context.user_id is not None:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise Unauthorized(
                    context=call.context,
                    permission="admin",
                )

    service_schema = vol.Schema(
        {
            vol.Required("cookies"): vol.Any(cv.string, dict),
            vol.Optional("user_agent"): cv.string,
            vol.Optional("account_id"): cv.string,
            vol.Optional("refresh", default=True): cv.boolean,
        }
    )

    import_schema = vol.Schema(
        {
            vol.Optional("account_id"): cv.string,
            vol.Optional("account_summary_html"): cv.string,
            vol.Optional("bill_detail_html"): cv.string,
            vol.Optional("unread_messages"): vol.Any(int, cv.string),
            vol.Optional("hourly_csv"): vol.Any(cv.string, [cv.string]),
            vol.Optional("daily_csv"): cv.string,
        }
    )

    async def _handle_update_session(call: ServiceCall) -> None:
        await _require_admin(call)

        cookies, ua = normalize_service_cookies(
            call.data["cookies"], call.data.get("user_agent")
        )
        if not cookies:
            raise HomeAssistantError(
                "No valid cookies were provided to veolia_us.update_session."
            )

        target_account = _normalize_account_id(call.data.get("account_id"))
        should_refresh = bool(call.data.get("refresh", True))
        entries = hass.config_entries.async_entries(DOMAIN)
        matched = [
            entry
            for entry in entries
            if not target_account
            or _normalize_account_id(entry.data.get(CONF_ACCOUNT_ID)) == target_account
        ]
        if not matched:
            raise HomeAssistantError(
                f"No Veolia Water US config entry found"
                + (f" for account_id={target_account}" if target_account else "")
                + ". Add the Veolia Water US integration first."
            )

        for entry in matched:
            new_data = dict(entry.data)
            new_data[CONF_COOKIES] = cookies
            if ua:
                new_data[CONF_USER_AGENT] = ua
            coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
            if new_data != dict(entry.data):
                has_listeners = bool(getattr(entry, "update_listeners", None))
                if coordinator is not None and has_listeners:
                    coordinator._suppress_next_reload = True  # noqa: SLF001
                changed = hass.config_entries.async_update_entry(entry, data=new_data)
                if changed is False and coordinator is not None and has_listeners:
                    coordinator._suppress_next_reload = False  # noqa: SLF001

            if entry.disabled_by is not None:
                continue

            if coordinator is not None:
                await coordinator.async_apply_session_cookies(
                    cookies, ua, refresh=should_refresh
                )
            elif should_refresh:
                # Entry was unloaded or awaiting reauth — reload to recover automatically
                await hass.config_entries.async_reload(entry.entry_id)

        _LOGGER.info(
            "Updated Veolia Water US session cookies for %d config entry(s)",
            len(matched),
        )

    async def _handle_import_data(call: ServiceCall) -> None:
        await _require_admin(call)

        has_payload = any(
            call.data.get(k) is not None
            for k in (
                "account_summary_html",
                "bill_detail_html",
                "unread_messages",
                "hourly_csv",
                "daily_csv",
            )
        )
        if not has_payload:
            raise HomeAssistantError(
                "veolia_us.import_data requires at least one of account_summary_html, "
                "bill_detail_html, unread_messages, hourly_csv, or daily_csv."
            )

        target_account = _normalize_account_id(call.data.get("account_id"))
        entries = hass.config_entries.async_entries(DOMAIN)
        matched = [
            entry
            for entry in entries
            if entry.disabled_by is None
            and (
                not target_account
                or _normalize_account_id(entry.data.get(CONF_ACCOUNT_ID)) == target_account
            )
        ]
        if not matched:
            raise HomeAssistantError(
                "No enabled Veolia Water US config entry found"
                + (f" for account_id={target_account}" if target_account else "")
                + "."
            )

        imported_entries = 0
        for entry in matched:
            coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
            if coordinator is None:
                continue
            await coordinator.async_import_browser_data(
                account_summary_html=call.data.get("account_summary_html"),
                bill_detail_html=call.data.get("bill_detail_html"),
                unread_messages=call.data.get("unread_messages"),
                hourly_csv=call.data.get("hourly_csv"),
                daily_csv=call.data.get("daily_csv"),
            )
            imported_entries += 1

        if imported_entries == 0:
            raise HomeAssistantError(
                "Veolia Water US integration is not currently loaded; reload it first."
            )

        _LOGGER.info(
            "Imported browser-fetched Veolia Water US data for %d config entry(s)",
            imported_entries,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_UPDATE_SESSION):
        hass.services.async_register(
            DOMAIN,
            SERVICE_UPDATE_SESSION,
            _handle_update_session,
            schema=service_schema,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_IMPORT_DATA):
        hass.services.async_register(
            DOMAIN,
            SERVICE_IMPORT_DATA,
            _handle_import_data,
            schema=import_schema,
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Veolia Water US from a config entry."""
    from .coordinator import VeoliaUSCoordinator

    # Ensure service is registered even if entry was added via UI without yaml setup
    await async_setup(hass, {})

    coordinator = VeoliaUSCoordinator(hass, entry)
    try:
        await coordinator.async_load_cached_data()
        if coordinator.browser_sync_only:
            coordinator._mark_session_connected()  # noqa: SLF001
            if coordinator.data is not None:
                coordinator.async_set_updated_data(coordinator.data)
            else:
                await coordinator.async_config_entry_first_refresh()
        elif coordinator.has_fresh_cached_data() and coordinator.data is not None:
            _LOGGER.debug(
                "Using fresh cached Veolia snapshot on startup for account %s "
                "(skipping immediate portal poll)",
                coordinator.account_id[-4:],
            )
            coordinator._mark_session_connected()  # noqa: SLF001
            coordinator.async_set_updated_data(coordinator.data)
        else:
            await coordinator.async_config_entry_first_refresh()
    except Exception:
        await coordinator.async_shutdown()
        raise
    if not coordinator.browser_sync_only and coordinator.session_status == SESSION_CONNECTED:
        autologout_s = (
            coordinator.data.summary.autologout_timeout_seconds
            if coordinator.data and coordinator.data.summary
            else None
        )
        coordinator.start_keepalive(autologout_s)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload integration on options or reconfigure changes, skipping internal cookie rotation."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is not None and coordinator._suppress_next_reload:  # noqa: SLF001
        coordinator._suppress_next_reload = False  # noqa: SLF001
        _LOGGER.debug(
            "Skipping reload for %s (internal cookie persistence only)",
            entry.entry_id,
        )
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Veolia Water US config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    coordinator = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if coordinator is not None:
        await coordinator.async_shutdown()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up cached snapshot storage and repair issues when entry is removed."""
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.helpers.storage import Store

    account_id = entry.data.get(CONF_ACCOUNT_ID)
    if not account_id:
        return
    try:
        store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{account_id}")
        await store.async_remove()
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not remove Veolia storage for %s: %s", account_id, err)
    try:
        ir.async_delete_issue(hass, DOMAIN, f"session_expired_{account_id}")
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not delete Veolia repair issue for %s: %s", account_id, err)
