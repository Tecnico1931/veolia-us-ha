"""Unit tests for Veolia Water US HTML, CSV, form, and cookie parsers."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from custom_components.veolia_us.parser import (
    detect_otp_challenge,
    find_login_form,
    is_authenticated_page,
    is_cloudflare_challenge,
    parse_account_options,
    parse_account_summary,
    parse_bill_detail,
    parse_cookie_input,
    parse_daily_csv,
    parse_hourly_csv,
)

FIXTURES = Path(__file__).parent / "fixtures"
NY_TZ = ZoneInfo("America/New_York")


class TestParsers(unittest.TestCase):
    def test_parse_account_summary_fixture(self) -> None:
        html = (FIXTURES / "account_summary.html").read_text(encoding="utf-8")
        self.assertTrue(is_authenticated_page(html, "https://mywater.veolia.us/account-summary"))

        summary = parse_account_summary(html)
        self.assertEqual(summary.account_id, "1234567890")
        self.assertEqual(summary.display_account_number, "10001234567890")
        self.assertEqual(summary.account_label, "1234567890-100 MAIN ST")
        self.assertEqual(summary.balance_due, 100.83)
        self.assertEqual(summary.due_date, date(2026, 12, 17))
        self.assertEqual(summary.bill_date, date(2026, 12, 2))
        self.assertEqual(summary.service_start, date(2026, 10, 29))
        self.assertEqual(summary.service_end, date(2026, 12, 2))
        self.assertEqual(summary.last_payment_amount, 107.63)
        self.assertEqual(summary.last_payment_date, date(2026, 11, 13))
        self.assertEqual(summary.current_bill_gallons, 2827.44)
        self.assertEqual(summary.latest_bill_id, "987654321")

        self.assertEqual(summary.meter.meter_number, "99887766")
        self.assertEqual(summary.meter.current_reading, 133.0)
        self.assertEqual(summary.meter.previous_reading, 129.0)
        self.assertEqual(summary.meter.total_usage_ccf, 4.0)
        self.assertEqual(summary.meter.total_usage_gallons, 2992.0)
        self.assertEqual(summary.meter.read_type, "Actual")

    def test_parse_bill_detail_fixture(self) -> None:
        html = (FIXTURES / "bill_detail.html").read_text(encoding="utf-8")
        bill = parse_bill_detail(html, bill_id="987654321")
        self.assertEqual(bill.bill_amount, 100.83)
        self.assertEqual(bill.due_status, "Account is Current")
        self.assertEqual(bill.bill_date, date(2026, 12, 2))
        self.assertEqual(bill.fee_surcharge_tax, 13.62)
        self.assertEqual(bill.consumption_charge, 24.11)
        self.assertEqual(bill.base_charge, 63.10)
        self.assertEqual(bill.billed_ccf, 4.0)
        self.assertEqual(bill.billed_gallons, 2992.0)
        self.assertAlmostEqual(bill.effective_rate_per_gallon or 0.0, 24.11 / 2992.0, places=6)
        self.assertAlmostEqual(bill.effective_rate_per_ccf or 0.0, 24.11 / 4.0, places=6)

    def test_parse_multi_account_switcher(self) -> None:
        html = """
        <select id="account-select" name="account_select">
          <option value="/account-summary/10001111111111">Home - 111 Main</option>
          <option value="/account-summary/10002222222222">Rental - 222 Oak</option>
        </select>
        """
        options = parse_account_options(html)
        self.assertEqual([o.account_id for o in options], ["1111111111", "2222222222"])
        self.assertEqual(options[0].label, "Home - 111 Main")

    def test_parse_cookie_input_variants(self) -> None:
        # 1. Chrome "Copy as cURL" with -b and -H user-agent
        curl_cmd = (
            "curl 'https://mywater.veolia.us/account-summary' \\\n"
            "  -H 'user-agent: Mozilla/5.0 TestBrowser' \\\n"
            "  -b 'SSESS1234=abcDEF; cf_clearance=xyz987'"
        )
        cookies, ua = parse_cookie_input(curl_cmd)
        self.assertEqual(cookies, {"SSESS1234": "abcDEF", "cf_clearance": "xyz987"})
        self.assertEqual(ua, "Mozilla/5.0 TestBrowser")

        # 2. Raw Cookie header
        cookies2, ua2 = parse_cookie_input("Cookie: SSESS1234=abc; cf_clearance=def")
        self.assertEqual(cookies2, {"SSESS1234": "abc", "cf_clearance": "def"})
        self.assertIsNone(ua2)

        # 3. JSON input
        cookies3, _ = parse_cookie_input('{"SSESS1234": "val1"}')
        self.assertEqual(cookies3, {"SSESS1234": "val1"})

        # 4. Bare cookie string prefixed with "curl "
        cookies4, _ = parse_cookie_input("curl _cfuvid=tok1; SSESS1234=val2")
        self.assertEqual(cookies4, {"_cfuvid": "tok1", "SSESS1234": "val2"})

    def test_cloudflare_and_login_and_otp_detection(self) -> None:
        cf_html = "<html><head><title>Just a moment...</title></head><body>Performing security verification /cdn-cgi/challenge-platform/</body></html>"
        self.assertTrue(is_cloudflare_challenge(cf_html, status_code=403))

        login_html = """
        <form id="user-login-form" action="/user/login" method="post">
          <input type="hidden" name="form_build_id" value="form-abc123" />
          <input type="hidden" name="form_id" value="user_login_form" />
          <input type="text" name="name" />
          <input type="password" name="pass" />
          <input type="checkbox" name="remember_me" value="1" />
          <input type="submit" name="op" value="Log in" />
        </form>
        """
        form = find_login_form(login_html)
        self.assertIsNotNone(form)
        assert form is not None
        self.assertEqual(form.hidden_values()["form_build_id"], "form-abc123")

        otp_channel_html = """
        <div class="description">Choose where to send your one-time verification code:</div>
        <form action="/user/otp-method" method="post">
          <input type="hidden" name="form_build_id" value="otp-ch-1" />
          <input type="radio" id="opt-email" name="delivery_method" value="email" />
          <label for="opt-email">Email (u***@example.com)</label>
          <input type="radio" id="opt-sms" name="delivery_method" value="sms" />
          <label for="opt-sms">Text Message (***-***-1234)</label>
          <input type="submit" name="op" value="Send Code" />
        </form>
        """
        ch = detect_otp_challenge(otp_channel_html)
        self.assertIsNotNone(ch)
        assert ch is not None
        self.assertEqual(ch.kind, "channel_select")
        self.assertEqual(ch.channel_field_name, "delivery_method")
        self.assertEqual(len(ch.channel_options), 2)

        otp_code_html = """
        <div class="description">Enter the 6-digit verification code sent to your email.</div>
        <form action="/user/otp-verify" method="post">
          <input type="hidden" name="form_build_id" value="otp-code-1" />
          <input type="text" name="verification_code" placeholder="Code" />
          <input type="checkbox" id="trust" name="trust_device" value="1" />
          <label for="trust">Remember this device</label>
          <input type="submit" name="op" value="Verify" />
        </form>
        """
        code_ch = detect_otp_challenge(otp_code_html)
        self.assertIsNotNone(code_ch)
        assert code_ch is not None
        self.assertEqual(code_ch.kind, "code_entry")
        self.assertEqual(code_ch.code_field_name, "verification_code")
        self.assertEqual(code_ch.remember_field_name, "trust_device")

    def test_parse_hourly_csv_sample(self) -> None:
        csv_text = (FIXTURES / "hourly_sample.csv").read_text(encoding="utf-8")
        pts = parse_hourly_csv(csv_text, NY_TZ)
        self.assertEqual(len(pts), 4)
        self.assertEqual(pts[0].gallons, 7.48)
        self.assertAlmostEqual(pts[0].ccf, 0.01, places=5)
        self.assertEqual(pts[0].start_utc, datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))
        self.assertTrue(pts[2].is_valid_reading)  # PARTIAL is valid
        self.assertFalse(pts[3].is_valid_reading)  # NO DATA is not valid

    def test_parse_hourly_csv_dst_fallback_quirk(self) -> None:
        """Verify live-observed DST fall-back day (two 00:00-01:00 rows, 25 rows total)."""
        rows = ["Meter,Start Date,End Date,Water Consumption (Gallons),Data Flag"]
        # Portal quirk on 2026-11-01: emits two 00:00:00..01:00:00 rows, then 01:00..23:00 (25 rows)
        rows.append("99887766,2026-11-01 00:00:00,2026-11-01 01:00:00,7.48,OK")
        rows.append("99887766,2026-11-01 00:00:00,2026-11-01 01:00:00,14.96,OK")
        for hour in range(1, 24):
            nxt = f"2026-11-01 {hour+1:02d}:00:00" if hour < 23 else "2026-11-02 00:00:00"
            rows.append(f"99887766,2026-11-01 {hour:02d}:00:00,{nxt},0,OK")
        # Plus normal 24 rows on 2026-11-02
        for hour in range(24):
            nxt = f"2026-11-02 {hour+1:02d}:00:00" if hour < 23 else "2026-11-03 00:00:00"
            rows.append(f"99887766,2026-11-02 {hour:02d}:00:00,{nxt},0,OK")

        pts = parse_hourly_csv("\n".join(rows), NY_TZ)
        self.assertEqual(len(pts), 49)

        # Every single hour must have a unique, strictly consecutive UTC start!
        starts = [p.start_utc for p in pts]
        self.assertEqual(len(set(starts)), 49)
        self.assertEqual(starts[0], datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc))
        for i in range(1, len(starts)):
            self.assertEqual(starts[i] - starts[i - 1], timedelta(hours=1))
        self.assertEqual(pts[0].gallons, 7.48)
        self.assertEqual(pts[1].gallons, 14.96)

    def test_parse_daily_csv(self) -> None:
        csv_text = (
            "Meter,Start Date,End Date,Water Consumption (Gallons),Data Flag\n"
            "99887766,2026-12-10 00:00:00,2026-12-11 00:00:00,119.68,OK\n"
            "99887766,2026-12-11 00:00:00,2026-12-12 00:00:00,59.84,PARTIAL\n"
        )
        pts = parse_daily_csv(csv_text)
        self.assertEqual(len(pts), 2)
        self.assertEqual(pts[0].day, date(2026, 12, 10))
        self.assertEqual(pts[0].gallons, 119.68)
        self.assertEqual(pts[1].data_flag, "PARTIAL")

    def test_parse_drupal_big_pipe_streamed_summary_and_bill(self) -> None:
        """Verify Drupal 11 BigPipe <script type='application/vnd.drupal-ajax'> hydration."""
        import json as _json

        summary_fragment = (
            '<div id="block-cp-veolia-legacy-useraccountssummary">'
            '<div class="future-payment"><span class="due-balance">$100.83</span></div>'
            '<div class="due-date"><span class="due-date-data">Dec 17, 2026</span></div>'
            '<div class="bills-wrapper">'
            '<div class="total-bal-due"><span class="bill-text">12/02/26</span></div>'
            '<div class="service-dates"><span class="bill-text">10/29/26 - 12/02/26</span></div>'
            '<div class="prev-bal"><span class="bill-text">$107.63 (11/13/26)</span></div>'
            '</div>'
            '<div class="view-details"><a href="/account/1234567890/bill/987654321">View Details</a></div>'
            '</div>'
        )
        usage_fragment = (
            '<div id="block-cp-veolia-legacy-waterusagechartblock">'
            '<div id="total_gallons"></div>'
            '<a href="/water-usage/1234567890">View Water Usage</a>'
            '</div>'
        )
        bigpipe_cmds_1 = _json.dumps(
            [{"command": "insert", "method": "replaceWith", "data": summary_fragment}]
        )
        bigpipe_cmds_2 = _json.dumps(
            [
                {"command": "insert", "method": "replaceWith", "data": usage_fragment},
                {
                    "command": "settings",
                    "settings": {"waterUsage": {"totalGallons": 2827.44, "accountId": "1234567890"}},
                },
            ]
        )
        raw_html = f"""<!DOCTYPE html>
        <html><body>
          <a href="/user/logout">Log out</a>
          <span data-big-pipe-placeholder-id="callback=summary"></span>
          <span data-big-pipe-placeholder-id="callback=usage"></span>
          <table class="water-summary-table"><tbody><tr>
            <td td-label="Meter Number">99887766</td>
            <td td-label="Meter Reading"><span class="current_meter_read">133</span></td>
            <td td-label="Total Usage">4 CCF (2,992 gal)</td>
            <td td-label="Read Type">Actual</td>
          </tr></tbody></table>
          <script type="application/json" data-drupal-selector="drupal-settings-json">{{"autologout": {{"timeout": 900000}}}}</script>
          <script type="application/vnd.drupal-ajax" data-big-pipe-replacement-for-placeholder-with-id="callback=summary">{bigpipe_cmds_1}</script>
          <script type="application/vnd.drupal-ajax" data-big-pipe-replacement-for-placeholder-with-id="callback=usage">{bigpipe_cmds_2}</script>
        </body></html>"""

        summary = parse_account_summary(raw_html)
        self.assertEqual(summary.account_id, "1234567890")
        self.assertEqual(summary.balance_due, 100.83)
        self.assertEqual(summary.due_date, date(2026, 12, 17))
        self.assertEqual(summary.bill_date, date(2026, 12, 2))
        self.assertEqual(summary.last_payment_amount, 107.63)
        self.assertEqual(summary.last_payment_date, date(2026, 11, 13))
        self.assertEqual(summary.latest_bill_id, "987654321")
        self.assertEqual(summary.current_bill_gallons, 2827.44)
        self.assertEqual(summary.autologout_timeout_seconds, 900)
        self.assertEqual(summary.meter.current_reading, 133.0)

        # Also test BigPipe hydration on bill detail page
        bill_fragment = (
            '<div id="block-cp-veolia-legacy-understandingyourbill">'
            '<div class="service-consumption-list-item"><div class="right_cont"><h3>Fee/Surcharge/Tax $13.62</h3></div></div>'
            '<div class="service-consumption-list-item"><div class="right_cont"><h3>Water Consumption Charge $24.11</h3></div></div>'
            '<div class="service-consumption-list-item"><div class="right_cont"><h3>Water Base Charge $63.10</h3></div></div>'
            '</div>'
        )
        bill_cmds = _json.dumps([{"command": "insert", "data": bill_fragment}])
        bill_html = f"""<html><body>
          <script type="application/vnd.drupal-ajax" data-big-pipe-replacement-for-placeholder-with-id="cb">{bill_cmds}</script>
        </body></html>"""
        bill = parse_bill_detail(bill_html, "987654321")
        self.assertEqual(bill.fee_surcharge_tax, 13.62)
        self.assertEqual(bill.consumption_charge, 24.11)
        self.assertEqual(bill.base_charge, 63.10)


if __name__ == "__main__":
    unittest.main()
