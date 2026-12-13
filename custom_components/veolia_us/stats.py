"""Home Assistant Recorder external statistics importer for Veolia Water US."""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Iterable

from .const import GALLONS_PER_CCF, STATS_SOURCE, UNIT_CCF
from .models import HourlyUsagePoint

_LOGGER = logging.getLogger(__name__)


def consumption_statistic_id(account_id: str) -> str:
    """Return the external statistic_id for hourly water consumption."""
    return f"{STATS_SOURCE}:water_consumption_{account_id}"


def cost_statistic_id(account_id: str) -> str:
    """Return the external statistic_id for estimated hourly water cost."""
    return f"{STATS_SOURCE}:water_cost_{account_id}"


def build_cumulative_statistics(
    points: Iterable[HourlyUsagePoint],
    *,
    anchor_sum: float = 0.0,
    unit: str = "GAL",
) -> list[dict[str, object]]:
    """Build strictly increasing Recorder StatisticData entries from hourly deltas.

    - Skips `NO DATA` hours so lagged AMI intervals are not prematurely zero-filled.
    - Aggregates multiple meters (if an account has >1) into one hourly total per UTC hour.
    - Computes running `sum` starting from `anchor_sum` (looked up from Recorder prior
      to the earliest timestamp in this batch) so incremental re-fetches are idempotent.
    """
    hourly_totals: dict[datetime, float] = defaultdict(float)
    use_ccf = unit.upper() == UNIT_CCF

    for pt in points:
        if not pt.is_valid_reading:
            continue
        val = pt.ccf if use_ccf else pt.gallons
        hourly_totals[pt.start_utc] += val

    if not hourly_totals:
        return []

    stats: list[dict[str, object]] = []
    running_sum = float(anchor_sum)

    for start_utc in sorted(hourly_totals):
        delta = round(hourly_totals[start_utc], 6)
        running_sum = round(running_sum + delta, 6)
        stats.append(
            {
                "start": start_utc,
                "state": delta,
                "sum": running_sum,
            }
        )

    return stats


def build_cumulative_cost_statistics(
    points: Iterable[HourlyUsagePoint],
    *,
    rate_per_gallon: float,
    anchor_sum: float = 0.0,
) -> list[dict[str, object]]:
    """Build cumulative estimated hourly water cost statistics (USD)."""
    if rate_per_gallon <= 0:
        return []

    hourly_gallons: dict[datetime, float] = defaultdict(float)
    for pt in points:
        if not pt.is_valid_reading:
            continue
        hourly_gallons[pt.start_utc] += pt.gallons

    if not hourly_gallons:
        return []

    stats: list[dict[str, object]] = []
    running_sum = float(anchor_sum)

    for start_utc in sorted(hourly_gallons):
        cost_delta = round(hourly_gallons[start_utc] * rate_per_gallon, 6)
        running_sum = round(running_sum + cost_delta, 6)
        stats.append(
            {
                "start": start_utc,
                "state": cost_delta,
                "sum": running_sum,
            }
        )

    return stats


async def _async_get_anchor_sum(
    hass: object,
    statistic_id: str,
    before_utc: datetime,
) -> float:
    """Fetch the most recent Recorder `sum` strictly before `before_utc` (or 0.0)."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.statistics import statistics_during_period

    # Query a lightweight 7-day window first; only scan 365 days if no recent row exists
    before_ts = before_utc.timestamp()
    for lookback_days in (7, 365):
        lookback_start = before_utc - timedelta(days=lookback_days)
        result = await get_instance(hass).async_add_executor_job(
            statistics_during_period,
            hass,
            lookback_start,
            before_utc,
            {statistic_id},
            "hour",
            None,
            {"sum"},
        )
        series = result.get(statistic_id) if isinstance(result, dict) else None
        if not series:
            continue
        for row in reversed(series):
            row_start = row.get("start")
            row_sum = row.get("sum")
            if row_sum is None or row_start is None:
                continue
            row_ts = row_start.timestamp() if isinstance(row_start, datetime) else float(row_start)
            if row_ts < before_ts:
                return float(row_sum)
    return 0.0


async def async_import_hourly_statistics(
    hass: object,
    account_id: str,
    account_label: str | None,
    points: list[HourlyUsagePoint],
    *,
    unit: str = "GAL",
    rate_per_gallon: float | None = None,
    import_cost: bool = False,
) -> int:
    """Import hourly consumption (and optional cost) external statistics into HA Recorder."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import (
        STATISTIC_UNIT_TO_UNIT_CONVERTER,
        StatisticMetaData,
        async_add_external_statistics,
    )
    from homeassistant.const import UnitOfVolume

    valid_points = [p for p in points if p.is_valid_reading]
    if not valid_points:
        return 0

    first_start = min(p.start_utc for p in valid_points)
    stat_id = consumption_statistic_id(account_id)
    anchor_sum = await _async_get_anchor_sum(hass, stat_id, first_start)

    stats = build_cumulative_statistics(valid_points, anchor_sum=anchor_sum, unit=unit)
    if not stats:
        return 0

    ha_unit = (
        UnitOfVolume.CENTUM_CUBIC_FEET
        if unit.upper() == UNIT_CCF
        else UnitOfVolume.GALLONS
    )
    converter = STATISTIC_UNIT_TO_UNIT_CONVERTER.get(ha_unit)
    friendly = account_label or f"Veolia {account_id[-4:]}"

    metadata: StatisticMetaData = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": f"{friendly} Water Consumption",
        "source": STATS_SOURCE,
        "statistic_id": stat_id,
        "unit_class": converter.UNIT_CLASS if converter else None,
        "unit_of_measurement": ha_unit,
    }
    async_add_external_statistics(hass, metadata, stats)
    _LOGGER.debug(
        "Queued %d hourly consumption statistics for %s (anchor_sum=%.4f %s)",
        len(stats),
        stat_id,
        anchor_sum,
        ha_unit,
    )

    if import_cost and rate_per_gallon and rate_per_gallon > 0:
        c_stat_id = cost_statistic_id(account_id)
        cost_anchor = await _async_get_anchor_sum(hass, c_stat_id, first_start)
        cost_stats = build_cumulative_cost_statistics(
            valid_points,
            rate_per_gallon=rate_per_gallon,
            anchor_sum=cost_anchor,
        )
        if cost_stats:
            cost_meta: StatisticMetaData = {
                "has_sum": True,
                "mean_type": StatisticMeanType.NONE,
                "name": f"{friendly} Estimated Water Cost",
                "source": STATS_SOURCE,
                "statistic_id": c_stat_id,
                "unit_class": None,
                "unit_of_measurement": "USD",
            }
            async_add_external_statistics(hass, cost_meta, cost_stats)
            _LOGGER.debug(
                "Queued %d hourly cost statistics for %s (rate=$%.5f/gal)",
                len(cost_stats),
                c_stat_id,
                rate_per_gallon,
            )

    return len(stats)


def gallons_to_configured_unit(gallons: float | None, unit: str) -> float | None:
    """Convert gallons to configured unit (GAL or CCF)."""
    if gallons is None:
        return None
    if unit.upper() == UNIT_CCF:
        return round(gallons / GALLONS_PER_CCF, 3)
    return round(gallons, 2)
