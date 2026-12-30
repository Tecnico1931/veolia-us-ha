"""Pure-Python leak detection, spike alerts, and period comparison analytics."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Iterable

from .const import (
    DEFAULT_HIGH_USAGE_THRESHOLD_PCT,
    DEFAULT_LEAK_CONTINUOUS_HOURS,
    DEFAULT_LEAK_ELEVATED_DAYS,
    DEFAULT_LEAK_ELEVATED_PCT,
    FLAG_NO_DATA,
    MIN_BASELINE_DAYS,
)
from .models import DailyUsagePoint, HourlyUsagePoint


@dataclass(frozen=True)
class UsageAnalytics:
    """Computed comparison metrics and delayed-AMI leak/spike indicators."""

    daily_avg_7d_gallons: float | None = None
    days_in_7d: int = 0
    daily_avg_30d_gallons: float | None = None
    days_in_30d: int = 0
    prior_7d_gallons: float | None = None
    week_over_week_change_pct: float | None = None
    baseline_30d_daily_avg_gallons: float | None = None
    yesterday_vs_30d_avg_pct: float | None = None
    consecutive_nonzero_hours: int = 0
    min_continuous_flow_gph: float | None = None
    consecutive_elevated_days: int = 0
    possible_leak: bool | None = None
    leak_reason: str | None = None
    high_usage_alert: bool | None = None
    excluded_days: dict[str, list[str]] = field(default_factory=dict)

    def to_cache_dict(self) -> dict[str, object]:
        return {
            "daily_avg_7d_gallons": self.daily_avg_7d_gallons,
            "days_in_7d": self.days_in_7d,
            "daily_avg_30d_gallons": self.daily_avg_30d_gallons,
            "days_in_30d": self.days_in_30d,
            "prior_7d_gallons": self.prior_7d_gallons,
            "week_over_week_change_pct": self.week_over_week_change_pct,
            "baseline_30d_daily_avg_gallons": self.baseline_30d_daily_avg_gallons,
            "yesterday_vs_30d_avg_pct": self.yesterday_vs_30d_avg_pct,
            "consecutive_nonzero_hours": self.consecutive_nonzero_hours,
            "min_continuous_flow_gph": self.min_continuous_flow_gph,
            "consecutive_elevated_days": self.consecutive_elevated_days,
            "possible_leak": self.possible_leak,
            "leak_reason": self.leak_reason,
            "high_usage_alert": self.high_usage_alert,
            "excluded_days": self.excluded_days,
        }

    @classmethod
    def from_cache_dict(cls, raw: object) -> UsageAnalytics | None:
        if not isinstance(raw, dict):
            return None
        raw_excluded = raw.get("excluded_days")
        excluded: dict[str, list[str]] = {}
        if isinstance(raw_excluded, dict):
            for k, v in raw_excluded.items():
                if isinstance(k, str) and isinstance(v, list):
                    excluded[k] = [str(item) for item in v]
        return cls(
            daily_avg_7d_gallons=raw.get("daily_avg_7d_gallons"),  # type: ignore[arg-type]
            days_in_7d=int(raw.get("days_in_7d") or 0),
            daily_avg_30d_gallons=raw.get("daily_avg_30d_gallons"),  # type: ignore[arg-type]
            days_in_30d=int(raw.get("days_in_30d") or 0),
            prior_7d_gallons=raw.get("prior_7d_gallons"),  # type: ignore[arg-type]
            week_over_week_change_pct=raw.get("week_over_week_change_pct"),  # type: ignore[arg-type]
            baseline_30d_daily_avg_gallons=raw.get("baseline_30d_daily_avg_gallons"),  # type: ignore[arg-type]
            yesterday_vs_30d_avg_pct=raw.get("yesterday_vs_30d_avg_pct"),  # type: ignore[arg-type]
            consecutive_nonzero_hours=int(raw.get("consecutive_nonzero_hours") or 0),
            min_continuous_flow_gph=raw.get("min_continuous_flow_gph"),  # type: ignore[arg-type]
            consecutive_elevated_days=int(raw.get("consecutive_elevated_days") or 0),
            possible_leak=raw.get("possible_leak"),  # type: ignore[arg-type]
            leak_reason=raw.get("leak_reason"),  # type: ignore[arg-type]
            high_usage_alert=raw.get("high_usage_alert"),  # type: ignore[arg-type]
            excluded_days=excluded,
        )


ACTIVE_ENTITY_STATES: frozenset[str] = frozenset(
    {
        "on",
        "open",
        "opening",
        "running",
        "rinsing",
        "spinning",
        "washing",
        "watering",
        "active",
        "true",
    }
)


def extract_active_days_from_history(
    history_by_entity: dict[str, list[tuple[datetime, str]]],
    local_tz: tzinfo,
) -> dict[date, list[str]]:
    """Identify local calendar days when configured appliance/irrigation entities were active.

    - Boolean / valve / running-status entities: active on any day they entered an active state
      (e.g. `on`, `open`, `running`, `rinsing`, `watering`).
    - Numeric sensors (e.g. washer cycle counters or daily watering duration): active on any day
      the numeric value strictly increased compared to the previous recorded state.
    """
    active_by_day: dict[date, set[str]] = defaultdict(set)

    for entity_id, samples in history_by_entity.items():
        if not samples:
            continue
        ordered = sorted(samples, key=lambda item: item[0])
        prev_num: float | None = None
        for ts, raw_state in ordered:
            state_str = (raw_state or "").strip().lower()
            if state_str in ("", "unknown", "unavailable", "none"):
                continue

            local_day = ts.astimezone(local_tz).date()

            if state_str in ACTIVE_ENTITY_STATES:
                active_by_day[local_day].add(entity_id)
                continue

            try:
                num_val = float(state_str)
            except ValueError:
                continue

            if prev_num is not None and num_val > prev_num:
                active_by_day[local_day].add(entity_id)
            prev_num = num_val

    return {day: sorted(entities) for day, entities in active_by_day.items()}


def analyze_continuous_flow(
    hourly_points: Iterable[HourlyUsagePoint],
) -> tuple[int, float | None, int]:
    """Measure the trailing streak of consecutive non-zero hourly readings.

    Returns `(consecutive_nonzero_hours, min_flow_gph, total_valid_hours)`.
    Aggregates across meters when an account has more than one meter.
    """
    hourly_totals: dict[datetime, float] = defaultdict(float)
    for pt in hourly_points:
        if not pt.is_valid_reading:
            continue
        hourly_totals[pt.start_utc] += pt.gallons

    if not hourly_totals:
        return 0, None, 0

    ordered_times = sorted(hourly_totals)
    streak = 0
    min_flow: float | None = None
    expected_prev: datetime | None = None

    for ts in reversed(ordered_times):
        if expected_prev is not None and ts != expected_prev:
            # Gap in telemetry breaks the continuous-flow streak
            break
        gal = hourly_totals[ts]
        if gal <= 0:
            break
        streak += 1
        min_flow = gal if min_flow is None else min(min_flow, gal)
        expected_prev = ts - timedelta(hours=1)

    return (
        streak,
        round(min_flow, 2) if min_flow is not None else None,
        len(ordered_times),
    )


def compute_usage_analytics(
    daily_points: Iterable[DailyUsagePoint],
    hourly_points: Iterable[HourlyUsagePoint],
    today_local: date,
    *,
    leak_continuous_hours: int = DEFAULT_LEAK_CONTINUOUS_HOURS,
    leak_elevated_pct: float = DEFAULT_LEAK_ELEVATED_PCT,
    leak_elevated_days: int = DEFAULT_LEAK_ELEVATED_DAYS,
    high_usage_threshold_pct: float = DEFAULT_HIGH_USAGE_THRESHOLD_PCT,
    excluded_days: dict[date, list[str]] | None = None,
) -> UsageAnalytics:
    """Compute averages, week-over-week comparison, spike alert, and leak detection.

    Days present in `excluded_days` (e.g. laundry or sprinkler activity) suppress
    daily elevated-usage / spike alerts for those days, while 24h+ continuous-flow
    leak detection is never suppressed.
    """
    excluded = excluded_days or {}
    valid_by_day: dict[date, float] = {}
    for pt in daily_points:
        if pt.data_flag.upper() == FLAG_NO_DATA:
            continue
        valid_by_day[pt.day] = valid_by_day.get(pt.day, 0.0) + pt.gallons

    yesterday = today_local - timedelta(days=1)
    cutoff_7d = today_local - timedelta(days=7)
    cutoff_14d = today_local - timedelta(days=14)
    cutoff_30d = today_local - timedelta(days=30)

    vals_7d = [v for d, v in valid_by_day.items() if cutoff_7d <= d < today_local]
    vals_prior_7d = [v for d, v in valid_by_day.items() if cutoff_14d <= d < cutoff_7d]
    vals_30d = [v for d, v in valid_by_day.items() if cutoff_30d <= d < today_local]

    daily_avg_7d = round(sum(vals_7d) / len(vals_7d), 2) if vals_7d else None
    daily_avg_30d = round(sum(vals_30d) / len(vals_30d), 2) if vals_30d else None
    prior_7d_total = round(sum(vals_prior_7d), 2) if vals_prior_7d else None

    wow_pct: float | None = None
    if len(vals_7d) >= 5 and len(vals_prior_7d) >= 5:
        avg_curr = sum(vals_7d) / len(vals_7d)
        avg_prev = sum(vals_prior_7d) / len(vals_prior_7d)
        if avg_prev > 0:
            wow_pct = round(((avg_curr - avg_prev) / avg_prev) * 100.0, 1)

    # Trailing 30-day baseline strictly BEFORE yesterday (so yesterday doesn't skew its own baseline)
    baseline_start = yesterday - timedelta(days=30)
    baseline_vals = [
        v for d, v in valid_by_day.items() if baseline_start <= d < yesterday
    ]
    baseline_avg: float | None = None
    if len(baseline_vals) >= MIN_BASELINE_DAYS:
        avg = sum(baseline_vals) / len(baseline_vals)
        if avg > 0:
            baseline_avg = round(avg, 2)

    yesterday_gal = valid_by_day.get(yesterday)
    yesterday_vs_avg_pct: float | None = None
    high_usage_alert: bool | None = None
    if yesterday_gal is not None and baseline_avg is not None:
        yesterday_vs_avg_pct = round(
            ((yesterday_gal - baseline_avg) / baseline_avg) * 100.0, 1
        )
        if yesterday in excluded:
            high_usage_alert = False
        else:
            high_usage_alert = yesterday_vs_avg_pct >= high_usage_threshold_pct

    # Leak signal 1: continuous non-zero hourly flow (running toilet / pipe leak)
    consec_hours, min_gph, valid_hour_count = analyze_continuous_flow(hourly_points)
    continuous_leak = (
        leak_continuous_hours > 0 and consec_hours >= leak_continuous_hours
    )

    # Leak signal 2: N consecutive complete days elevated above prior baseline
    elevated_days = 0
    elevated_window_start = today_local - timedelta(days=leak_elevated_days)
    elevated_baseline_vals = [
        v
        for d, v in valid_by_day.items()
        if (elevated_window_start - timedelta(days=30)) <= d < elevated_window_start
    ]
    elevated_baseline_avg: float | None = None
    if len(elevated_baseline_vals) >= MIN_BASELINE_DAYS:
        avg = sum(elevated_baseline_vals) / len(elevated_baseline_vals)
        if avg > 0:
            elevated_baseline_avg = avg

    elevated_leak = False
    elevated_evaluable = False
    relevant_excluded: dict[str, list[str]] = {}
    if yesterday in excluded:
        relevant_excluded[yesterday.isoformat()] = list(excluded[yesterday])

    if elevated_baseline_avg is not None and leak_elevated_days > 0:
        threshold_gal = elevated_baseline_avg * (1.0 + leak_elevated_pct / 100.0)
        recent_days = [
            yesterday - timedelta(days=offset) for offset in range(leak_elevated_days)
        ]
        if all(d in valid_by_day for d in recent_days):
            elevated_evaluable = True
            for d in recent_days:
                if d in excluded:
                    relevant_excluded[d.isoformat()] = list(excluded[d])
                    break
                if valid_by_day[d] >= threshold_gal:
                    elevated_days += 1
                else:
                    break
            elevated_leak = elevated_days >= leak_elevated_days

    continuous_evaluable = (
        leak_continuous_hours > 0 and valid_hour_count >= leak_continuous_hours
    )

    possible_leak: bool | None
    leak_reason: str | None = None
    if continuous_leak and elevated_leak:
        possible_leak = True
        leak_reason = "continuous_flow_and_elevated_usage"
    elif continuous_leak:
        possible_leak = True
        leak_reason = "continuous_flow"
    elif elevated_leak:
        possible_leak = True
        leak_reason = "sustained_elevated_usage"
    elif continuous_evaluable or elevated_evaluable:
        possible_leak = False
    else:
        possible_leak = None

    return UsageAnalytics(
        daily_avg_7d_gallons=daily_avg_7d,
        days_in_7d=len(vals_7d),
        daily_avg_30d_gallons=daily_avg_30d,
        days_in_30d=len(vals_30d),
        prior_7d_gallons=prior_7d_total,
        week_over_week_change_pct=wow_pct,
        baseline_30d_daily_avg_gallons=baseline_avg,
        yesterday_vs_30d_avg_pct=yesterday_vs_avg_pct,
        consecutive_nonzero_hours=consec_hours,
        min_continuous_flow_gph=min_gph,
        consecutive_elevated_days=elevated_days,
        possible_leak=possible_leak,
        leak_reason=leak_reason,
        high_usage_alert=high_usage_alert,
        excluded_days=relevant_excluded,
    )
