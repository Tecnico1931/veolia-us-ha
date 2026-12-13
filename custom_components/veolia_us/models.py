"""Typed data models for Veolia Water US (MyWater)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(frozen=True)
class AccountOption:
    """An account discovered in the Veolia portal."""

    account_id: str
    display_number: str
    label: str = ""


@dataclass(frozen=True)
class MeterSummary:
    """Billed meter register summary from the Water Summary table."""

    meter_number: str | None = None
    current_reading: float | None = None
    previous_reading: float | None = None
    total_usage_ccf: float | None = None
    total_usage_gallons: float | None = None
    read_type: str | None = None


@dataclass(frozen=True)
class BillBreakdown:
    """Itemized charges from /account/{account_id}/bill/{bill_id}."""

    bill_id: str
    bill_amount: float | None = None
    due_status: str | None = None
    bill_date: date | None = None
    service_start: date | None = None
    service_end: date | None = None
    consumption_charge: float | None = None
    base_charge: float | None = None
    fee_surcharge_tax: float | None = None
    billed_ccf: float | None = None
    billed_gallons: float | None = None

    @property
    def effective_rate_per_gallon(self) -> float | None:
        """Marginal water consumption rate ($/gallon) when available."""
        if (
            self.consumption_charge is not None
            and self.billed_gallons is not None
            and self.billed_gallons > 0
        ):
            return self.consumption_charge / self.billed_gallons
        return None

    @property
    def effective_rate_per_ccf(self) -> float | None:
        """Marginal water consumption rate ($/CCF) when available."""
        if (
            self.consumption_charge is not None
            and self.billed_ccf is not None
            and self.billed_ccf > 0
        ):
            return self.consumption_charge / self.billed_ccf
        return None


@dataclass(frozen=True)
class AccountSummary:
    """Parsed data from /account-summary."""

    account_id: str
    display_account_number: str | None = None
    account_label: str | None = None
    balance_due: float | None = None
    due_date: date | None = None
    due_date_raw: str | None = None
    bill_date: date | None = None
    service_start: date | None = None
    service_end: date | None = None
    last_payment_amount: float | None = None
    last_payment_date: date | None = None
    current_bill_gallons: float | None = None
    latest_bill_id: str | None = None
    autologout_timeout_seconds: int | None = None
    meter: MeterSummary = field(default_factory=MeterSummary)


@dataclass(frozen=True)
class HourlyUsagePoint:
    """Single hourly consumption point normalized to timezone-aware UTC."""

    meter_id: str
    start_utc: datetime
    end_utc: datetime
    gallons: float
    ccf: float
    data_flag: str  # "OK" | "PARTIAL" | "NO DATA"

    @property
    def is_valid_reading(self) -> bool:
        """True when the portal actually reported meter telemetry (not NO DATA)."""
        return self.data_flag.upper() != "NO DATA"


@dataclass(frozen=True)
class DailyUsagePoint:
    """Single daily consumption summary point."""

    meter_id: str
    day: date
    gallons: float
    ccf: float
    data_flag: str


@dataclass(frozen=True)
class VeoliaData:
    """Combined snapshot returned by the coordinator."""

    summary: AccountSummary
    bill_breakdown: BillBreakdown | None = None
    unread_messages: int | None = None
    hourly_points: list[HourlyUsagePoint] = field(default_factory=list)
    daily_points: list[DailyUsagePoint] = field(default_factory=list)
    last_valid_reading_utc: datetime | None = None
    yesterday_gallons: float | None = None
    last_7d_gallons: float | None = None
    last_30d_gallons: float | None = None
    fetched_at_utc: datetime | None = None
