"""DataUpdateCoordinator for Veolia Water US (MyWater)."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .analytics import compute_usage_analytics, extract_active_days_from_history
from .client import (
    VeoliaAuthError,
    VeoliaCloudflareError,
    VeoliaConnectionError,
    VeoliaError,
    VeoliaUSClient,
)
from .const import (
    BASE_URL,
    CONF_ACCOUNT_ID,
    CONF_ACCOUNT_LABEL,
    CONF_AUTH_METHOD,
    CONF_BACKFILL_DAYS,
    CONF_BROWSER_SYNC_ONLY,
    CONF_COOKIES,
    CONF_EXCLUSION_ENTITIES,
    CONF_HIGH_USAGE_THRESHOLD_PCT,
    CONF_IMPORT_COST_STATS,
    CONF_KEEPALIVE_MINUTES,
    CONF_LEAK_CONTINUOUS_HOURS,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_STALE_READING_HOURS,
    CONF_UNIT,
    CONF_USER_AGENT,
    CONF_USERNAME,
    DEFAULT_BACKFILL_DAYS,
    DEFAULT_HIGH_USAGE_THRESHOLD_PCT,
    DEFAULT_KEEPALIVE_MINUTES,
    DEFAULT_LEAK_CONTINUOUS_HOURS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DEFAULT_STALE_READING_HOURS,
    DEFAULT_UNIT,
    DOMAIN,
    FLAG_NO_DATA,
    ROLLING_REWRITE_HOURS,
    SESSION_CLOUDFLARE,
    SESSION_CONNECTED,
    SESSION_EXPIRED,
    UNIT_GAL,
)
from .models import AccountSummary, DailyUsagePoint, HourlyUsagePoint, VeoliaData
from .parser import (
    parse_account_summary,
    parse_bill_detail,
    parse_daily_csv,
    parse_hourly_csv,
)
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
        self.session_status: str = SESSION_CONNECTED
        self.last_auth_error: str | None = None
        self._cached_data: VeoliaData | None = None
        self._client_lock = asyncio.Lock()
        self._cookie_generation: int = 0
        self._suppress_next_reload: bool = False
        self._store: Store[dict[str, object]] = Store(
            hass, 1, f"{DOMAIN}.{self.account_id}"
        )

        scan_hours = int(
            entry.options.get(
                CONF_SCAN_INTERVAL_HOURS,
                entry.data.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS),
            )
        )
        self._scan_interval_hours = max(1, scan_hours)

        self.client = VeoliaUSClient(
            cookies=dict(entry.data.get(CONF_COOKIES, {})),
            user_agent=entry.data.get(CONF_USER_AGENT),
            username=entry.data.get(CONF_USERNAME),
            password=entry.data.get(CONF_PASSWORD),
        )

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.account_id[-4:]}",
            update_interval=(
                None if self.browser_sync_only else timedelta(hours=self._scan_interval_hours)
            ),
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

    @property
    def leak_continuous_hours(self) -> int:
        return int(
            self.entry.options.get(
                CONF_LEAK_CONTINUOUS_HOURS,
                self.entry.data.get(
                    CONF_LEAK_CONTINUOUS_HOURS, DEFAULT_LEAK_CONTINUOUS_HOURS
                ),
            )
        )

    @property
    def high_usage_threshold_pct(self) -> int:
        return int(
            self.entry.options.get(
                CONF_HIGH_USAGE_THRESHOLD_PCT,
                self.entry.data.get(
                    CONF_HIGH_USAGE_THRESHOLD_PCT, DEFAULT_HIGH_USAGE_THRESHOLD_PCT
                ),
            )
        )

    @property
    def stale_reading_hours(self) -> int:
        return int(
            self.entry.options.get(
                CONF_STALE_READING_HOURS,
                self.entry.data.get(
                    CONF_STALE_READING_HOURS, DEFAULT_STALE_READING_HOURS
                ),
            )
        )

    @property
    def exclusion_entities(self) -> list[str]:
        raw = self.entry.options.get(
            CONF_EXCLUSION_ENTITIES,
            self.entry.data.get(CONF_EXCLUSION_ENTITIES, []),
        )
        if not isinstance(raw, (list, tuple)):
            return []
        return [str(eid).strip() for eid in raw if str(eid).strip()]

    @property
    def browser_sync_only(self) -> bool:
        return bool(
            self.entry.options.get(
                CONF_BROWSER_SYNC_ONLY,
                self.entry.data.get(CONF_BROWSER_SYNC_ONLY, False),
            )
        )

    def has_fresh_cached_data(self, now_utc: datetime | None = None) -> bool:
        """Return True if cached data is newer than the configured scan interval."""
        snapshot = self._cached_data or self.data
        if snapshot is None or snapshot.fetched_at_utc is None:
            return False
        ref = now_utc or datetime.now(timezone.utc)
        age = ref - snapshot.fetched_at_utc
        return age < timedelta(hours=self._scan_interval_hours)

    @property
    def effective_keepalive_seconds(self) -> int | None:
        return self._effective_keepalive_seconds

    @property
    def repair_issue_id(self) -> str:
        return f"session_expired_{self.account_id}"

    async def async_load_cached_data(self) -> None:
        """Load last successful sensor snapshot from HA Store so restarts stay populated."""
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Could not load cached Veolia snapshot: %s", err)
            return
        if isinstance(stored, dict):
            parsed = VeoliaData.from_cache_dict(stored)
            if parsed is not None:
                self._cached_data = parsed
                if self.data is None:
                    self.data = parsed

    def _mark_session_expired(self, err: Exception) -> None:
        """Transition gracefully to expired/cloudflare state without breaking sensors."""
        self.session_status = (
            SESSION_CLOUDFLARE
            if isinstance(err, VeoliaCloudflareError)
            else SESSION_EXPIRED
        )
        self.last_auth_error = str(err)
        self.stop_keepalive()
        try:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self.repair_issue_id,
                is_fixable=False,
                is_persistent=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="session_expired",
                translation_placeholders={
                    "account": self.account_id[-4:],
                    "reason": str(err),
                    "portal_url": BASE_URL,
                },
            )
        except Exception as issue_err:  # noqa: BLE001
            _LOGGER.debug("Could not create repair issue: %s", issue_err)

    def _mark_session_connected(self) -> None:
        """Clear expired status and dismiss any active session repair issue."""
        self.session_status = SESSION_CONNECTED
        self.last_auth_error = None
        try:
            ir.async_delete_issue(self.hass, DOMAIN, self.repair_issue_id)
        except Exception as issue_err:  # noqa: BLE001
            _LOGGER.debug("Could not delete repair issue: %s", issue_err)

    async def async_clear_storage(self) -> None:
        """Remove persisted snapshot cache and any active repair issue on entry deletion."""
        try:
            await self._store.async_remove()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Could not remove Veolia snapshot cache: %s", err)
        try:
            ir.async_delete_issue(self.hass, DOMAIN, self.repair_issue_id)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Could not delete repair issue: %s", err)

    async def async_apply_session_cookies(
        self,
        cookies: dict[str, str],
        user_agent: str | None = None,
        *,
        refresh: bool = True,
    ) -> None:
        """Atomically apply fresh browser cookies and recover session state."""
        async with self._client_lock:
            self._cookie_generation += 1
            self.client.load_cookies(cookies)
            if user_agent:
                self.client._user_agent = user_agent  # noqa: SLF001

        if refresh:
            await self.async_refresh()
        else:
            # Verify or re-arm keep-alive immediately so fresh cookies don't idle-expire
            self._mark_session_connected()
            autologout_s = (
                self.data.summary.autologout_timeout_seconds
                if self.data and self.data.summary
                else None
            )
            self.start_keepalive(autologout_s)
            self.async_update_listeners()

    def start_keepalive(self, autologout_timeout_seconds: int | None = None) -> None:
        """Schedule periodic session + drupal/autologout keep-alive pings."""
        if self.browser_sync_only:
            self.stop_keepalive()
            return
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
        if self._client_lock.locked():
            _LOGGER.debug("Skipping keep-alive tick while refresh/cookie update is in progress")
            return
        async with self._client_lock:
            gen = self._cookie_generation
            try:
                await self.client.async_keepalive(self.account_id)
                if gen == self._cookie_generation:
                    self._persist_updated_cookies()
                _LOGGER.debug("Veolia US session keep-alive succeeded for %s", self.account_id[-4:])
            except (VeoliaAuthError, VeoliaCloudflareError) as err:
                if gen != self._cookie_generation:
                    return
                _LOGGER.warning(
                    "Veolia US session keep-alive detected expired session for %s (%s); "
                    "pausing keep-alive and preserving cached sensor values until cookies are refreshed",
                    self.account_id[-4:],
                    err,
                )
                self._mark_session_expired(err)
                self.async_update_listeners()
            except VeoliaError as err:
                _LOGGER.debug("Transient keep-alive error (will retry next interval): %s", err)

    async def async_request_full_backfill(self) -> None:
        """Request a full historical hourly backfill on the next refresh."""
        self._force_backfill = True
        await self.async_request_refresh()

    async def async_import_browser_data(
        self,
        *,
        account_summary_html: str | None = None,
        bill_detail_html: str | None = None,
        unread_messages: int | str | None = None,
        hourly_csv: str | list[str] | None = None,
        daily_csv: str | None = None,
    ) -> VeoliaData:
        """Import raw HTML/CSV payloads fetched directly by the user's browser extension.

        Bypasses server-side Cloudflare challenges on Python/aiohttp while using the exact
        same parsers, Recorder statistics importer, leak analytics, and HA Store cache.
        """
        tz = self._local_tz()
        now_local = datetime.now(tz)
        today_local = now_local.date()
        prev = self.data or self._cached_data

        if account_summary_html:
            summary = parse_account_summary(
                account_summary_html, fallback_account_id=self.account_id
            )
        elif prev is not None:
            summary = prev.summary
        else:
            summary = AccountSummary(
                account_id=self.account_id,
                account_label=self.account_label,
            )

        bill_breakdown = prev.bill_breakdown if prev is not None else None
        if bill_detail_html:
            bill_id = summary.latest_bill_id or "browser"
            bill_breakdown = parse_bill_detail(bill_detail_html, bill_id)

        parsed_unread = prev.unread_messages if prev is not None else None
        if unread_messages is not None:
            if isinstance(unread_messages, int):
                parsed_unread = unread_messages
            else:
                import json as _json

                raw_str = str(unread_messages).strip()
                try:
                    decoded = _json.loads(raw_str)
                    if isinstance(decoded, int):
                        parsed_unread = decoded
                    elif isinstance(decoded, dict):
                        for key in ("count", "unread", "unread_count", "total"):
                            if isinstance(decoded.get(key), int):
                                parsed_unread = decoded[key]
                                break
                except ValueError:
                    if raw_str.isdigit():
                        parsed_unread = int(raw_str)

        hourly_points: list[HourlyUsagePoint] = []
        hourly_succeeded = False
        if hourly_csv:
            chunks = [hourly_csv] if isinstance(hourly_csv, str) else list(hourly_csv)
            dedup: dict[tuple[str, datetime], HourlyUsagePoint] = {}
            for chunk in chunks:
                if not chunk or not chunk.strip():
                    continue
                for pt in parse_hourly_csv(chunk, tz):
                    dedup[(pt.meter_id, pt.start_utc)] = pt
            if dedup:
                hourly_points = sorted(dedup.values(), key=lambda p: p.start_utc)
                hourly_succeeded = True

        daily_points: list[DailyUsagePoint] = []
        daily_succeeded = False
        if daily_csv and daily_csv.strip():
            parsed_daily = parse_daily_csv(daily_csv)
            if parsed_daily:
                daily_points = parsed_daily
                daily_succeeded = True

        rate_per_gal = (
            bill_breakdown.effective_rate_per_gallon if bill_breakdown else None
        )
        if hourly_succeeded:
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
                if imported_count > 0:
                    self._backfill_completed = True
                    self._force_backfill = False
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "Failed to import Recorder statistics from browser sync for %s: %s",
                    self.account_id[-4:],
                    err,
                )

        valid_hourly = [p for p in hourly_points if p.is_valid_reading]
        if valid_hourly:
            last_valid_utc = valid_hourly[-1].start_utc
        elif prev is not None:
            last_valid_utc = prev.last_valid_reading_utc
        else:
            last_valid_utc = None

        if daily_succeeded:
            yesterday_gal, last_7d_gal, last_30d_gal = _summarize_daily_usage(
                daily_points, today_local
            )
        elif prev is not None:
            yesterday_gal = prev.yesterday_gallons
            last_7d_gal = prev.last_7d_gallons
            last_30d_gal = prev.last_30d_gallons
        else:
            yesterday_gal, last_7d_gal, last_30d_gal = None, None, None

        if daily_succeeded or hourly_succeeded:
            excluded_days = await self._async_fetch_exclusion_active_days(
                today_local - timedelta(days=4),
                now_local,
                tz,
            )
            analytics = compute_usage_analytics(
                daily_points if daily_succeeded else (prev.daily_points if prev else []),
                hourly_points if hourly_succeeded else (prev.hourly_points if prev else []),
                today_local,
                leak_continuous_hours=self.leak_continuous_hours,
                high_usage_threshold_pct=float(self.high_usage_threshold_pct),
                excluded_days=excluded_days,
            )
        elif prev is not None:
            analytics = prev.analytics
        else:
            analytics = None

        new_data = VeoliaData(
            summary=summary,
            bill_breakdown=bill_breakdown,
            unread_messages=parsed_unread,
            hourly_points=hourly_points if hourly_succeeded else (prev.hourly_points if prev else []),
            daily_points=daily_points if daily_succeeded else (prev.daily_points if prev else []),
            last_valid_reading_utc=last_valid_utc,
            yesterday_gallons=yesterday_gal,
            last_7d_gallons=last_7d_gal,
            last_30d_gallons=last_30d_gal,
            fetched_at_utc=datetime.now(timezone.utc),
            analytics=analytics,
        )
        self._mark_session_connected()
        self._cached_data = new_data
        try:
            await self._store.async_save(new_data.to_cache_dict())
        except Exception as store_err:  # noqa: BLE001
            _LOGGER.debug("Could not persist Veolia snapshot cache: %s", store_err)
        self.async_set_updated_data(new_data)
        return new_data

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
        if self.browser_sync_only:
            self.stop_keepalive()
            self._mark_session_connected()
            fallback = self.data or self._cached_data
            if fallback is not None:
                return fallback
            return VeoliaData(
                summary=AccountSummary(
                    account_id=self.account_id,
                    account_label=self.account_label,
                )
            )

        tz = self._local_tz()
        now_local = datetime.now(tz)
        today_local = now_local.date()

        async with self._client_lock:
            gen = self._cookie_generation
            try:
                summary = await self.client.async_fetch_account_summary(self.account_id)

                # Account summary succeeded -> session is confirmed alive!
                # Persist rotated cookies, clear expired state, and arm keep-alive right away
                # so any transient failure in optional bill/CSV fetches won't leave session stuck expired.
                if gen == self._cookie_generation:
                    self._persist_updated_cookies()
                self._mark_session_connected()
                self.start_keepalive(summary.autologout_timeout_seconds)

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

                # Determine hourly fetch window: initial/forced full backfill, gap recovery, or 72h rolling update
                prev_snapshot = self.data or self._cached_data
                run_full_backfill = (not self._backfill_completed) or self._force_backfill
                hourly_start = compute_hourly_fetch_start(
                    now_local,
                    backfill_days=self.backfill_days,
                    run_full_backfill=run_full_backfill,
                    last_valid_reading_utc=(
                        prev_snapshot.last_valid_reading_utc
                        if prev_snapshot is not None
                        else None
                    ),
                )

                hourly_points = []
                hourly_succeeded = False
                try:
                    hourly_points = await self.client.async_fetch_hourly_usage(
                        self.account_id,
                        hourly_start,
                        today_local,
                        tz,
                        unit=UNIT_GAL,
                    )
                    hourly_succeeded = True
                except (VeoliaAuthError, VeoliaCloudflareError):
                    raise
                except VeoliaError as err:
                    _LOGGER.warning(
                        "Hourly usage CSV unavailable for account %s (%s); "
                        "continuing with account summary and daily usage.",
                        self.account_id[-4:],
                        err,
                    )

                # Daily summary window (last 35 days so Yesterday / 7d / 30d + prior baseline have full coverage)
                daily_points = []
                daily_succeeded = False
                try:
                    daily_points = await self.client.async_fetch_daily_usage(
                        self.account_id,
                        today_local - timedelta(days=35),
                        today_local,
                        unit=UNIT_GAL,
                    )
                    daily_succeeded = True
                except (VeoliaAuthError, VeoliaCloudflareError):
                    raise
                except VeoliaError as err:
                    _LOGGER.warning(
                        "Daily usage CSV unavailable for account %s (%s); "
                        "continuing with account summary.",
                        self.account_id[-4:],
                        err,
                    )

                if gen == self._cookie_generation:
                    self._persist_updated_cookies()

            except (VeoliaAuthError, VeoliaCloudflareError) as err:
                if gen == self._cookie_generation:
                    self._mark_session_expired(err)
                    _LOGGER.warning(
                        "Veolia US session expired for account %s (%s). Preserving last known sensor values; "
                        "push fresh cookies via veolia_us.update_session or Reconfigure to resume syncing.",
                        self.account_id[-4:],
                        err,
                    )
                fallback = self.data or self._cached_data
                if fallback is not None:
                    return fallback
                return VeoliaData(
                    summary=AccountSummary(
                        account_id=self.account_id,
                        account_label=self.account_label,
                    )
                )
            except VeoliaConnectionError as err:
                raise UpdateFailed(str(err)) from err
            except VeoliaError as err:
                raise UpdateFailed(str(err)) from err

        # Import hourly points into Home Assistant Recorder external statistics
        rate_per_gal = bill_breakdown.effective_rate_per_gallon if bill_breakdown else None
        if hourly_succeeded:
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
                _LOGGER.warning("Failed to import Recorder statistics for %s: %s", self.account_id[-4:], err)

        prev = self.data or self._cached_data
        valid_hourly = [p for p in hourly_points if p.is_valid_reading]
        if valid_hourly:
            last_valid_utc = valid_hourly[-1].start_utc
        elif not hourly_succeeded and prev is not None:
            last_valid_utc = prev.last_valid_reading_utc
        else:
            last_valid_utc = None

        if daily_succeeded:
            yesterday_gal, last_7d_gal, last_30d_gal = _summarize_daily_usage(daily_points, today_local)
        elif prev is not None:
            yesterday_gal = prev.yesterday_gallons
            last_7d_gal = prev.last_7d_gallons
            last_30d_gal = prev.last_30d_gallons
        else:
            yesterday_gal, last_7d_gal, last_30d_gal = None, None, None

        if daily_succeeded or hourly_succeeded:
            excluded_days = await self._async_fetch_exclusion_active_days(
                today_local - timedelta(days=4),
                now_local,
                tz,
            )
            analytics = compute_usage_analytics(
                daily_points if daily_succeeded else (prev.daily_points if prev else []),
                hourly_points if hourly_succeeded else (prev.hourly_points if prev else []),
                today_local,
                leak_continuous_hours=self.leak_continuous_hours,
                high_usage_threshold_pct=float(self.high_usage_threshold_pct),
                excluded_days=excluded_days,
            )
        elif prev is not None:
            analytics = prev.analytics
        else:
            analytics = None

        new_data = VeoliaData(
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
            analytics=analytics,
        )
        self._cached_data = new_data
        try:
            await self._store.async_save(new_data.to_cache_dict())
        except Exception as store_err:  # noqa: BLE001
            _LOGGER.debug("Could not persist Veolia snapshot cache: %s", store_err)
        return new_data

    def _persist_updated_cookies(self) -> None:
        """Persist rotated cookies back to the ConfigEntry without reloading it."""
        updated = self.client.export_cookies()
        current = dict(self.entry.data.get(CONF_COOKIES, {}))
        if updated and updated != current:
            new_data = dict(self.entry.data)
            new_data[CONF_COOKIES] = updated
            has_listeners = bool(getattr(self.entry, "update_listeners", None))
            if has_listeners:
                self._suppress_next_reload = True
            changed = self.hass.config_entries.async_update_entry(self.entry, data=new_data)
            if changed is False and has_listeners:
                self._suppress_next_reload = False

    async def _async_fetch_exclusion_active_days(
        self,
        start_local_date: date,
        now_local: datetime,
        tz: ZoneInfo | timezone,
    ) -> dict[date, list[str]]:
        """Query HA Recorder for days when configured appliance/irrigation entities were active."""
        entity_ids = self.exclusion_entities
        if not entity_ids:
            return {}
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.history import (
                state_changes_during_period,
            )

            # Start 1 day earlier so monotonic counters (e.g. washer cycles) have a baseline value
            start_utc = datetime(
                start_local_date.year,
                start_local_date.month,
                start_local_date.day,
                tzinfo=tz,
            ).astimezone(timezone.utc) - timedelta(days=1)
            end_utc = now_local.astimezone(timezone.utc)

            history_by_entity: dict[str, list[tuple[datetime, str]]] = {}
            rec = get_instance(self.hass)
            for eid in entity_ids:
                states_map = await rec.async_add_executor_job(
                    state_changes_during_period,
                    self.hass,
                    start_utc,
                    end_utc,
                    eid,
                    True,   # no_attributes
                    False,  # descending
                    None,   # limit
                    True,   # include_start_time_state
                )
                rows = states_map.get(eid, []) if isinstance(states_map, dict) else []
                samples: list[tuple[datetime, str]] = []
                for st in rows:
                    ts = getattr(st, "last_changed", None) or getattr(st, "last_updated", None)
                    val = getattr(st, "state", None)
                    if ts is not None and val is not None:
                        samples.append((ts, str(val)))
                history_by_entity[eid] = samples

            return extract_active_days_from_history(history_by_entity, tz)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Could not inspect Recorder history for exclusion entities %s: %s",
                entity_ids,
                err,
            )
            return {}


def compute_hourly_fetch_start(
    now_local: datetime,
    *,
    backfill_days: int,
    run_full_backfill: bool,
    last_valid_reading_utc: datetime | None,
) -> date:
    """Compute the start date for the hourly CSV fetch.

    - Initial or forced backfill: `today - backfill_days`.
    - Normal incremental refresh: last `ROLLING_REWRITE_HOURS` (72h), automatically
      extended back to `last_valid_reading_utc` (minus 1 day overlap, capped at
      `backfill_days`) if the previous reading is older than 72h (e.g. after a
      multi-day expired session).
    """
    today_local = now_local.date()
    earliest_allowed = today_local - timedelta(days=max(1, backfill_days))
    if run_full_backfill:
        return earliest_allowed

    rolling_start = (now_local - timedelta(hours=ROLLING_REWRITE_HOURS)).date()
    if last_valid_reading_utc is not None:
        last_valid_local_date = last_valid_reading_utc.astimezone(now_local.tzinfo).date()
        gap_start = last_valid_local_date - timedelta(days=1)
        if gap_start < rolling_start:
            return max(earliest_allowed, gap_start)
    return rolling_start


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
