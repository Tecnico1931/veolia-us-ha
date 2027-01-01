"""Config flow, Email/SMS OTP flow, Reauth flow, and Options flow for Veolia Water US."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .client import (
    VeoliaAuthError,
    VeoliaCloudflareError,
    VeoliaConnectionError,
    VeoliaOtpRequiredError,
    VeoliaUSClient,
)
from .const import (
    AUTH_METHOD_COOKIES,
    AUTH_METHOD_CREDENTIALS,
    BASE_URL,
    CONF_ACCOUNT_ID,
    CONF_ACCOUNT_LABEL,
    CONF_AUTH_METHOD,
    CONF_BACKFILL_DAYS,
    CONF_BROWSER_SYNC_ONLY,
    CONF_COOKIES,
    CONF_EXCLUSION_ENTITIES,
    CONF_HIGH_USAGE_THRESHOLD_PCT,
    CONF_IMPORT_COST_STATS,
    CONF_KEEPALIVE_MINUTES,
    CONF_LEAK_CONTINUOUS_HOURS,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_STALE_READING_HOURS,
    CONF_UNIT,
    CONF_USER_AGENT,
    CONF_USERNAME,
    DEFAULT_BACKFILL_DAYS,
    DEFAULT_HIGH_USAGE_THRESHOLD_PCT,
    DEFAULT_KEEPALIVE_MINUTES,
    DEFAULT_LEAK_CONTINUOUS_HOURS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DEFAULT_STALE_READING_HOURS,
    DEFAULT_UNIT,
    DEFAULT_USER_AGENT,
    DOMAIN,
    MAX_BACKFILL_DAYS,
    MAX_HIGH_USAGE_THRESHOLD_PCT,
    MAX_KEEPALIVE_MINUTES,
    MAX_LEAK_CONTINUOUS_HOURS,
    MAX_STALE_READING_HOURS,
    UNIT_CCF,
    UNIT_GAL,
)
from .models import AccountOption, AccountSummary
from .parser import OtpChallenge, parse_cookie_input

_LOGGER = logging.getLogger(__name__)


class VeoliaUSConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Veolia Water US (MyWater)."""

    VERSION = 1

    def __init__(self) -> None:
        self._client: VeoliaUSClient | None = None
        self._auth_method: str = AUTH_METHOD_COOKIES
        self._username: str | None = None
        self._password: str | None = None
        self._user_agent: str = DEFAULT_USER_AGENT
        self._unit: str = DEFAULT_UNIT
        self._backfill_days: int = DEFAULT_BACKFILL_DAYS
        self._otp_challenge: OtpChallenge | None = None
        self._account_options: list[AccountOption] = []
        self._summary: AccountSummary | None = None
        self._reauth_entry: config_entries.ConfigEntry | None = None
        self._is_reconfigure: bool = False

    async def _async_close_client(self) -> None:
        if self._client is not None:
            await self._client.async_close()
            self._client = None

    # ------------------------------------------------------------------
    # Step 1: Choose authentication method
    # ------------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let the user choose between Browser Session Cookies or Credentials + Email/SMS OTP."""
        if user_input is not None:
            self._auth_method = user_input[CONF_AUTH_METHOD]
            if self._auth_method == AUTH_METHOD_CREDENTIALS:
                return await self.async_step_credentials()
            return await self.async_step_cookies()

        schema = vol.Schema(
            {
                vol.Required(CONF_AUTH_METHOD, default=AUTH_METHOD_COOKIES): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(
                                value=AUTH_METHOD_COOKIES,
                                label="Browser Session Cookies / Copy as cURL (Recommended)",
                            ),
                            selector.SelectOptionDict(
                                value=AUTH_METHOD_CREDENTIALS,
                                label="Username & Password (+ Email/SMS OTP if allowed by Cloudflare)",
                            ),
                        ],
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    # ------------------------------------------------------------------
    # Step 2A: Browser Session Cookies / cURL paste
    # ------------------------------------------------------------------

    async def async_step_cookies(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Configure using browser session cookies or a pasted 'Copy as cURL' command."""
        errors: dict[str, str] = {}

        if user_input is not None:
            cookies, detected_ua = parse_cookie_input(user_input[CONF_COOKIES])
            ua = (user_input.get(CONF_USER_AGENT) or detected_ua or DEFAULT_USER_AGENT).strip()
            self._user_agent = ua
            self._unit = user_input.get(CONF_UNIT, self._unit)
            self._backfill_days = int(user_input.get(CONF_BACKFILL_DAYS, self._backfill_days))

            if not cookies:
                errors["base"] = "invalid_cookies"
            else:
                await self._async_close_client()
                self._client = VeoliaUSClient(cookies=cookies, user_agent=ua)
                try:
                    summary, options = await self._client.async_validate_session(
                        account_id=(
                            self._reauth_entry.data.get(CONF_ACCOUNT_ID)
                            if self._reauth_entry
                            else None
                        )
                    )
                    self._summary = summary
                    self._account_options = options
                    return await self._async_finish_or_select_account()
                except VeoliaCloudflareError:
                    errors["base"] = "cloudflare_blocked"
                except VeoliaAuthError:
                    errors["base"] = "invalid_auth"
                except VeoliaConnectionError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Unexpected error validating Veolia US cookies")
                    errors["base"] = "unknown"
                finally:
                    if errors:
                        await self._async_close_client()

        fields: dict[Any, Any] = {
            vol.Required(CONF_COOKIES): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            ),
            vol.Optional(CONF_USER_AGENT, default=""): str,
        }
        if self._reauth_entry is None:
            fields[vol.Required(CONF_UNIT, default=self._unit)] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=UNIT_GAL, label="Gallons (gal)"),
                        selector.SelectOptionDict(value=UNIT_CCF, label="CCF (100 cubic feet)"),
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
            fields[vol.Required(CONF_BACKFILL_DAYS, default=self._backfill_days)] = vol.All(
                vol.Coerce(int), vol.Range(min=7, max=MAX_BACKFILL_DAYS)
            )

        return self.async_show_form(
            step_id="cookies",
            data_schema=vol.Schema(fields),
            description_placeholders={"portal_url": BASE_URL},
            errors=errors,
        )

    # ------------------------------------------------------------------
    # Step 2B: Username & Password + Email/SMS OTP
    # ------------------------------------------------------------------

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Authenticate using Veolia portal username & password (supporting Email/SMS OTP)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._username = user_input[CONF_USERNAME].strip()
            self._password = user_input[CONF_PASSWORD]
            self._unit = user_input.get(CONF_UNIT, self._unit)
            self._backfill_days = int(user_input.get(CONF_BACKFILL_DAYS, self._backfill_days))

            await self._async_close_client()
            self._client = VeoliaUSClient(
                username=self._username,
                password=self._password,
                user_agent=self._user_agent,
            )
            try:
                summary = await self._client.async_login_start(self._username, self._password)
                self._summary = summary
                _, options = await self._client.async_validate_session(summary.account_id)
                self._account_options = options
                return await self._async_finish_or_select_account()
            except VeoliaOtpRequiredError as err:
                self._otp_challenge = err.challenge
                if err.challenge.kind == "channel_select":
                    return await self.async_step_otp_channel()
                return await self.async_step_otp_code()
            except VeoliaCloudflareError:
                errors["base"] = "cloudflare_blocked"
                await self._async_close_client()
            except VeoliaAuthError:
                errors["base"] = "invalid_auth"
                await self._async_close_client()
            except VeoliaConnectionError:
                errors["base"] = "cannot_connect"
                await self._async_close_client()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during Veolia US login")
                errors["base"] = "unknown"
                await self._async_close_client()

        default_user = (
            self._reauth_entry.data.get(CONF_USERNAME, "")
            if self._reauth_entry
            else (self._username or "")
        )
        fields: dict[Any, Any] = {
            vol.Required(CONF_USERNAME, default=default_user): str,
            vol.Required(CONF_PASSWORD): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
        }
        if self._reauth_entry is None:
            fields[vol.Required(CONF_UNIT, default=self._unit)] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=UNIT_GAL, label="Gallons (gal)"),
                        selector.SelectOptionDict(value=UNIT_CCF, label="CCF (100 cubic feet)"),
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
            fields[vol.Required(CONF_BACKFILL_DAYS, default=self._backfill_days)] = vol.All(
                vol.Coerce(int), vol.Range(min=7, max=MAX_BACKFILL_DAYS)
            )

        return self.async_show_form(
            step_id="credentials",
            data_schema=vol.Schema(fields),
            errors=errors,
        )

    async def async_step_otp_channel(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let the user choose Email or SMS for OTP delivery."""
        errors: dict[str, str] = {}
        challenge = self._otp_challenge
        if challenge is None or self._client is None:
            return self.async_abort(reason="unknown")

        if user_input is not None:
            try:
                summary = await self._client.async_submit_otp_channel(
                    challenge, user_input["channel"]
                )
                self._summary = summary
                _, options = await self._client.async_validate_session(summary.account_id)
                self._account_options = options
                return await self._async_finish_or_select_account()
            except VeoliaOtpRequiredError as err:
                self._otp_challenge = err.challenge
                return await self.async_step_otp_code()
            except VeoliaCloudflareError:
                errors["base"] = "cloudflare_blocked"
            except VeoliaAuthError:
                errors["base"] = "invalid_auth"
            except VeoliaConnectionError:
                errors["base"] = "cannot_connect"

        options = [
            selector.SelectOptionDict(value=val, label=lbl)
            for val, lbl in challenge.channel_options
        ] or [
            selector.SelectOptionDict(value="email", label="Email"),
            selector.SelectOptionDict(value="sms", label="SMS"),
        ]
        schema = vol.Schema(
            {
                vol.Required("channel", default=options[0]["value"]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="otp_channel",
            data_schema=schema,
            description_placeholders={"prompt": challenge.prompt_text},
            errors=errors,
        )

    async def async_step_otp_code(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Accept the Email/SMS verification code from the user."""
        errors: dict[str, str] = {}
        challenge = self._otp_challenge
        if challenge is None or self._client is None:
            return self.async_abort(reason="unknown")

        if user_input is not None:
            try:
                summary = await self._client.async_submit_otp_code(
                    challenge,
                    user_input["otp_code"],
                    trust_device=True,
                )
                self._summary = summary
                _, options = await self._client.async_validate_session(summary.account_id)
                self._account_options = options
                return await self._async_finish_or_select_account()
            except VeoliaOtpRequiredError as err:
                self._otp_challenge = err.challenge
                errors["base"] = "invalid_otp"
            except VeoliaCloudflareError:
                errors["base"] = "cloudflare_blocked"
            except VeoliaAuthError:
                errors["base"] = "invalid_otp"
            except VeoliaConnectionError:
                errors["base"] = "cannot_connect"

        schema = vol.Schema({vol.Required("otp_code"): str})
        return self.async_show_form(
            step_id="otp_code",
            data_schema=schema,
            description_placeholders={"prompt": challenge.prompt_text},
            errors=errors,
        )

    # ------------------------------------------------------------------
    # Step 3: Multi-account selector (only shown if >1 account found)
    # ------------------------------------------------------------------

    async def _async_finish_or_select_account(self) -> FlowResult:
        if self._reauth_entry is not None:
            return await self._async_complete_reauth()

        if len(self._account_options) > 1:
            return await self.async_step_select_account()

        assert self._summary is not None
        return await self._async_create_entry_for_account(
            self._summary.account_id,
            self._summary.account_label,
        )

    async def async_step_select_account(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Choose which water account to integrate when multiple exist."""
        if user_input is not None:
            chosen_id = user_input[CONF_ACCOUNT_ID]
            chosen = next(
                (o for o in self._account_options if o.account_id == chosen_id),
                None,
            )
            return await self._async_create_entry_for_account(
                chosen_id,
                chosen.label if chosen else None,
            )

        opts = [
            selector.SelectOptionDict(
                value=o.account_id,
                label=f"{o.display_number} ({o.label})" if o.label else o.display_number,
            )
            for o in self._account_options
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_ACCOUNT_ID, default=opts[0]["value"]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=opts,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id="select_account", data_schema=schema)

    async def _async_create_entry_for_account(
        self, account_id: str, account_label: str | None
    ) -> FlowResult:
        cookies = self._client.export_cookies() if self._client else {}
        await self._async_close_client()

        await self.async_set_unique_id(f"veolia_us_{account_id}")
        self._abort_if_unique_id_configured()

        title = f"Veolia Water ({account_id[-4:]})"
        data: dict[str, Any] = {
            CONF_AUTH_METHOD: self._auth_method,
            CONF_ACCOUNT_ID: account_id,
            CONF_ACCOUNT_LABEL: account_label or "",
            CONF_COOKIES: cookies,
            CONF_USER_AGENT: self._user_agent,
            CONF_UNIT: self._unit,
            CONF_BACKFILL_DAYS: self._backfill_days,
        }
        if self._username and self._password:
            data[CONF_USERNAME] = self._username
            data[CONF_PASSWORD] = self._password

        return self.async_create_entry(title=title, data=data)

    # ------------------------------------------------------------------
    # Native Home Assistant Reauthentication & Reconfigure Flows
    # ------------------------------------------------------------------

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> FlowResult:
        """Start reauthentication when session cookies expire or OTP is required."""
        self._is_reconfigure = False
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        self._auth_method = entry_data.get(CONF_AUTH_METHOD, AUTH_METHOD_COOKIES)
        self._user_agent = entry_data.get(CONF_USER_AGENT, DEFAULT_USER_AGENT)
        self._username = entry_data.get(CONF_USERNAME)
        return await self.async_step_reauth_confirm()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Allow refreshing session cookies or credentials anytime from the UI Reconfigure menu."""
        self._is_reconfigure = True
        self._reauth_entry = self._get_reconfigure_entry()
        entry_data = self._reauth_entry.data
        self._auth_method = entry_data.get(CONF_AUTH_METHOD, AUTH_METHOD_COOKIES)
        self._user_agent = entry_data.get(CONF_USER_AGENT, DEFAULT_USER_AGENT)
        self._username = entry_data.get(CONF_USERNAME)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let user pick Browser Cookies or Credentials + OTP to refresh their session."""
        if user_input is not None:
            self._auth_method = user_input[CONF_AUTH_METHOD]
            if self._auth_method == AUTH_METHOD_CREDENTIALS:
                return await self.async_step_credentials()
            return await self.async_step_cookies()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_AUTH_METHOD, default=self._auth_method
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(
                                value=AUTH_METHOD_COOKIES,
                                label="Refresh via Browser Session Cookies / Copy as cURL",
                            ),
                            selector.SelectOptionDict(
                                value=AUTH_METHOD_CREDENTIALS,
                                label="Re-login via Username & Password (+ Email/SMS OTP)",
                            ),
                        ],
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="reauth_confirm", data_schema=schema)

    async def _async_complete_reauth(self) -> FlowResult:
        assert self._reauth_entry is not None
        cookies = self._client.export_cookies() if self._client else {}
        await self._async_close_client()

        new_data = dict(self._reauth_entry.data)
        new_data[CONF_AUTH_METHOD] = self._auth_method
        new_data[CONF_COOKIES] = cookies
        new_data[CONF_USER_AGENT] = self._user_agent
        if self._auth_method == AUTH_METHOD_CREDENTIALS and self._username and self._password:
            new_data[CONF_USERNAME] = self._username
            new_data[CONF_PASSWORD] = self._password
        elif self._auth_method == AUTH_METHOD_COOKIES:
            new_data.pop(CONF_USERNAME, None)
            new_data.pop(CONF_PASSWORD, None)

        self.hass.config_entries.async_update_entry(self._reauth_entry, data=new_data)
        if not self._reauth_entry.update_listeners:
            self.hass.config_entries.async_schedule_reload(self._reauth_entry.entry_id)
        return self.async_abort(
            reason="reconfigure_successful" if self._is_reconfigure else "reauth_successful",
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return VeoliaUSOptionsFlow()


class VeoliaUSOptionsFlow(config_entries.OptionsFlow):
    """Handle options for Veolia Water US."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current_unit = self.config_entry.options.get(
            CONF_UNIT, self.config_entry.data.get(CONF_UNIT, DEFAULT_UNIT)
        )
        current_interval = int(
            self.config_entry.options.get(
                CONF_SCAN_INTERVAL_HOURS,
                self.config_entry.data.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS),
            )
        )
        current_keepalive = int(
            self.config_entry.options.get(
                CONF_KEEPALIVE_MINUTES,
                self.config_entry.data.get(CONF_KEEPALIVE_MINUTES, DEFAULT_KEEPALIVE_MINUTES),
            )
        )
        current_backfill = int(
            self.config_entry.options.get(
                CONF_BACKFILL_DAYS,
                self.config_entry.data.get(CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS),
            )
        )
        current_cost = bool(
            self.config_entry.options.get(
                CONF_IMPORT_COST_STATS,
                self.config_entry.data.get(CONF_IMPORT_COST_STATS, False),
            )
        )
        current_leak_hours = int(
            self.config_entry.options.get(
                CONF_LEAK_CONTINUOUS_HOURS,
                self.config_entry.data.get(
                    CONF_LEAK_CONTINUOUS_HOURS, DEFAULT_LEAK_CONTINUOUS_HOURS
                ),
            )
        )
        current_spike_pct = int(
            self.config_entry.options.get(
                CONF_HIGH_USAGE_THRESHOLD_PCT,
                self.config_entry.data.get(
                    CONF_HIGH_USAGE_THRESHOLD_PCT, DEFAULT_HIGH_USAGE_THRESHOLD_PCT
                ),
            )
        )
        current_stale_hours = int(
            self.config_entry.options.get(
                CONF_STALE_READING_HOURS,
                self.config_entry.data.get(
                    CONF_STALE_READING_HOURS, DEFAULT_STALE_READING_HOURS
                ),
            )
        )
        current_exclusions = list(
            self.config_entry.options.get(
                CONF_EXCLUSION_ENTITIES,
                self.config_entry.data.get(CONF_EXCLUSION_ENTITIES, []),
            )
        )
        current_browser_sync_only = bool(
            self.config_entry.options.get(
                CONF_BROWSER_SYNC_ONLY,
                self.config_entry.data.get(CONF_BROWSER_SYNC_ONLY, False),
            )
        )

        schema = vol.Schema(
            {
                vol.Required(CONF_UNIT, default=current_unit): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=UNIT_GAL, label="Gallons (gal)"),
                            selector.SelectOptionDict(value=UNIT_CCF, label="CCF (100 cubic feet)"),
                        ],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_BROWSER_SYNC_ONLY, default=current_browser_sync_only
                ): bool,
                vol.Required(CONF_SCAN_INTERVAL_HOURS, default=current_interval): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=24)
                ),
                vol.Required(CONF_KEEPALIVE_MINUTES, default=current_keepalive): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=MAX_KEEPALIVE_MINUTES)
                ),
                vol.Required(CONF_BACKFILL_DAYS, default=current_backfill): vol.All(
                    vol.Coerce(int), vol.Range(min=7, max=MAX_BACKFILL_DAYS)
                ),
                vol.Required(CONF_IMPORT_COST_STATS, default=current_cost): bool,
                vol.Required(CONF_LEAK_CONTINUOUS_HOURS, default=current_leak_hours): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=MAX_LEAK_CONTINUOUS_HOURS)
                ),
                vol.Required(CONF_HIGH_USAGE_THRESHOLD_PCT, default=current_spike_pct): vol.All(
                    vol.Coerce(int), vol.Range(min=10, max=MAX_HIGH_USAGE_THRESHOLD_PCT)
                ),
                vol.Required(CONF_STALE_READING_HOURS, default=current_stale_hours): vol.All(
                    vol.Coerce(int), vol.Range(min=24, max=MAX_STALE_READING_HOURS)
                ),
                vol.Optional(
                    CONF_EXCLUSION_ENTITIES, default=current_exclusions
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        multiple=True,
                        domain=["sensor", "binary_sensor", "switch", "valve", "input_boolean"],
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
