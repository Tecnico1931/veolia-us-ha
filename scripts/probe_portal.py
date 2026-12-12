#!/usr/bin/env python3
"""Diagnostic CLI to test mywater.veolia.us connectivity with PII redaction.

Usage examples:
  # Test with cookies pasted from browser DevTools ("Copy as cURL" or Cookie header):
  python3 scripts/probe_portal.py --cookie-file /path/to/curl_or_cookie.txt --tz America/New_York

  # Test direct login (will prompt for Email/SMS OTP if required):
  python3 scripts/probe_portal.py --username you@example.com --tz America/New_York
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

# Allow running from repository root without installing
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from custom_components.veolia_us.client import (  # noqa: E402
    VeoliaAuthError,
    VeoliaCloudflareError,
    VeoliaOtpRequiredError,
    VeoliaUSClient,
)
from custom_components.veolia_us.parser import parse_cookie_input  # noqa: E402


def _redact(value: str | None) -> str | None:
    if not value:
        return value
    if len(value) <= 4:
        return "****"
    return f"***{value[-4:]}"


async def _run(args: argparse.Namespace) -> int:
    cookies: dict[str, str] = {}
    user_agent: str | None = args.user_agent

    if args.cookie_file:
        raw = Path(args.cookie_file).read_text(encoding="utf-8")
        cookies, detected_ua = parse_cookie_input(raw)
        if detected_ua and not user_agent:
            user_agent = detected_ua
    elif args.cookie:
        cookies, detected_ua = parse_cookie_input(args.cookie)
        if detected_ua and not user_agent:
            user_agent = detected_ua

    tz = ZoneInfo(args.tz)

    async with VeoliaUSClient(cookies=cookies, user_agent=user_agent) as client:
        if args.username:
            password = args.password or getpass.getpass("Veolia password: ")
            try:
                summary = await client.async_login_start(args.username, password)
            except VeoliaOtpRequiredError as err:
                challenge = err.challenge
                while True:
                    print(f"\n[OTP Required] {challenge.prompt_text}")
                    try:
                        if challenge.kind == "channel_select":
                            for i, (val, lbl) in enumerate(challenge.channel_options, start=1):
                                print(f"  {i}. {lbl} ({val})")
                            choice = int(input("Select delivery option number: ").strip()) - 1
                            summary = await client.async_submit_otp_channel(
                                challenge, challenge.channel_options[choice][0]
                            )
                        else:
                            code = input("Enter verification code: ").strip()
                            summary = await client.async_submit_otp_code(challenge, code)
                        break
                    except VeoliaOtpRequiredError as next_err:
                        challenge = next_err.challenge
        else:
            if not cookies:
                print("Error: provide --cookie, --cookie-file, or --username", file=sys.stderr)
                return 2
            summary, _ = await client.async_validate_session()

        bill = None
        if summary.latest_bill_id:
            bill = await client.async_fetch_bill_detail(summary.account_id, summary.latest_bill_id)

        unread = await client.async_fetch_unread_messages()
        today = date.today()
        hourly = await client.async_fetch_hourly_usage(
            summary.account_id,
            today - timedelta(days=args.days),
            today,
            tz,
        )
        valid_hourly = [p for p in hourly if p.is_valid_reading]

        report = {
            "account_id": _redact(summary.account_id),
            "balance_due": summary.balance_due,
            "due_date": summary.due_date.isoformat() if summary.due_date else summary.due_date_raw,
            "bill_date": summary.bill_date.isoformat() if summary.bill_date else None,
            "current_bill_gallons": summary.current_bill_gallons,
            "meter_number": _redact(summary.meter.meter_number),
            "meter_reading": summary.meter.current_reading,
            "previous_reading": summary.meter.previous_reading,
            "billed_ccf": summary.meter.total_usage_ccf,
            "billed_gallons": summary.meter.total_usage_gallons,
            "read_type": summary.meter.read_type,
            "bill_breakdown": {
                "consumption_charge": bill.consumption_charge if bill else None,
                "base_charge": bill.base_charge if bill else None,
                "fee_surcharge_tax": bill.fee_surcharge_tax if bill else None,
                "effective_rate_per_gallon": (
                    round(bill.effective_rate_per_gallon, 6)
                    if bill and bill.effective_rate_per_gallon
                    else None
                ),
            },
            "unread_messages": unread,
            "hourly_rows_total": len(hourly),
            "hourly_rows_valid": len(valid_hourly),
            "latest_valid_hour_utc": (
                valid_hourly[-1].start_utc.isoformat() if valid_hourly else None
            ),
            "cookie_names": sorted(client.export_cookies().keys()),
        }
        print(json.dumps(report, indent=2))
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe mywater.veolia.us portal (redacted output)")
    parser.add_argument("--cookie", help="Raw Cookie header or 'Copy as cURL' string")
    parser.add_argument("--cookie-file", help="Path to file containing Cookie header or cURL command")
    parser.add_argument("--user-agent", help="Override User-Agent header")
    parser.add_argument("--username", help="Veolia portal username (for direct login test)")
    parser.add_argument("--password", help="Veolia portal password (prompted if omitted)")
    parser.add_argument("--days", type=int, default=7, help="Days of hourly usage to fetch (default: 7)")
    parser.add_argument("--tz", default="America/New_York", help="IANA timezone (default: America/New_York)")
    args = parser.parse_args()
    try:
        return asyncio.run(_run(args))
    except VeoliaCloudflareError as err:
        print(f"CLOUDFLARE_BLOCKED: {err}", file=sys.stderr)
        return 3
    except VeoliaAuthError as err:
        print(f"AUTH_ERROR: {err}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
