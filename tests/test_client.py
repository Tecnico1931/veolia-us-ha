"""Unit tests for VeoliaUSClient auth flows (Cloudflare, OTP, cookies) and CSV chunking."""
from __future__ import annotations

import asyncio
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

# Provide lightweight aiohttp/yarl shims when running unit tests outside Home Assistant
if "aiohttp" not in sys.modules:
    _aiohttp = types.ModuleType("aiohttp")

    class _ClientError(Exception):
        pass

    class _ClientTimeout:
        def __init__(self, total: int = 30) -> None:
            self.total = total

    _aiohttp.ClientError = _ClientError  # type: ignore[attr-defined]
    _aiohttp.ClientTimeout = _ClientTimeout  # type: ignore[attr-defined]
    _aiohttp.ClientSession = object  # type: ignore[attr-defined]
    _aiohttp.CookieJar = object  # type: ignore[attr-defined]
    sys.modules["aiohttp"] = _aiohttp

if "yarl" not in sys.modules:
    _yarl = types.ModuleType("yarl")

    class _URL(str):
        pass

    _yarl.URL = _URL  # type: ignore[attr-defined]
    sys.modules["yarl"] = _yarl

from custom_components.veolia_us.client import (  # noqa: E402
    VeoliaAuthError,
    VeoliaCloudflareError,
    VeoliaConnectionError,
    VeoliaOtpRequiredError,
    VeoliaUSClient,
)

FIXTURES = Path(__file__).parent / "fixtures"
NY_TZ = ZoneInfo("America/New_York")


class _FakeResponse:
    def __init__(
        self,
        status: int,
        url: str,
        text: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self.url = url
        self._text = text
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}

    async def text(self, errors: str = "replace") -> str:
        return self._text

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class _FakeCookieJar:
    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def clear(self) -> None:
        self.cookies.clear()

    def update_cookies(self, simple: object, response_url: object = None) -> None:
        for k, v in simple.items():  # type: ignore[attr-defined]
            self.cookies[k] = v.value

    def filter_cookies(self, url: object) -> dict[str, types.SimpleNamespace]:
        return {k: types.SimpleNamespace(value=v) for k, v in self.cookies.items()}


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, str] | None]] = []
        self.headers_seen: list[dict[str, str] | None] = []
        self.closed = False
        self.cookie_jar = _FakeCookieJar()

    def request(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        allow_redirects: bool = True,
    ) -> _FakeResponse:
        self.calls.append((method, url, data))
        self.headers_seen.append(headers)
        if not self._responses:
            raise AssertionError(f"Unexpected HTTP call: {method} {url}")
        return self._responses.pop(0)


