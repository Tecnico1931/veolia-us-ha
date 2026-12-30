"""Unit tests for leak detection, spike alerts, and period comparison analytics."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone

from custom_components.veolia_us.analytics import (
    UsageAnalytics,
    analyze_continuous_flow,
    compute_usage_analytics,
)
from custom_components.veolia_us.models import AccountSummary, DailyUsagePoint, HourlyUsagePoint, VeoliaData


def _daily_series(
    today: date,
    values_by_days_ago: dict[int, float],
    *,
    meter_id: str = "M1",
    flag: str = "OK",
) -> list[DailyUsagePoint]:
    pts = []
    for days_ago, gal in values_by_days_ago.items():
        pts.append(
            DailyUsagePoint(
                meter_id=meter_id,
                day=today - timedelta(days=days_ago),
                gallons=gal,
                ccf=round(gal / 748.0, 4),
                data_flag=flag,
            )
        )
    return pts


def _hourly_series(
    end_utc: datetime,
    gallons_oldest_to_newest: list[float],
    *,
    meter_id: str = "M1",
) -> list[HourlyUsagePoint]:
    count = len(gallons_oldest_to_newest)
    pts = []
    for idx, gal in enumerate(gallons_oldest_to_newest):
        start = end_utc - timedelta(hours=count - 1 - idx)
        pts.append(
            HourlyUsagePoint(
                meter_id=meter_id,
                start_utc=start,
                end_utc=start + timedelta(hours=1),
                gallons=gal,
                ccf=round(gal / 748.0, 4),
                data_flag="OK",
            )
        )
    return pts


class TestUsageAnalytics(unittest.TestCase):
    def test_daily_averages_and_week_over_week_change(self) -> None:
        today = date(2026, 12, 29)
        # Prior 7 days (8..14 days ago): 100 gal/day; last 7 days (1..7 days ago): 125 gal/day -> +25%
        vals = {d: 100.0 for d in range(8, 31)}
        for d in range(1, 8):
            vals[d] = 125.0

        analytics = compute_usage_analytics(_daily_series(today, vals), [], today)
        self.assertEqual(analytics.daily_avg_7d_gallons, 125.0)
        self.assertEqual(analytics.days_in_7d, 7)
        self.assertEqual(analytics.prior_7d_gallons, 700.0)
        self.assertEqual(analytics.week_over_week_change_pct, 25.0)
        self.assertEqual(analytics.days_in_30d, 30)
        self.assertIsNotNone(analytics.daily_avg_30d_gallons)
        self.assertFalse(analytics.high_usage_alert)

    def test_high_usage_spike_triggers_against_prior_30d_baseline(self) -> None:
        today = date(2026, 12, 29)
        # 20 baseline days (2..21 days ago) at 100 gal/day; yesterday (1 day ago) = 160 gal (+60%)
        vals = {d: 100.0 for d in range(2, 22)}
        vals[1] = 160.0

        analytics = compute_usage_analytics(
            _daily_series(today, vals),
            [],
            today,
            high_usage_threshold_pct=50.0,
        )
        self.assertEqual(analytics.baseline_30d_daily_avg_gallons, 100.0)
        self.assertEqual(analytics.yesterday_vs_30d_avg_pct, 60.0)
        self.assertTrue(analytics.high_usage_alert)

    def test_continuous_flow_leak_detected_at_24_consecutive_nonzero_hours(self) -> None:
        today = date(2026, 12, 29)
        end_utc = datetime(2026, 12, 28, 23, 0, tzinfo=timezone.utc)
        # 2 hours of 0, then 24 consecutive hours with >= 1.5 gal/hr (running toilet)
        hourly = _hourly_series(end_utc, [0.0, 0.0] + [2.5] * 20 + [1.5] * 4)

        streak, min_gph, total = analyze_continuous_flow(hourly)
        self.assertEqual(streak, 24)
        self.assertEqual(min_gph, 1.5)
        self.assertEqual(total, 26)

        analytics = compute_usage_analytics([], hourly, today, leak_continuous_hours=24)
        self.assertTrue(analytics.possible_leak)
        self.assertEqual(analytics.leak_reason, "continuous_flow")
        self.assertEqual(analytics.consecutive_nonzero_hours, 24)
        self.assertEqual(analytics.min_continuous_flow_gph, 1.5)

    def test_zero_hour_breaks_continuous_flow_and_clears_leak(self) -> None:
        today = date(2026, 12, 29)
        end_utc = datetime(2026, 12, 28, 23, 0, tzinfo=timezone.utc)
        # 30 hours with a 0-gallon hour 5 hours from the end -> no continuous leak
        hourly = _hourly_series(end_utc, [3.0] * 24 + [0.0] + [3.0] * 5)

        analytics = compute_usage_analytics([], hourly, today, leak_continuous_hours=24)
        self.assertFalse(analytics.possible_leak)
        self.assertIsNone(analytics.leak_reason)
        self.assertEqual(analytics.consecutive_nonzero_hours, 5)

    def test_sustained_3_day_elevated_usage_triggers_leak(self) -> None:
        today = date(2026, 12, 29)
        # 20 baseline days (4..23 days ago) at 100 gal/day; last 3 days (1..3) at 140 gal/day (+40%)
        vals = {d: 100.0 for d in range(4, 24)}
        vals[3] = 135.0
        vals[2] = 140.0
        vals[1] = 145.0

        analytics = compute_usage_analytics(_daily_series(today, vals), [], today)
        self.assertTrue(analytics.possible_leak)
        self.assertEqual(analytics.leak_reason, "sustained_elevated_usage")
        self.assertEqual(analytics.consecutive_elevated_days, 3)

    def test_insufficient_history_returns_none_not_false_positive(self) -> None:
        today = date(2026, 12, 29)
        vals = {1: 200.0, 2: 100.0}
        analytics = compute_usage_analytics(_daily_series(today, vals), [], today)
        self.assertIsNone(analytics.possible_leak)
        self.assertIsNone(analytics.high_usage_alert)
        self.assertIsNone(analytics.week_over_week_change_pct)

    def test_analytics_cache_round_trip(self) -> None:
        analytics = UsageAnalytics(
            daily_avg_7d_gallons=112.5,
            days_in_7d=7,
            daily_avg_30d_gallons=98.4,
            days_in_30d=30,
            prior_7d_gallons=700.0,
            week_over_week_change_pct=12.5,
            baseline_30d_daily_avg_gallons=97.0,
            yesterday_vs_30d_avg_pct=15.0,
            consecutive_nonzero_hours=4,
            min_continuous_flow_gph=1.2,
            consecutive_elevated_days=0,
            possible_leak=False,
            leak_reason=None,
            high_usage_alert=False,
        )
        snap = VeoliaData(
            summary=AccountSummary(account_id="1234567890"),
            analytics=analytics,
        )
        restored = VeoliaData.from_cache_dict(snap.to_cache_dict())
        self.assertIsNotNone(restored)
        assert restored is not None
        self.assertEqual(restored.analytics, analytics)


if __name__ == "__main__":
    unittest.main()
