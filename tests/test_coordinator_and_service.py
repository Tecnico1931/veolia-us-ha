"""Unit tests for coordinator gap-recovery window and update_session service guards."""
from __future__ import annotations

import asyncio
import sys
import types
import unittest
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")


def _install_ha_shims() -> tuple[type[Exception], type[Exception]]:
    """Install minimal Home Assistant stubs so __init__.py and coordinator.py import cleanly."""
    if "voluptuous" not in sys.modules:
        vol = types.ModuleType("voluptuous")

        class _Marker:
            def __init__(self, key: str, default: object = None) -> None:
                self.key = key
                self.default = default

        vol.Schema = lambda s: s  # type: ignore[attr-defined]
        vol.Required = lambda k, **kw: _Marker(k)  # type: ignore[attr-defined]
        vol.Optional = lambda k, **kw: _Marker(k, kw.get("default"))  # type: ignore[attr-defined]
        vol.Any = lambda *args: args  # type: ignore[attr-defined]
        sys.modules["voluptuous"] = vol

    if "homeassistant" not in sys.modules:
        ha = types.ModuleType("homeassistant")
        sys.modules["homeassistant"] = ha

    if "homeassistant.exceptions" not in sys.modules:
        exc_mod = types.ModuleType("homeassistant.exceptions")

        class HomeAssistantError(Exception):
            pass

        class Unauthorized(HomeAssistantError):
            def __init__(self, *args: object, **kwargs: object) -> None:
                super().__init__(*args)
                self.kwargs = kwargs

        exc_mod.HomeAssistantError = HomeAssistantError  # type: ignore[attr-defined]
        exc_mod.Unauthorized = Unauthorized  # type: ignore[attr-defined]
        sys.modules["homeassistant.exceptions"] = exc_mod
    else:
        exc_mod = sys.modules["homeassistant.exceptions"]

    if "homeassistant.config_entries" not in sys.modules:
        ce = types.ModuleType("homeassistant.config_entries")
        ce.ConfigEntry = object  # type: ignore[attr-defined]
        sys.modules["homeassistant.config_entries"] = ce

    if "homeassistant.core" not in sys.modules:
        core = types.ModuleType("homeassistant.core")
        core.CALLBACK_TYPE = object  # type: ignore[attr-defined]
        core.HomeAssistant = object  # type: ignore[attr-defined]
        core.ServiceCall = object  # type: ignore[attr-defined]
        sys.modules["homeassistant.core"] = core

    if "homeassistant.helpers" not in sys.modules:
        helpers = types.ModuleType("homeassistant.helpers")
        sys.modules["homeassistant.helpers"] = helpers

    if "homeassistant.helpers.config_validation" not in sys.modules:
        cv = types.ModuleType("homeassistant.helpers.config_validation")
        cv.string = str  # type: ignore[attr-defined]
        cv.boolean = bool  # type: ignore[attr-defined]
        cv.config_entry_only_config_schema = lambda domain: {"domain": domain}  # type: ignore[attr-defined]
        sys.modules["homeassistant.helpers.config_validation"] = cv

    if "homeassistant.helpers.issue_registry" not in sys.modules:
        ir = types.ModuleType("homeassistant.helpers.issue_registry")
        ir.IssueSeverity = types.SimpleNamespace(WARNING="warning")  # type: ignore[attr-defined]
        ir.async_create_issue = lambda *a, **kw: None  # type: ignore[attr-defined]
        ir.async_delete_issue = lambda *a, **kw: None  # type: ignore[attr-defined]
        sys.modules["homeassistant.helpers.issue_registry"] = ir

    if "homeassistant.helpers.event" not in sys.modules:
        ev = types.ModuleType("homeassistant.helpers.event")
        ev.async_track_time_interval = lambda *a, **kw: (lambda: None)  # type: ignore[attr-defined]
        sys.modules["homeassistant.helpers.event"] = ev

    if "homeassistant.helpers.storage" not in sys.modules:
        st = types.ModuleType("homeassistant.helpers.storage")

        class _Store:
            def __init__(self, *args: object, **kwargs: object) -> None:
                pass

            def __class_getitem__(cls, _item: object) -> type[_Store]:
                return cls

        st.Store = _Store  # type: ignore[attr-defined]
        sys.modules["homeassistant.helpers.storage"] = st

    if "homeassistant.helpers.update_coordinator" not in sys.modules:
        uc = types.ModuleType("homeassistant.helpers.update_coordinator")

        class _DataUpdateCoordinator:
            def __class_getitem__(cls, _item: object) -> type[_DataUpdateCoordinator]:
                return cls

            def __init__(self, hass: object, logger: object, *, name: str, update_interval: object) -> None:
                self.hass = hass
                self.logger = logger
                self.name = name
                self.update_interval = update_interval
                self.data = None

        class _UpdateFailed(Exception):
            pass

        uc.DataUpdateCoordinator = _DataUpdateCoordinator  # type: ignore[attr-defined]
        uc.UpdateFailed = _UpdateFailed  # type: ignore[attr-defined]
        sys.modules["homeassistant.helpers.update_coordinator"] = uc

    return exc_mod.HomeAssistantError, exc_mod.Unauthorized  # type: ignore[attr-defined]


