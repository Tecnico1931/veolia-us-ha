"""Unit tests for Home Assistant Recorder external statistics builder."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from custom_components.veolia_us.models import HourlyUsagePoint
from custom_components.veolia_us.stats import (
    build_cumulative_cost_statistics,
    build_cumulative_statistics,
    consumption_statistic_id,
    cost_statistic_id,
    gallons_to_configured_unit,
)


def _pt(hour: int, gallons: float, flag: str = "OK", meter: str = "M1") -> HourlyUsagePoint:
    start = datetime(2026, 12, 11, hour, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 11, hour + 1, 0, tzinfo=timezone.utc)
    return HourlyUsagePoint(
        meter_id=meter,
        start_utc=start,
        end_utc=end,
        gallons=gallons,
        ccf=round(gallons / 748.0, 6),
        data_flag=flag,
    )


class TestStats(unittest.TestCase):
    def test_statistic_ids(self) -> None:
        self.assertEqual(consumption_statistic_id("1234567890"), "veolia_us:water_consumption_1234567890")
        self.assertEqual(cost_statistic_id("1234567890"), "veolia_us:water_cost_1234567890")

    def test_filters_no_data_and_accumulates_from_anchor(self) -> None:
        pts = [
            _pt(10, 7.48, "OK"),
            _pt(11, 14.96, "OK"),
            _pt(12, 7.48, "PARTIAL"),
            _pt(13, 0.0, "NO DATA"),
        ]
        stats = build_cumulative_statistics(pts, anchor_sum=100.0, unit="GAL")
        self.assertEqual(len(stats), 3)  # NO DATA skipped
        self.assertEqual(stats[0]["state"], 7.48)
        self.assertEqual(stats[0]["sum"], 107.48)
        self.assertEqual(stats[1]["sum"], 122.44)
        self.assertEqual(stats[2]["sum"], 129.92)

    def test_aggregates_multiple_meters_same_hour(self) -> None:
        pts = [
            _pt(10, 7.48, "OK", meter="M1"),
            _pt(10, 7.48, "OK", meter="M2"),
        ]
        stats = build_cumulative_statistics(pts, anchor_sum=0.0, unit="GAL")
        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0]["state"], 14.96)
        self.assertEqual(stats[0]["sum"], 14.96)

    def test_ccf_unit_and_cost_statistics(self) -> None:
        pts = [_pt(10, 748.0, "OK"), _pt(11, 374.0, "OK")]
        stats_ccf = build_cumulative_statistics(pts, anchor_sum=10.0, unit="CCF")
        self.assertEqual(stats_ccf[0]["state"], 1.0)
        self.assertEqual(stats_ccf[0]["sum"], 11.0)
        self.assertEqual(stats_ccf[1]["sum"], 11.5)

        cost_stats = build_cumulative_cost_statistics(pts, rate_per_gallon=0.01, anchor_sum=5.0)
        self.assertEqual(cost_stats[0]["state"], 7.48)
        self.assertEqual(cost_stats[0]["sum"], 12.48)
        self.assertEqual(cost_stats[1]["sum"], 16.22)

    def test_unit_conversion_helper(self) -> None:
        self.assertEqual(gallons_to_configured_unit(748.0, "CCF"), 1.0)
        self.assertEqual(gallons_to_configured_unit(748.0, "GAL"), 748.0)
        self.assertIsNone(gallons_to_configured_unit(None, "GAL"))


if __name__ == "__main__":
    unittest.main()
