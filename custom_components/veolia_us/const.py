"""Constants for the Veolia Water US (MyWater) integration."""
from __future__ import annotations

from datetime import timedelta

DOMAIN = "veolia_us"
STATS_SOURCE = DOMAIN

BASE_URL = "https://mywater.veolia.us"
LOGIN_URL = f"{BASE_URL}/user/login"
ACCOUNT_SUMMARY_URL = f"{BASE_URL}/account-summary"
ACCOUNT_SUMMARY_BY_ID_URL = f"{BASE_URL}/account-summary/{{account_id}}"
WATER_USAGE_URL = f"{BASE_URL}/water-usage/{{account_id}}"
BILL_DETAIL_URL = f"{BASE_URL}/account/{{account_id}}/bill/{{bill_id}}"
UNREAD_MESSAGES_URL = f"{BASE_URL}/message-center/unread-count"
SESSION_TOKEN_URL = f"{BASE_URL}/session/token"
AUTOLOGOUT_SET_LAST_URL = f"{BASE_URL}/autologout_ajax_set_last"
MY_PROFILE_URL = f"{BASE_URL}/user-myprofile"
CSV_USAGE_URL = (
    f"{BASE_URL}/cp-vna-suez-water-usage/csv/"
    "{account_id}/{start}/{end}/{period}/{unit}"
)
AJAX_USAGE_URL = (
    f"{BASE_URL}/cp-vna-suez-water-usage/data/"
    "{account_id}/{start}/{end}/{period}/{show_group}?_wrapper_format=drupal_ajax"
)

# Conversion factor verified on mywater.veolia.us (1 CCF = 100 cubic feet = 748 gallons)
GALLONS_PER_CCF = 748.0

# Config entry keys
CONF_AUTH_METHOD = "auth_method"
AUTH_METHOD_COOKIES = "cookies"
AUTH_METHOD_CREDENTIALS = "credentials"

CONF_COOKIES = "cookies"
CONF_USER_AGENT = "user_agent"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_ACCOUNT_ID = "account_id"
CONF_ACCOUNT_LABEL = "account_label"
CONF_UNIT = "unit"
CONF_BACKFILL_DAYS = "backfill_days"
CONF_SCAN_INTERVAL_HOURS = "scan_interval_hours"
CONF_KEEPALIVE_MINUTES = "keepalive_minutes"
CONF_IMPORT_COST_STATS = "import_cost_stats"
CONF_LEAK_CONTINUOUS_HOURS = "leak_continuous_hours"
CONF_HIGH_USAGE_THRESHOLD_PCT = "high_usage_threshold_pct"
CONF_STALE_READING_HOURS = "stale_reading_hours"
CONF_EXCLUSION_ENTITIES = "exclusion_entities"
CONF_BROWSER_SYNC_ONLY = "browser_sync_only"

# Unit choices
UNIT_GAL = "GAL"
UNIT_CCF = "CCF"

# Defaults
DEFAULT_UNIT = UNIT_GAL
DEFAULT_BACKFILL_DAYS = 90
MAX_BACKFILL_DAYS = 365
HOURLY_CHUNK_DAYS = 29  # Inclusive end-date means 29 days delta = 30 calendar days
ROLLING_REWRITE_HOURS = 72  # Re-fetch last 72h to finalize PARTIAL / lagged AMI rows
DEFAULT_SCAN_INTERVAL_HOURS = 6
DEFAULT_SCAN_INTERVAL = timedelta(hours=DEFAULT_SCAN_INTERVAL_HOURS)
DEFAULT_KEEPALIVE_MINUTES = 15
MAX_KEEPALIVE_MINUTES = 120
DEFAULT_LEAK_CONTINUOUS_HOURS = 24
MAX_LEAK_CONTINUOUS_HOURS = 72
DEFAULT_LEAK_ELEVATED_PCT = 30.0
DEFAULT_LEAK_ELEVATED_DAYS = 3
DEFAULT_HIGH_USAGE_THRESHOLD_PCT = 50
MAX_HIGH_USAGE_THRESHOLD_PCT = 500
DEFAULT_STALE_READING_HOURS = 48
MAX_STALE_READING_HOURS = 168
MIN_BASELINE_DAYS = 14
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# CSV / portal data quality flags
FLAG_OK = "OK"
FLAG_PARTIAL = "PARTIAL"
FLAG_NO_DATA = "NO DATA"

# Session status values
SESSION_CONNECTED = "connected"
SESSION_EXPIRED = "expired"
SESSION_CLOUDFLARE = "cloudflare_blocked"

# Platforms
PLATFORMS = ["sensor", "binary_sensor", "button"]