HomeAssistantError, Unauthorized = _install_ha_shims()

from custom_components.veolia_us import async_setup  # noqa: E402
from custom_components.veolia_us.const import (  # noqa: E402
    CONF_ACCOUNT_ID,
    CONF_COOKIES,
    CONF_USER_AGENT,
    DOMAIN,
)
from custom_components.veolia_us.coordinator import compute_hourly_fetch_start  # noqa: E402


class TestComputeHourlyFetchStart(unittest.TestCase):
    def test_full_backfill_uses_backfill_days(self) -> None:
        now_local = datetime(2026, 12, 29, 10, 0, tzinfo=NY_TZ)
        start = compute_hourly_fetch_start(
            now_local,
            backfill_days=90,
            run_full_backfill=True,
            last_valid_reading_utc=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(start, date(2026, 9, 30))

    def test_normal_incremental_refresh_uses_72h_rolling_window(self) -> None:
        now_local = datetime(2026, 12, 29, 10, 0, tzinfo=NY_TZ)
        # Last valid reading was ~18h ago (normal AMI lag)
        last_valid = datetime(2026, 12, 28, 16, 0, tzinfo=timezone.utc)
        start = compute_hourly_fetch_start(
            now_local,
            backfill_days=90,
            run_full_backfill=False,
            last_valid_reading_utc=last_valid,
        )
        self.assertEqual(start, date(2026, 12, 26))

    def test_outage_longer_than_72h_automatically_extends_back_to_fill_gap(self) -> None:
        now_local = datetime(2026, 12, 29, 10, 0, tzinfo=NY_TZ)
        # Session expired for 6 days: last valid reading was Dec 22
        last_valid = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
        start = compute_hourly_fetch_start(
            now_local,
            backfill_days=90,
            run_full_backfill=False,
            last_valid_reading_utc=last_valid,
        )
        # 1-day overlap before Dec 22 -> Dec 21
        self.assertEqual(start, date(2026, 12, 21))

    def test_very_long_outage_is_capped_at_backfill_days(self) -> None:
        now_local = datetime(2026, 12, 29, 10, 0, tzinfo=NY_TZ)
        last_valid = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        start = compute_hourly_fetch_start(
            now_local,
            backfill_days=90,
            run_full_backfill=False,
            last_valid_reading_utc=last_valid,
        )
        self.assertEqual(start, date(2026, 9, 30))


class _FakeServices:
    def __init__(self) -> None:
        self.handlers: dict[tuple[str, str], object] = {}

    def has_service(self, domain: str, service: str) -> bool:
        return (domain, service) in self.handlers

    def async_register(self, domain: str, service: str, handler: object, schema: object = None) -> None:
        self.handlers[(domain, service)] = handler


class _FakeConfigEntries:
    def __init__(self, entries: list[types.SimpleNamespace], *, return_value: bool = True) -> None:
        self._entries = entries
        self.update_calls: list[dict[str, object]] = []
        self.return_value = return_value

    def async_entries(self, domain: str) -> list[types.SimpleNamespace]:
        return list(self._entries)

    def async_update_entry(self, entry: types.SimpleNamespace, *, data: dict[str, object]) -> bool:
        self.update_calls.append(dict(data))
        if not self.return_value:
            return False
        entry.data = dict(data)
        return True

    async def async_reload(self, entry_id: str) -> None:
        return None


class _FakeAuth:
    def __init__(self, users: dict[str, types.SimpleNamespace]) -> None:
        self._users = users

    async def async_get_user(self, user_id: str) -> types.SimpleNamespace | None:
        return self._users.get(user_id)


class _FakeCoordinator:
    def __init__(self) -> None:
        self._suppress_next_reload = False
        self.applied: list[tuple[dict[str, str], str | None, bool]] = []
        self.imported: list[dict[str, object]] = []

    async def async_apply_session_cookies(
        self,
        cookies: dict[str, str],
        user_agent: str | None = None,
        *,
        refresh: bool = True,
    ) -> None:
        self.applied.append((dict(cookies), user_agent, refresh))

    async def async_import_browser_data(self, **kwargs: object) -> None:
        self.imported.append(dict(kwargs))


class TestUpdateSessionService(unittest.TestCase):
    def _make_hass(
        self,
        *,
        cookies: dict[str, str],
        ua: str = "TestUA/1.0",
        update_returns: bool = True,
        users: dict[str, types.SimpleNamespace] | None = None,
    ) -> tuple[types.SimpleNamespace, _FakeCoordinator, _FakeConfigEntries]:
        entry = types.SimpleNamespace(
            entry_id="entry_1",
            disabled_by=None,
            data={
                CONF_ACCOUNT_ID: "1234567890",
                CONF_COOKIES: dict(cookies),
                CONF_USER_AGENT: ua,
            },
        )
        coord = _FakeCoordinator()
        ce = _FakeConfigEntries([entry], return_value=update_returns)
        hass = types.SimpleNamespace(
            services=_FakeServices(),
            config_entries=ce,
            auth=_FakeAuth(
                users
                if users is not None
                else {
                    "admin_1": types.SimpleNamespace(is_admin=True),
                    "user_1": types.SimpleNamespace(is_admin=False),
                }
            ),
            data={DOMAIN: {"entry_1": coord}},
        )
        return hass, coord, ce

    def test_identical_cookies_do_not_leave_suppress_reload_stuck(self) -> None:
        hass, coord, ce = self._make_hass(cookies={"SSESSabc": "same"})
        asyncio.run(async_setup(hass, {}))
        handler = hass.services.handlers[(DOMAIN, "update_session")]

        call = types.SimpleNamespace(
            data={"cookies": {"SSESSabc": "same"}, "user_agent": "TestUA/1.0", "refresh": False},
            context=types.SimpleNamespace(user_id="admin_1"),
        )
        asyncio.run(handler(call))

        self.assertEqual(len(ce.update_calls), 0)
        self.assertFalse(coord._suppress_next_reload)
        self.assertEqual(len(coord.applied), 1)

    def test_changed_cookies_reset_suppress_flag_if_update_returns_false(self) -> None:
        hass, coord, ce = self._make_hass(cookies={"SSESSabc": "old"}, update_returns=False)
        asyncio.run(async_setup(hass, {}))
        handler = hass.services.handlers[(DOMAIN, "update_session")]

        call = types.SimpleNamespace(
            data={"cookies": {"SSESSabc": "new"}, "refresh": False},
            context=types.SimpleNamespace(user_id=None),
        )
        asyncio.run(handler(call))

        self.assertEqual(len(ce.update_calls), 1)
        self.assertFalse(coord._suppress_next_reload)

    def test_non_admin_user_is_rejected_with_unauthorized(self) -> None:
        hass, coord, ce = self._make_hass(cookies={"SSESSabc": "old"})
        asyncio.run(async_setup(hass, {}))
        handler = hass.services.handlers[(DOMAIN, "update_session")]

        call = types.SimpleNamespace(
            data={"cookies": {"SSESSabc": "hijacked"}, "refresh": False},
            context=types.SimpleNamespace(user_id="user_1"),
        )
        with self.assertRaises(Unauthorized):
            asyncio.run(handler(call))

        self.assertEqual(len(ce.update_calls), 0)
        self.assertEqual(len(coord.applied), 0)

    def test_import_data_service_routes_payload_and_enforces_admin(self) -> None:
        hass, coord, _ce = self._make_hass(cookies={"SSESSabc": "old"})
        asyncio.run(async_setup(hass, {}))
        handler = hass.services.handlers[(DOMAIN, "import_data")]

        non_admin_call = types.SimpleNamespace(
            data={"account_summary_html": "<html>ok</html>"},
            context=types.SimpleNamespace(user_id="user_1"),
        )
        with self.assertRaises(Unauthorized):
            asyncio.run(handler(non_admin_call))
        self.assertEqual(len(coord.imported), 0)

        empty_call = types.SimpleNamespace(
            data={},
            context=types.SimpleNamespace(user_id="admin_1"),
        )
        with self.assertRaises(HomeAssistantError):
            asyncio.run(handler(empty_call))

        admin_call = types.SimpleNamespace(
            data={
                "account_id": "1234567890",
                "account_summary_html": "<html>summary</html>",
                "hourly_csv": ["h1", "h2"],
                "daily_csv": "d1",
            },
            context=types.SimpleNamespace(user_id="admin_1"),
        )
        asyncio.run(handler(admin_call))
        self.assertEqual(len(coord.imported), 1)
        self.assertEqual(coord.imported[0]["hourly_csv"], ["h1", "h2"])
        self.assertEqual(coord.imported[0]["daily_csv"], "d1")

        # 14-digit display account number (1000-prefixed) should also match 10-digit entry
        display_acct_call = types.SimpleNamespace(
            data={
                "account_id": "10001234567890",
                "account_summary_html": "<html>summary2</html>",
            },
            context=types.SimpleNamespace(user_id="admin_1"),
        )
        asyncio.run(handler(display_acct_call))
        self.assertEqual(len(coord.imported), 2)


if __name__ == "__main__":
    unittest.main()
