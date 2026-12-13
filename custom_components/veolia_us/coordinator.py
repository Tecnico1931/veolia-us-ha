"""DataUpdateCoordinator for Veolia Water US (MyWater)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    VeoliaAuthError,
    VeoliaCloudflareError,
    VeoliaConnectionError,
    VeoliaError,
    VeoliaUSClient,
)
from .const import (
    CONF_ACCOUNT_ID,
    CONF_ACCOUNT_LABEL,
    CONF_AUTH_METHOD,
    CONF_BACKFILL_DAYS,
    CONF_COOKIES,
    CONF_IMPORT_COST_STATS,
    CONF_KEEPALIVE_MINUTES,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_UNIT,
    CONF_USER_AGENT,
    CONF_USERNAME,
    DEFAULT_BACKFILL_DAYS,
    DEFAULT_KEEPALIVE_MINUTES,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DEFAULT_UNIT,
    DOMAIN,
    FLAG_NO_DATA,
    ROLLING_REWRITE_HOURS,
    UNIT_GAL,
)
from .models import DailyUsagePoint, VeoliaData
from .stats import async_import_hourly_statistics

_LOGGER = logging.getLogger(__name__)


class VeoliaUSCoordinator(DataUpdateCoordinator[VeoliaData]):
    """Coordinator polling mywater.veolia.us and backfilling Recorder statistics."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.last_options: dict[str, object] = dict(entry.options)
        self.account_id: str = entry.data[CONF_ACCOUNT_ID]
        self.account_label: str | None = entry.data.get(CONF_ACCOUNT_LABEL)
        self._backfill_completed = False
        self._force_backfill = False
        self._unsub_keepalive: CALLBACK_TYPE | None = None
        self._effective_keepalive_seconds: int | None = None

        scan_hours = int(
            entry.options.get(
                CONF_SCAN_INTERVAL_HOURS,
                entry.data.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS),
            )
        )

        self.client = VeoliaUSClient(
            cookies=dict(entry.data.get(CONF_COOKIES, {})),
            user_agent=entry.data.get(CONF_USER_AGENT),
            username=entry.data.get(CONF_USERNAME),
            password=entry.data.get(CONF_PASSWORD),
        )

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.account_id}",
            update_interval=timedelta(hours=max(1, scan_hours)),
        )

    @property
    def configured_unit(self) -> str:
        return str(self.entry.options.get(CONF_UNIT, self.entry.data.get(CONF_UNIT, DEFAULT_UNIT)))

    @property
    def backfill_days(self) -> int:
        return int(
            self.entry.options.get(
                CONF_BACKFILL_DAYS,
                self.entry.data.get(CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS),
            )
        )

    @property
    def import_cost_stats(self) -> bool:
        return bool(
            self.entry.options.get(
                CONF_IMPORT_COST_STATS,
                self.entry.data.get(CONF_IMPORT_COST_STATS, False),
            )
        )

    @property
    def keepalive_minutes(self) -> int:
        return int(
            self.entry.options.get(
                CONF_KEEPALIVE_MINUTES,
                self.entry.data.get(CONF_KEEPALIVE_MINUTES, DEFAULT_KEEPALIVE_MINUTES),
            )
        )

    def start_keepalive(self, autologout_timeout_seconds: int | None = None) -> None:
        """Schedule periodic session + drupal/autologout keep-alive pings."""
        minutes = self.keepalive_minutes
        if minutes <= 0:
            self.stop_keepalive()
            return

        target_seconds = minutes * 60
        if autologout_timeout_seconds and autologout_timeout_seconds > 60:
            # Stay well inside Drupal autologout's server-configured timeout (<= 45%)
            adaptive = max(120, int(autologout_timeout_seconds * 0.45))
            target_seconds = min(target_seconds, adaptive)

        if (
            self._unsub_keepalive is not None
            and self._effective_keepalive_seconds == target_seconds
        ):
            return

        self.stop_keepalive()
        self._effective_keepalive_seconds = target_seconds
        self._unsub_keepalive = async_track_time_interval(
            self.hass,
            self._async_keepalive_tick,
            timedelta(seconds=target_seconds),
        )
        _LOGGER.info(
            "Veolia US session keep-alive scheduled every %ds (portal autologout=%s) for account %s",
            target_seconds,
            f"{autologout_timeout_seconds}s" if autologout_timeout_seconds else "unknown",
            self.account_id[-4:],
        )

    def stop_keepalive(self) -> None:
        """Cancel periodic session keep-alive pings."""
        if self._unsub_keepalive is not None:
            self._unsub_keepalive()
            self._unsub_keepalive = None
        self._effective_keepalive_seconds = None

    async def _async_keepalive_tick(self, _now: datetime) -> None:
        """Reset Drupal autologout & session timers and persist rotated cookies."""
        try:
            await self.client.async_keepalive(self.account_id)
            self._persist_updated_cookies()
            _LOGGER.debug("Veolia US session keep-alive succeeded for %s", self.account_id[-4:])
        except (VeoliaAuthError, VeoliaCloudflareError) as err:
            _LOGGER.warning(
                "Veolia US session keep-alive detected expired session (%s); triggering refresh/reauth",
                err,
            )
            await self.async_request_refresh()
        except VeoliaError as err:
            _LOGGER.debug("Transient keep-alive error (will retry next interval): %s", err)

    async def async_request_full_backfill(self) -> None:
        """Request a full historical hourly backfill on the next refresh."""
        self._force_backfill = True
        await self.async_request_refresh()

    async def async_shutdown(self) -> None:
        """Close underlying HTTP client session and cancel keep-alive."""
        self.stop_keepalive()
        await super().async_shutdown()
        await self.client.async_close()

    def _local_tz(self) -> ZoneInfo | timezone:
        tz_name = getattr(self.hass.config, "time_zone", None) or "America/New_York"
        try:
            return ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001
            return timezone.utc

    async def _async_update_data(self) -> VeoliaData:
        tz = self._local_tz()
        now_local = datetime.now(tz)
        today_local = now_local.date()

        try:
            summary = await self.client.async_fetch_account_summary(self.account_id)

            bill_breakdown = None
            if summary.latest_bill_id:
                try:
                    bill_breakdown = await self.client.async_fetch_bill_detail(
                        self.account_id, summary.latest_bill_id
                    )
                except VeoliaError as err:
                    _LOGGER.debug("Optional bill detail fetch skipped: %s", err)

            unread_messages = None
            try:
                unread_messages = await self.client.async_fetch_unread_messages()
            except VeoliaError as err:
                _LOGGER.debug("Optional unread messages fetch skipped: %s", err)

            # Determine hourly fetch window: initial/forced full backfill vs 72h rolling update
            run_full_backfill = (not self._backfill_completed) or self._force_backfill
            if run_full_backfill:
                hourly_start = today_local - timedelta(days=self.backfill_days)
            else:
                hourly_start = (now_local - timedelta(hours=ROLLING_REWRITE_HOURS)).date()

            hourly_points = await self.client.async_fetch_hourly_usage(
                self.account_id,
                hourly_start,
                today_local,
                tz,
                unit=UNIT_GAL,
            )

            # Daily summary window (last 31 days for Yesterday / 7d / 30d sensors)
            daily_points = await self.client.async_fetch_daily_usage(
                self.account_id,
                today_local - timedelta(days=31),
                today_local,
                unit=UNIT_GAL,
            )

            # Persist any refreshed cookies from Set-Cookie responses
            self._persist_updated_cookies()

            # Adapt keep-alive cadence to server-reported Drupal autologout timeout if present
            if summary.autologout_timeout_seconds and self._unsub_keepalive is not None:
                self.start_keepalive(summary.autologout_timeout_seconds)

        except (VeoliaAuthError, VeoliaCloudflareError) as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except VeoliaConnectionError as err:
            raise UpdateFailed(str(err)) from err
        except VeoliaError as err:
            raise UpdateFailed(str(err)) from err

        # Import hourly points into Home Assistant Recorder external statistics
        rate_per_gal = bill_breakdown.effective_rate_per_gallon if bill_breakdown else None
        try:
            imported_count = await async_import_hourly_statistics(
                self.hass,
                self.account_id,
                summary.account_label or self.account_label,
                hourly_points,
                unit=self.configured_unit,
                rate_per_gallon=rate_per_gal,
                import_cost=self.import_cost_stats,
            )
            if imported_count > 0 or run_full_backfill:
                self._backfill_completed = True
                self._force_backfill = False
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Failed to import Recorder statistics for %s: %s", self.account_id, err)

        valid_hourly = [p for p in hourly_points if p.is_valid_reading]
        last_valid_utc = valid_hourly[-1].start_utc if valid_hourly else None
        yesterday_gal, last_7d_gal, last_30d_gal = _summarize_daily_usage(daily_points, today_local)

        return VeoliaData(
            summary=summary,
            bill_breakdown=bill_breakdown,
            unread_messages=unread_messages,
            hourly_points=hourly_points,
            daily_points=daily_points,
            last_valid_reading_utc=last_valid_utc,
            yesterday_gallons=yesterday_gal,
            last_7d_gallons=last_7d_gal,
            last_30d_gallons=last_30d_gal,
            fetched_at_utc=datetime.now(timezone.utc),
        )

    def _persist_updated_cookies(self) -> None:
        """Persist rotated cookies back to the ConfigEntry without reloading it."""
        updated = self.client.export_cookies()
        current = dict(self.entry.data.get(CONF_COOKIES, {}))
        if updated and updated != current:
            new_data = dict(self.entry.data)
            new_data[CONF_COOKIES] = updated
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)


def _summarize_daily_usage(
    daily_points: list[DailyUsagePoint],
    today_local,
) -> tuple[float | None, float | None, float | None]:
    """Compute yesterday, last 7 days, and last 30 days totals (in gallons)."""
    valid_by_day: dict[object, float] = {}
    for pt in daily_points:
        if pt.data_flag.upper() == FLAG_NO_DATA:
            continue
        valid_by_day[pt.day] = valid_by_day.get(pt.day, 0.0) + pt.gallons

    if not valid_by_day:
        return None, None, None

    yesterday = today_local - timedelta(days=1)
    yesterday_gal = round(valid_by_day[yesterday], 2) if yesterday in valid_by_day else None

    cutoff_7d = today_local - timedelta(days=7)
    cutoff_30d = today_local - timedelta(days=30)

    vals_7d = [v for d, v in valid_by_day.items() if cutoff_7d <= d < today_local]
    vals_30d = [v for d, v in valid_by_day.items() if cutoff_30d <= d < today_local]

    last_7d = round(sum(vals_7d), 2) if vals_7d else None
    last_30d = round(sum(vals_30d), 2) if vals_30d else None
    return yesterday_gal, last_7d, last_30d
