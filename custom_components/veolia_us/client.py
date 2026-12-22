"""Async HTTP client for Veolia Water US (https://mywater.veolia.us)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import aiohttp
from yarl import URL

from .const import (
    ACCOUNT_SUMMARY_BY_ID_URL,
    ACCOUNT_SUMMARY_URL,
    AUTOLOGOUT_SET_LAST_URL,
    BASE_URL,
    BILL_DETAIL_URL,
    CSV_USAGE_URL,
    DEFAULT_USER_AGENT,
    HOURLY_CHUNK_DAYS,
    LOGIN_URL,
    MY_PROFILE_URL,
    SESSION_TOKEN_URL,
    UNIT_GAL,
    UNREAD_MESSAGES_URL,
)
from .models import (
    AccountOption,
    AccountSummary,
    BillBreakdown,
    DailyUsagePoint,
    HourlyUsagePoint,
)
from .parser import (
    OtpChallenge,
    detect_otp_challenge,
    find_login_form,
    is_authenticated_page,
    is_cloudflare_challenge,
    parse_account_options,
    parse_account_summary,
    parse_bill_detail,
    parse_daily_csv,
    parse_hourly_csv,
)

_LOGGER = logging.getLogger(__name__)
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=45)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _summarize_html_response(html: str) -> str:
    """Extract a short, safe diagnostic summary (title/snippet) from an HTML error page."""
    if not html:
        return "empty body"
    title_match = _TITLE_RE.search(html[:4000])
    if title_match:
        title = " ".join(title_match.group(1).split())
        if title:
            return f"title={title[:120]!r}"
    plain = " ".join(_TAG_RE.sub(" ", html[:2000]).split())
    return f"snippet={plain[:120]!r}" if plain else "non-text HTML"


def _mask_account_in_url(url: str, account_id: str) -> str:
    """Mask account ID in a URL before logging."""
    if account_id and len(account_id) > 4 and account_id in url:
        return url.replace(account_id, f"...{account_id[-4:]}")
    return url


class VeoliaError(Exception):
    """Base error for Veolia US client."""


class VeoliaConnectionError(VeoliaError):
    """Network, timeout, or transient server error."""


class VeoliaCloudflareError(VeoliaError):
    """Cloudflare bot verification blocked the HTTP request."""


class VeoliaAuthError(VeoliaError):
    """Invalid credentials or expired session requiring reauthentication."""


class VeoliaOtpRequiredError(VeoliaError):
    """Login requires an interactive Email/SMS OTP step."""

    def __init__(self, challenge: OtpChallenge, message: str = "OTP verification required") -> None:
        super().__init__(message)
        self.challenge = challenge


class VeoliaUSClient:
    """Async client for mywater.veolia.us (Drupal 11 portal)."""

    def __init__(
        self,
        *,
        cookies: dict[str, str] | None = None,
        user_agent: str | None = None,
        username: str | None = None,
        password: str | None = None,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._user_agent = (user_agent or DEFAULT_USER_AGENT).strip()
        self._username = username
        self._password = password
        self._external_session = session is not None
        self._session = session
        self._initial_cookies: dict[str, str] = dict(cookies or {})
        self._base_url = URL(BASE_URL)

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            jar = aiohttp.CookieJar(unsafe=False)
            self._session = aiohttp.ClientSession(
                cookie_jar=jar,
                timeout=REQUEST_TIMEOUT,
                headers=self._default_headers(),
            )
            self._external_session = False
            if self._initial_cookies:
                self.load_cookies(self._initial_cookies)
        return self._session

    def _default_headers(self) -> dict[str, str]:
        return {
            "User-Agent": self._user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }

    def load_cookies(self, cookies: dict[str, str]) -> None:
        """Seed session cookie jar with cookies for mywater.veolia.us."""
        self._initial_cookies = dict(cookies)
        if self._session is None or self._session.closed:
            return
        clear_fn = getattr(self._session.cookie_jar, "clear", None)
        if callable(clear_fn):
            clear_fn()
        cf_zone_cookies = {"cf_clearance", "__cf_bm", "_cfuvid"}
        simple: SimpleCookie[str] = SimpleCookie()
        for name, val in cookies.items():
            try:
                simple[name] = val
            except CookieError:
                _LOGGER.debug("Skipping reserved/invalid cookie name: %s", name)
                continue
            if name in cf_zone_cookies:
                simple[name]["domain"] = ".veolia.us"
            simple[name]["path"] = "/"
        self._session.cookie_jar.update_cookies(simple, response_url=self._base_url)

    def export_cookies(self) -> dict[str, str]:
        """Return current cookies stored for mywater.veolia.us."""
        if self._session is None or self._session.closed:
            return dict(self._initial_cookies)
        filtered = self._session.cookie_jar.filter_cookies(self._base_url)
        exported = {name: morsel.value for name, morsel in filtered.items() if morsel.value}
        return exported or dict(self._initial_cookies)

    async def async_close(self) -> None:
        """Close the internal aiohttp session if owned by this client."""
        if self._session and not self._external_session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def __aenter__(self) -> VeoliaUSClient:
        await self._ensure_session()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.async_close()

    async def _request_text(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        allow_relogin: bool = False,
    ) -> tuple[int, str, str, dict[str, str]]:
        """Perform an HTTP request, raising typed exceptions on Cloudflare/network errors."""
        session = await self._ensure_session()
        req_headers = self._default_headers()
        if headers:
            req_headers.update(headers)

        try:
            async with session.request(
                method,
                url,
                data=data,
                headers=req_headers,
                allow_redirects=True,
            ) as resp:
                text = await resp.text(errors="replace")
                resp_headers = dict(resp.headers)
                final_url = str(resp.url)
                status = resp.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            err_name = type(err).__name__
            detail = str(err).strip()
            path = urlsplit(url).path or "/"
            msg = f"Error communicating with mywater.veolia.us ({err_name} on {path})"
            if detail:
                msg = f"{msg}: {detail}"
            raise VeoliaConnectionError(msg) from err

        if is_cloudflare_challenge(text, status_code=status, headers=resp_headers):
            raise VeoliaCloudflareError(
                "mywater.veolia.us presented a Cloudflare security verification check. "
                "Please sign in using your browser and configure the Browser Session Cookies method."
            )

        if status in (408, 429) or status >= 500:
            raise VeoliaConnectionError(f"Veolia portal transient error (HTTP {status})")

        # Detect redirected/expired session when accessing authenticated endpoints
        if allow_relogin and self._is_login_redirect(final_url, status, text):
            if self._username and self._password:
                _LOGGER.debug("Session expired; attempting automated re-login")
                try:
                    await self.async_login_start(self._username, self._password)
                except (VeoliaOtpRequiredError, VeoliaCloudflareError) as err:
                    raise VeoliaAuthError(
                        "Session expired and interactive verification (OTP or Cloudflare) is required."
                    ) from err
                return await self._request_text(
                    method,
                    url,
                    data=data,
                    headers=headers,
                    allow_relogin=False,
                )
            raise VeoliaAuthError("Veolia portal session expired; reauthentication required.")

        return status, final_url, text, resp_headers

    @staticmethod
    def _is_login_redirect(final_url: str, status: int, text: str) -> bool:
        if status in (401, 403):
            return True
        if "/user/login" in final_url.lower():
            return True
        if not is_authenticated_page(text, final_url) and find_login_form(text) is not None:
            return True
        return False

    # ------------------------------------------------------------------
    # Authentication: Browser Cookies & Credentials + Email/SMS OTP
    # ------------------------------------------------------------------

    async def async_validate_session(
        self,
        account_id: str | None = None,
    ) -> tuple[AccountSummary, list[AccountOption]]:
        """Validate existing cookies by fetching /account-summary."""
        url = (
            ACCOUNT_SUMMARY_BY_ID_URL.format(account_id=account_id)
            if account_id
            else ACCOUNT_SUMMARY_URL
        )
        status, final_url, html, _ = await self._request_text("GET", url, allow_relogin=False)
        if status >= 400 or self._is_login_redirect(final_url, status, html):
            raise VeoliaAuthError("Session is not authenticated or has expired.")
        if not is_authenticated_page(html, final_url):
            raise VeoliaAuthError("Unexpected response from /account-summary; session may be invalid.")
        options = parse_account_options(html)
        summary = parse_account_summary(html, fallback_account_id=account_id)
        if not summary.account_id and options:
            summary = parse_account_summary(html, fallback_account_id=options[0].account_id)
        if not summary.account_id:
            raise VeoliaAuthError("Could not determine Veolia account ID from /account-summary.")
        return summary, options

    async def async_login_start(self, username: str, password: str) -> AccountSummary:
        """Start standard Drupal login. Raises VeoliaOtpRequiredError if Email/SMS OTP is prompted."""
        self._username = username
        self._password = password

        status, final_url, html, _ = await self._request_text("GET", LOGIN_URL)
        if is_authenticated_page(html, final_url):
            return parse_account_summary(html)

        form = find_login_form(html)
        if form is None:
            raise VeoliaAuthError(
                f"Could not find login form on {final_url} (HTTP {status}). "
                "The portal layout may have changed or require browser login."
            )

        payload = form.hidden_values()
        user_field = next(
            (f.name for f in form.fields if f.name in ("name", "username", "mail")),
            "name",
        )
        pass_field = next(
            (f.name for f in form.fields if f.field_type == "password" and f.name),
            "pass",
        )
        payload[user_field] = username
        payload[pass_field] = password

        for f in form.fields:
            if f.field_type == "checkbox" and "remember" in f.name.lower():
                payload[f.name] = f.value or "1"
            elif f.field_type in ("submit", "button:submit") and f.name:
                payload.setdefault(f.name, f.value or "Log in")

        post_url = urljoin(final_url, form.action) if form.action else LOGIN_URL
        status, post_final_url, post_html, _ = await self._request_text(
            "POST",
            post_url,
            data=payload,
            headers={"Referer": final_url},
        )
        return await self._handle_post_auth_response(status, post_final_url, post_html)

    async def async_submit_otp_channel(
        self,
        challenge: OtpChallenge,
        channel_value: str,
    ) -> AccountSummary:
        """Select Email or SMS OTP delivery channel and request the code."""
        payload = challenge.form.hidden_values()
        if challenge.channel_field_name:
            payload[challenge.channel_field_name] = channel_value
        if challenge.submit_name:
            payload[challenge.submit_name] = challenge.submit_value or "Send"

        post_url = urljoin(BASE_URL, challenge.form.action) if challenge.form.action else LOGIN_URL
        status, final_url, html, _ = await self._request_text(
            "POST",
            post_url,
            data=payload,
            headers={"Referer": post_url},
        )
        return await self._handle_post_auth_response(status, final_url, html)

    async def async_submit_otp_code(
        self,
        challenge: OtpChallenge,
        code: str,
        *,
        trust_device: bool = True,
    ) -> AccountSummary:
        """Submit the Email/SMS verification code."""
        payload = challenge.form.hidden_values()
        if challenge.code_field_name:
            payload[challenge.code_field_name] = code.strip()
        if trust_device and challenge.remember_field_name:
            payload[challenge.remember_field_name] = "1"
        if challenge.submit_name:
            payload[challenge.submit_name] = challenge.submit_value or "Verify"

        post_url = urljoin(BASE_URL, challenge.form.action) if challenge.form.action else LOGIN_URL
        status, final_url, html, _ = await self._request_text(
            "POST",
            post_url,
            data=payload,
            headers={"Referer": post_url},
        )
        return await self._handle_post_auth_response(status, final_url, html)

    async def _handle_post_auth_response(
        self,
        status: int,
        final_url: str,
        html: str,
    ) -> AccountSummary:
        if is_authenticated_page(html, final_url):
            if "/account-summary" in final_url:
                return parse_account_summary(html)
            summary, _ = await self.async_validate_session()
            return summary

        otp = detect_otp_challenge(html)
        if otp is not None:
            raise VeoliaOtpRequiredError(otp, otp.prompt_text)

        if status >= 400 or "/user/login" in final_url or find_login_form(html) is not None:
            raise VeoliaAuthError("Invalid username, password, or verification code.")

        # Follow up with /account-summary check in case login landed on a regional home page
        summary, _ = await self.async_validate_session()
        return summary

    # ------------------------------------------------------------------
    # Portal Data Fetching (Summary, Bill Detail, CSV Usage, Messages)
    # ------------------------------------------------------------------

    async def async_fetch_account_summary(self, account_id: str | None = None) -> AccountSummary:
        """Fetch and parse /account-summary (or /account-summary/{account_id})."""
        url = (
            ACCOUNT_SUMMARY_BY_ID_URL.format(account_id=account_id)
            if account_id
            else ACCOUNT_SUMMARY_URL
        )
        status, final_url, html, _ = await self._request_text("GET", url, allow_relogin=True)
        if status >= 400 or not is_authenticated_page(html, final_url):
            raise VeoliaAuthError("Unable to load /account-summary; session may have expired.")
        return parse_account_summary(html, fallback_account_id=account_id)

    async def async_fetch_bill_detail(self, account_id: str, bill_id: str) -> BillBreakdown | None:
        """Fetch itemized charges from /account/{account_id}/bill/{bill_id}."""
        url = BILL_DETAIL_URL.format(account_id=account_id, bill_id=bill_id)
        status, final_url, html, _ = await self._request_text("GET", url, allow_relogin=True)
        if status >= 400 or not is_authenticated_page(html, final_url):
            _LOGGER.warning("Could not load bill detail %s (HTTP %s)", bill_id, status)
            return None
        return parse_bill_detail(html, bill_id=bill_id)

    async def async_fetch_unread_messages(self) -> int | None:
        """Fetch unread message count from /message-center/unread-count."""
        status, _, text, _ = await self._request_text(
            "GET",
            UNREAD_MESSAGES_URL,
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
            allow_relogin=True,
        )
        if status != 200:
            return None
        try:
            payload = json.loads(text)
            count = payload.get("unread_count")
            return int(count) if count is not None else None
        except (json.JSONDecodeError, ValueError, TypeError):
            return None

    async def async_keepalive(self, account_id: str | None = None) -> bool:
        """Keep both Drupal's session and drupal/autologout idle timer alive.

        mywater.veolia.us uses the Drupal `autologout` module, which ignores background
        XHR badge pollers like /message-center/unread-count. We explicitly touch
        /autologout_ajax_set_last (Drupal autologout's timer reset endpoint) and fetch
        a lightweight non-AJAX authenticated page (/user-myprofile) to refresh both
        $_SESSION['autologout_last'] and Drupal's session timestamp, then verify the
        response is genuinely authenticated.
        """
        # 1. Reset drupal/autologout server-side last-activity timestamp if endpoint exists
        try:
            await self._request_text(
                "GET",
                AUTOLOGOUT_SET_LAST_URL,
                headers={
                    "Accept": "application/json, text/javascript, */*; q=0.01",
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": ACCOUNT_SUMMARY_URL,
                },
                allow_relogin=False,
            )
        except VeoliaError:
            # Non-fatal if path differs; the full page request below also resets session/autologout
            pass

        # 2. Fetch lightweight non-AJAX authenticated page (no X-Requested-With header)
        check_url = MY_PROFILE_URL
        status, final_url, html, _ = await self._request_text(
            "GET",
            check_url,
            headers={"Referer": ACCOUNT_SUMMARY_URL},
            allow_relogin=False,
        )
        if status == 200 and is_authenticated_page(html, final_url):
            return True

        # Fallback check against /account-summary/{account_id} if /user-myprofile layout differs
        fallback_url = (
            ACCOUNT_SUMMARY_BY_ID_URL.format(account_id=account_id)
            if account_id
            else ACCOUNT_SUMMARY_URL
        )
        status2, final_url2, html2, _ = await self._request_text(
            "GET",
            fallback_url,
            headers={"Referer": ACCOUNT_SUMMARY_URL},
            allow_relogin=False,
        )
        if status2 == 200 and is_authenticated_page(html2, final_url2):
            return True

        raise VeoliaAuthError(
            f"Veolia portal session expired during keep-alive check "
            f"(profile={status}->{final_url}, summary={status2}->{final_url2})."
        )

    async def async_fetch_hourly_usage(
        self,
        account_id: str,
        start_date: date,
        end_date: date,
        tz: ZoneInfo | timezone,
        *,
        unit: str = UNIT_GAL,
    ) -> list[HourlyUsagePoint]:
        """Fetch HOURLY CSV data in <= 90-day chunks and return merged UTC-normalized points."""
        if end_date < start_date:
            return []

        merged: dict[tuple[str, Any], HourlyUsagePoint] = {}
        chunk_start = start_date

        while chunk_start <= end_date:
            chunk_end = min(chunk_start + timedelta(days=HOURLY_CHUNK_DAYS), end_date)
            url = CSV_USAGE_URL.format(
                account_id=account_id,
                start=chunk_start.isoformat(),
                end=chunk_end.isoformat(),
                period="HOURLY",
                unit=unit,
            )
            status, final_url, text, headers = await self._request_text(
                "GET",
                url,
                headers={"Accept": "text/csv,*/*;q=0.8", "Referer": f"{BASE_URL}/water-usage"},
                allow_relogin=True,
            )
            if status != 200 or "/user/login" in final_url:
                raise VeoliaAuthError(f"Failed to download hourly CSV (HTTP {status})")

            content_type = headers.get("Content-Type", "").lower()
            if "html" in content_type and "meter," not in text[:120].lower():
                if self._is_login_redirect(final_url, status, text):
                    raise VeoliaAuthError(
                        "Portal redirected CSV request to login; session has expired."
                    )
                html_hint = _summarize_html_response(text)
                safe_url = _mask_account_in_url(final_url, account_id)
                _LOGGER.warning(
                    "Veolia hourly CSV returned HTML (HTTP %s, url=%s, content_type=%s, %s)",
                    status,
                    safe_url,
                    content_type or "unknown",
                    html_hint,
                )
                raise VeoliaConnectionError(
                    f"Portal returned HTML instead of hourly CSV ({html_hint}); "
                    "account may not have hourly AMI data or portal had a transient error."
                )

            for pt in parse_hourly_csv(text, tz):
                key = (pt.meter_id, pt.start_utc)
                existing = merged.get(key)
                if existing is None or pt.is_valid_reading or not existing.is_valid_reading:
                    merged[key] = pt

            chunk_start = chunk_end + timedelta(days=1)

        points = list(merged.values())
        points.sort(key=lambda p: (p.start_utc, p.meter_id))
        return points

    async def async_fetch_daily_usage(
        self,
        account_id: str,
        start_date: date,
        end_date: date,
        *,
        unit: str = UNIT_GAL,
    ) -> list[DailyUsagePoint]:
        """Fetch DAILY CSV data (portal supports 365-day windows cleanly)."""
        if end_date < start_date:
            return []

        url = CSV_USAGE_URL.format(
            account_id=account_id,
            start=start_date.isoformat(),
            end=end_date.isoformat(),
            period="DAILY",
            unit=unit,
        )
        status, final_url, text, headers = await self._request_text(
            "GET",
            url,
            headers={"Accept": "text/csv,*/*;q=0.8", "Referer": f"{BASE_URL}/water-usage"},
            allow_relogin=True,
        )
        if status != 200 or "/user/login" in final_url:
            raise VeoliaAuthError(f"Failed to download daily CSV (HTTP {status})")

        content_type = headers.get("Content-Type", "").lower()
        if "html" in content_type and "meter," not in text[:120].lower():
            if self._is_login_redirect(final_url, status, text):
                raise VeoliaAuthError(
                    "Portal redirected daily CSV request to login; session has expired."
                )
            html_hint = _summarize_html_response(text)
            safe_url = _mask_account_in_url(final_url, account_id)
            _LOGGER.warning(
                "Veolia daily CSV returned HTML (HTTP %s, url=%s, content_type=%s, %s)",
                status,
                safe_url,
                content_type or "unknown",
                html_hint,
            )
            raise VeoliaConnectionError(
                f"Portal returned HTML instead of daily CSV ({html_hint}); "
                "account may not have daily usage data or portal had a transient error."
            )

        return parse_daily_csv(text)