class TestVeoliaUSClient(unittest.TestCase):
    def test_cloudflare_challenge_raises_typed_error(self) -> None:
        cf_html = "<html><title>Just a moment...</title><body>Performing security verification /cdn-cgi/challenge-platform/</body></html>"
        session = _FakeSession([_FakeResponse(403, "https://mywater.veolia.us/user/login", cf_html)])
        client = VeoliaUSClient(session=session)  # type: ignore[arg-type]

        with self.assertRaises(VeoliaCloudflareError):
            asyncio.run(client.async_login_start("user@example.com", "secret"))

    def test_login_with_email_sms_otp_flow(self) -> None:
        login_html = """
        <form action="/user/login" method="post">
          <input type="hidden" name="form_build_id" value="fb-1" />
          <input type="hidden" name="form_id" value="user_login_form" />
          <input type="text" name="name" />
          <input type="password" name="pass" />
          <input type="checkbox" name="remember_me" value="1" />
          <input type="submit" name="op" value="Log in" />
        </form>
        """
        otp_channel_html = """
        <div class="description">Select how to receive your one-time verification code:</div>
        <form action="/user/otp-method" method="post">
          <input type="hidden" name="form_build_id" value="fb-2" />
          <input type="radio" id="e" name="delivery_method" value="email" />
          <label for="e">Email</label>
          <input type="radio" id="s" name="delivery_method" value="sms" />
          <label for="s">SMS</label>
          <input type="submit" name="op" value="Send" />
        </form>
        """
        otp_code_html = """
        <div class="description">Enter the verification code sent to your email.</div>
        <form action="/user/otp-verify" method="post">
          <input type="hidden" name="form_build_id" value="fb-3" />
          <input type="text" name="otp_code" />
          <input type="checkbox" id="t" name="trust_device" value="1" />
          <label for="t">Trust this device</label>
          <input type="submit" name="op" value="Verify" />
        </form>
        """
        summary_html = (FIXTURES / "account_summary.html").read_text(encoding="utf-8")

        session = _FakeSession(
            [
                _FakeResponse(200, "https://mywater.veolia.us/user/login", login_html),
                _FakeResponse(200, "https://mywater.veolia.us/user/otp-method", otp_channel_html),
                _FakeResponse(200, "https://mywater.veolia.us/user/otp-verify", otp_code_html),
                _FakeResponse(200, "https://mywater.veolia.us/account-summary", summary_html),
            ]
        )
        client = VeoliaUSClient(session=session)  # type: ignore[arg-type]

        # Step 1: Login -> prompts channel select
        with self.assertRaises(VeoliaOtpRequiredError) as ctx1:
            asyncio.run(client.async_login_start("user@example.com", "secret"))
        self.assertEqual(ctx1.exception.challenge.kind, "channel_select")

        # Step 2: Select email -> prompts code entry
        with self.assertRaises(VeoliaOtpRequiredError) as ctx2:
            asyncio.run(client.async_submit_otp_channel(ctx1.exception.challenge, "email"))
        self.assertEqual(ctx2.exception.challenge.kind, "code_entry")

        # Step 3: Submit OTP code -> authenticated summary!
        summary = asyncio.run(client.async_submit_otp_code(ctx2.exception.challenge, "654321"))
        self.assertEqual(summary.account_id, "1234567890")
        self.assertEqual(summary.balance_due, 100.83)

        # Verify trust_device was sent
        _, _, last_payload = session.calls[-1]
        assert last_payload is not None
        self.assertEqual(last_payload["otp_code"], "654321")
        self.assertEqual(last_payload["trust_device"], "1")

    def test_hourly_csv_chunking_over_120_days(self) -> None:
        csv_chunk_1 = (
            "Meter,Start Date,End Date,Water Consumption (Gallons),Data Flag\n"
            "99887766,2026-08-15 00:00:00,2026-08-15 01:00:00,7.48,OK\n"
        )
        csv_empty = "Meter,Start Date,End Date,Water Consumption (Gallons),Data Flag\n"
        csv_chunk_last = (
            "Meter,Start Date,End Date,Water Consumption (Gallons),Data Flag\n"
            "99887766,2026-12-11 07:00:00,2026-12-11 08:00:00,14.96,OK\n"
        )
        session = _FakeSession(
            [
                _FakeResponse(200, "https://mywater.veolia.us/csv", csv_chunk_1, {"Content-Type": "text/csv"}),
                _FakeResponse(200, "https://mywater.veolia.us/csv", csv_empty, {"Content-Type": "text/csv"}),
                _FakeResponse(200, "https://mywater.veolia.us/csv", csv_empty, {"Content-Type": "text/csv"}),
                _FakeResponse(200, "https://mywater.veolia.us/csv", csv_chunk_last, {"Content-Type": "text/csv"}),
            ]
        )
        client = VeoliaUSClient(session=session)  # type: ignore[arg-type]

        pts = asyncio.run(
            client.async_fetch_hourly_usage(
                "1234567890",
                date(2026, 8, 15),
                date(2026, 12, 11),
                NY_TZ,
            )
        )
        self.assertEqual(len(session.calls), 4)
        self.assertIn("/2026-08-15/2026-09-13/HOURLY/GAL", session.calls[0][1])
        self.assertIn("/2026-09-14/2026-10-13/HOURLY/GAL", session.calls[1][1])
        self.assertIn("/2026-10-14/2026-11-12/HOURLY/GAL", session.calls[2][1])
        self.assertIn("/2026-11-13/2026-12-11/HOURLY/GAL", session.calls[3][1])
        self.assertEqual(len(pts), 2)
        self.assertEqual(pts[0].gallons, 7.48)
        self.assertEqual(pts[1].gallons, 14.96)

    def test_timeout_error_includes_type_and_path(self) -> None:
        class _TimeoutSession:
            closed = False

            def request(self, *_args: Any, **_kwargs: Any) -> Any:
                raise asyncio.TimeoutError()

        client = VeoliaUSClient(session=_TimeoutSession())  # type: ignore[arg-type]
        with self.assertRaises(VeoliaConnectionError) as ctx:
            asyncio.run(client.async_validate_session())
        self.assertIn("TimeoutError", str(ctx.exception))
        self.assertIn("/account-summary", str(ctx.exception))

    def test_expired_cookie_session_raises_auth_error(self) -> None:
        login_html = "<form><input name='name'/><input type='password' name='pass'/></form>"
        session = _FakeSession([_FakeResponse(200, "https://mywater.veolia.us/user/login", login_html)])
        client = VeoliaUSClient(cookies={"SSESS": "expired"}, session=session)  # type: ignore[arg-type]

        with self.assertRaises(VeoliaAuthError):
            asyncio.run(client.async_validate_session())

    def test_keepalive_succeeds_and_detects_expiry(self) -> None:
        ok_session = _FakeSession(
            [
                _FakeResponse(
                    200,
                    "https://mywater.veolia.us/autologout_ajax_set_last",
                    '{"time": 900}',
                    {"Content-Type": "application/json"},
                ),
                _FakeResponse(
                    200,
                    "https://mywater.veolia.us/user-myprofile",
                    '<html><body><a href="/user/logout?token=abc">Log out</a></body></html>',
                ),
            ]
        )
        client_ok = VeoliaUSClient(cookies={"SSESS": "live"}, session=ok_session)  # type: ignore[arg-type]
        self.assertTrue(asyncio.run(client_ok.async_keepalive("1234567890")))
        self.assertEqual(
            ok_session.headers_seen[0].get("X-Requested-With"),  # type: ignore[union-attr]
            "XMLHttpRequest",
        )

        expired_session = _FakeSession(
            [
                _FakeResponse(200, "https://mywater.veolia.us/user/login", "<html>login</html>"),
                _FakeResponse(200, "https://mywater.veolia.us/user/login", "<html>login</html>"),
                _FakeResponse(200, "https://mywater.veolia.us/user/login", "<html>login</html>"),
            ]
        )
        client_exp = VeoliaUSClient(cookies={"SSESS": "old"}, session=expired_session)  # type: ignore[arg-type]
        with self.assertRaises(VeoliaAuthError) as ctx:
            asyncio.run(client_exp.async_keepalive("1234567890"))
        self.assertIn("/user/login", str(ctx.exception))

    def test_load_cookies_clears_stale_jar(self) -> None:
        session = _FakeSession([])
        client = VeoliaUSClient(cookies={"OLD_COOKIE": "1"}, session=session)  # type: ignore[arg-type]
        client.load_cookies({"OLD_COOKIE": "1"})
        self.assertIn("OLD_COOKIE", session.cookie_jar.cookies)
        client.load_cookies({"SSESS_NEW": "2", "path": "/"})
        self.assertNotIn("OLD_COOKIE", session.cookie_jar.cookies)
        self.assertEqual(session.cookie_jar.cookies.get("SSESS_NEW"), "2")

    def test_http_429_raises_connection_error_not_auth_error(self) -> None:
        session = _FakeSession(
            [_FakeResponse(429, "https://mywater.veolia.us/account-summary", "Too Many Requests")]
        )
        client = VeoliaUSClient(cookies={"SSESS": "live"}, session=session)  # type: ignore[arg-type]
        with self.assertRaises(VeoliaConnectionError):
            asyncio.run(client.async_fetch_account_summary("1234567890"))

    def test_veolia_data_cache_round_trip(self) -> None:
        from datetime import datetime, timezone
        from custom_components.veolia_us.models import (
            AccountSummary,
            BillBreakdown,
            MeterSummary,
            VeoliaData,
        )

        original = VeoliaData(
            summary=AccountSummary(
                account_id="7886057268",
                account_label="7886057268-434 4TH AVE",
                balance_due=100.83,
                due_date=date(2026, 12, 17),
                current_bill_gallons=2827.44,
                latest_bill_id="B1",
                autologout_timeout_seconds=14400,
                meter=MeterSummary(
                    meter_number="M1",
                    current_reading=133.0,
                    total_usage_gallons=2992.0,
                ),
            ),
            bill_breakdown=BillBreakdown(
                bill_id="B1",
                consumption_charge=24.11,
                base_charge=63.10,
                fee_surcharge_tax=13.62,
                billed_gallons=2992.0,
            ),
            unread_messages=0,
            last_valid_reading_utc=datetime(2026, 12, 13, 11, 0, tzinfo=timezone.utc),
            yesterday_gallons=52.36,
            last_7d_gallons=516.12,
            last_30d_gallons=2244.0,
            fetched_at_utc=datetime(2026, 12, 13, 14, 46, tzinfo=timezone.utc),
        )
        restored = VeoliaData.from_cache_dict(original.to_cache_dict())
        assert restored is not None
        self.assertEqual(restored.summary.account_id, "7886057268")
        self.assertEqual(restored.summary.balance_due, 100.83)
        self.assertEqual(restored.summary.due_date, date(2026, 12, 17))
        self.assertEqual(restored.summary.meter.current_reading, 133.0)
        assert restored.bill_breakdown is not None
        self.assertAlmostEqual(restored.bill_breakdown.effective_rate_per_gallon or 0.0, 24.11 / 2992.0)
        self.assertEqual(restored.yesterday_gallons, 52.36)
        self.assertEqual(restored.last_valid_reading_utc, original.last_valid_reading_utc)

    def test_csv_transient_html_error_does_not_trigger_reauth(self) -> None:
        """An authenticated HTML error page on CSV should retry transiently, not force reauth."""
        err_html = '<html><body><a href="/user/logout">Log out</a><p>Temporary error</p></body></html>'
        session = _FakeSession(
            [
                _FakeResponse(
                    200,
                    "https://mywater.veolia.us/cp-vna-suez-water-usage/csv/1234567890/2026-12-10/2026-12-11/HOURLY/GAL",
                    err_html,
                    {"Content-Type": "text/html; charset=utf-8"},
                )
            ]
        )
        client = VeoliaUSClient(cookies={"SSESS": "live"}, session=session)  # type: ignore[arg-type]
        with self.assertRaises(VeoliaConnectionError):
            asyncio.run(
                client.async_fetch_hourly_usage(
                    "1234567890", date(2026, 12, 10), date(2026, 12, 11), NY_TZ
                )
            )


if __name__ == "__main__":
    unittest.main()
