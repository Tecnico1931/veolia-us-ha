"""Typed data models for Veolia Water US (MyWater)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .analytics import UsageAnalytics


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
    analytics: UsageAnalytics | None = None

    def to_cache_dict(self) -> dict[str, object]:
        """Serialize lightweight sensor snapshot (no credentials or raw arrays) for HA Store."""
        s = self.summary
        m = s.meter
        b = self.bill_breakdown
        return {
            "summary": {
                "account_id": s.account_id,
                "display_account_number": s.display_account_number,
                "account_label": s.account_label,
                "balance_due": s.balance_due,
                "due_date": s.due_date.isoformat() if s.due_date else None,
                "due_date_raw": s.due_date_raw,
                "bill_date": s.bill_date.isoformat() if s.bill_date else None,
                "service_start": s.service_start.isoformat() if s.service_start else None,
                "service_end": s.service_end.isoformat() if s.service_end else None,
                "last_payment_amount": s.last_payment_amount,
                "last_payment_date": (
                    s.last_payment_date.isoformat() if s.last_payment_date else None
                ),
                "current_bill_gallons": s.current_bill_gallons,
                "latest_bill_id": s.latest_bill_id,
                "autologout_timeout_seconds": s.autologout_timeout_seconds,
                "meter": {
                    "meter_number": m.meter_number,
                    "current_reading": m.current_reading,
                    "previous_reading": m.previous_reading,
                    "total_usage_ccf": m.total_usage_ccf,
                    "total_usage_gallons": m.total_usage_gallons,
                    "read_type": m.read_type,
                },
            },
            "bill_breakdown": (
                {
                    "bill_id": b.bill_id,
                    "bill_amount": b.bill_amount,
                    "due_status": b.due_status,
                    "bill_date": b.bill_date.isoformat() if b.bill_date else None,
                    "service_start": b.service_start.isoformat() if b.service_start else None,
                    "service_end": b.service_end.isoformat() if b.service_end else None,
                    "consumption_charge": b.consumption_charge,
                    "base_charge": b.base_charge,
                    "fee_surcharge_tax": b.fee_surcharge_tax,
                    "billed_ccf": b.billed_ccf,
                    "billed_gallons": b.billed_gallons,
                }
                if b
                else None
            ),
            "unread_messages": self.unread_messages,
            "last_valid_reading_utc": (
                self.last_valid_reading_utc.isoformat() if self.last_valid_reading_utc else None
            ),
            "yesterday_gallons": self.yesterday_gallons,
            "last_7d_gallons": self.last_7d_gallons,
            "last_30d_gallons": self.last_30d_gallons,
            "fetched_at_utc": (
                self.fetched_at_utc.isoformat() if self.fetched_at_utc else None
            ),
            "analytics": self.analytics.to_cache_dict() if self.analytics else None,
        }

    @classmethod
    def from_cache_dict(cls, payload: dict[str, object]) -> VeoliaData | None:
        """Reconstruct a cached VeoliaData snapshot from HA Store JSON."""
        if not isinstance(payload, dict):
            return None
        s_raw = payload.get("summary")
        if not isinstance(s_raw, dict) or not s_raw.get("account_id"):
            return None

        def _parse_date(val: object) -> date | None:
            if not isinstance(val, str) or not val:
                return None
            try:
                return date.fromisoformat(val)
            except ValueError:
                return None

        def _parse_dt(val: object) -> datetime | None:
            if not isinstance(val, str) or not val:
                return None
            try:
                parsed = datetime.fromisoformat(val)
            except ValueError:
                return None
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc)
            return parsed

        m_raw = s_raw.get("meter") if isinstance(s_raw.get("meter"), dict) else {}
        meter = MeterSummary(
            meter_number=m_raw.get("meter_number"),  # type: ignore[arg-type]
            current_reading=m_raw.get("current_reading"),  # type: ignore[arg-type]
            previous_reading=m_raw.get("previous_reading"),  # type: ignore[arg-type]
            total_usage_ccf=m_raw.get("total_usage_ccf"),  # type: ignore[arg-type]
            total_usage_gallons=m_raw.get("total_usage_gallons"),  # type: ignore[arg-type]
            read_type=m_raw.get("read_type"),  # type: ignore[arg-type]
        )
        summary = AccountSummary(
            account_id=str(s_raw["account_id"]),
            display_account_number=s_raw.get("display_account_number"),  # type: ignore[arg-type]
            account_label=s_raw.get("account_label"),  # type: ignore[arg-type]
            balance_due=s_raw.get("balance_due"),  # type: ignore[arg-type]
            due_date=_parse_date(s_raw.get("due_date")),
            due_date_raw=s_raw.get("due_date_raw"),  # type: ignore[arg-type]
            bill_date=_parse_date(s_raw.get("bill_date")),
            service_start=_parse_date(s_raw.get("service_start")),
            service_end=_parse_date(s_raw.get("service_end")),
            last_payment_amount=s_raw.get("last_payment_amount"),  # type: ignore[arg-type]
            last_payment_date=_parse_date(s_raw.get("last_payment_date")),
            current_bill_gallons=s_raw.get("current_bill_gallons"),  # type: ignore[arg-type]
            latest_bill_id=s_raw.get("latest_bill_id"),  # type: ignore[arg-type]
            autologout_timeout_seconds=s_raw.get("autologout_timeout_seconds"),  # type: ignore[arg-type]
            meter=meter,
        )

        b_raw = payload.get("bill_breakdown")
        bill = None
        if isinstance(b_raw, dict) and b_raw.get("bill_id"):
            bill = BillBreakdown(
                bill_id=str(b_raw["bill_id"]),
                bill_amount=b_raw.get("bill_amount"),  # type: ignore[arg-type]
                due_status=b_raw.get("due_status"),  # type: ignore[arg-type]
                bill_date=_parse_date(b_raw.get("bill_date")),
                service_start=_parse_date(b_raw.get("service_start")),
                service_end=_parse_date(b_raw.get("service_end")),
                consumption_charge=b_raw.get("consumption_charge"),  # type: ignore[arg-type]
                base_charge=b_raw.get("base_charge"),  # type: ignore[arg-type]
                fee_surcharge_tax=b_raw.get("fee_surcharge_tax"),  # type: ignore[arg-type]
                billed_ccf=b_raw.get("billed_ccf"),  # type: ignore[arg-type]
                billed_gallons=b_raw.get("billed_gallons"),  # type: ignore[arg-type]
            )

        from .analytics import UsageAnalytics

        return cls(
            summary=summary,
            bill_breakdown=bill,
            unread_messages=payload.get("unread_messages"),  # type: ignore[arg-type]
            last_valid_reading_utc=_parse_dt(payload.get("last_valid_reading_utc")),
            yesterday_gallons=payload.get("yesterday_gallons"),  # type: ignore[arg-type]
            last_7d_gallons=payload.get("last_7d_gallons"),  # type: ignore[arg-type]
            last_30d_gallons=payload.get("last_30d_gallons"),  # type: ignore[arg-type]
            fetched_at_utc=_parse_dt(payload.get("fetched_at_utc")),
            analytics=UsageAnalytics.from_cache_dict(payload.get("analytics")),
        )
