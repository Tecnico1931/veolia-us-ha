"""Stdlib-only HTML, CSV, form, and cookie parsers for mywater.veolia.us."""
from __future__ import annotations

import csv
import io
import json
import re
import shlex
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo

from .const import FLAG_NO_DATA, GALLONS_PER_CCF
from .models import (
    AccountOption,
    AccountSummary,
    BillBreakdown,
    DailyUsagePoint,
    HourlyUsagePoint,
    MeterSummary,
)

# ---------------------------------------------------------------------------
# Lightweight DOM tree built with Python's stdlib HTMLParser (zero pip deps)
# ---------------------------------------------------------------------------

VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


@dataclass
class HtmlNode:
    """Minimal DOM node supporting CSS-like lookup helpers."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[HtmlNode] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)
    parent: HtmlNode | None = field(default=None, repr=False)

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    @property
    def id(self) -> str:
        return self.attrs.get("id", "")

    def get_text(self, separator: str = " ") -> str:
        return re.sub(r"\s+", " ", separator.join(self._ordered_text())).strip()

    ordered_items: list[HtmlNode | str] = field(default_factory=list, repr=False)

    def _ordered_text(self) -> list[str]:
        out: list[str] = []
        for item in self.ordered_items:
            if isinstance(item, str):
                s = item.strip()
                if s:
                    out.append(s)
            else:
                out.extend(item._ordered_text())
        return out

    def iter_descendants(self) -> list[HtmlNode]:
        result: list[HtmlNode] = []
        stack = list(reversed(self.children))
        while stack:
            node = stack.pop()
            result.append(node)
            if node.children:
                stack.extend(reversed(node.children))
        return result

    def find_by_id(self, element_id: str) -> HtmlNode | None:
        if self.id == element_id:
            return self
        for node in self.iter_descendants():
            if node.id == element_id:
                return node
        return None

    def find_all(
        self,
        tag: str | None = None,
        *,
        class_name: str | None = None,
        classes: tuple[str, ...] = (),
        attr: tuple[str, str] | None = None,
    ) -> list[HtmlNode]:
        matches: list[HtmlNode] = []
        for node in self.iter_descendants():
            if tag is not None and node.tag != tag:
                continue
            if class_name is not None and class_name not in node.classes:
                continue
            if classes and not all(c in node.classes for c in classes):
                continue
            if attr is not None and node.attrs.get(attr[0]) != attr[1]:
                continue
            matches.append(node)
        return matches

    def find_first(
        self,
        tag: str | None = None,
        *,
        class_name: str | None = None,
        classes: tuple[str, ...] = (),
        attr: tuple[str, str] | None = None,
    ) -> HtmlNode | None:
        matches = self.find_all(tag, class_name=class_name, classes=classes, attr=attr)
        return matches[0] if matches else None


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = HtmlNode(tag="document")
        self._current = self.root
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = HtmlNode(tag=tag_l, attrs=attr_map, parent=self._current)
        self._current.children.append(node)
        self._current.ordered_items.append(node)
        if tag_l not in VOID_TAGS:
            self._current = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if self._skip_depth > 0 or tag_l in ("script", "style"):
            return
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = HtmlNode(tag=tag_l, attrs=attr_map, parent=self._current)
        self._current.children.append(node)
        self._current.ordered_items.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in ("script", "style"):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0 or tag_l in VOID_TAGS:
            return
        cursor: HtmlNode | None = self._current
        while cursor is not None and cursor is not self.root:
            if cursor.tag == tag_l:
                self._current = cursor.parent or self.root
                return
            cursor = cursor.parent

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if data:
            self._current.text_parts.append(data)
            self._current.ordered_items.append(data)


_BIG_PIPE_SCRIPT_RE = re.compile(
    r"<script\b(?P<attrs>[^>]*)>(?P<body>.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)


def extract_big_pipe_fragments_and_settings(html: str) -> tuple[list[str], dict[str, Any]]:
    """Extract HTML fragments from Drupal 11 BigPipe scripts and merged drupalSettings.

    Drupal 11 streams uncached blocks inside:
      <script type="application/vnd.drupal-ajax" data-big-pipe-replacement-for-placeholder-with-id="...">
        [{"command": "insert", "method": "replaceWith", "data": "<div ...>...</div>"}]
      </script>
    and embeds initial settings in:
      <script type="application/json" data-drupal-selector="drupal-settings-json">{...}</script>
    """
    fragments: list[str] = []
    merged_settings: dict[str, Any] = {}

    for match in _BIG_PIPE_SCRIPT_RE.finditer(html):
        attrs = match.group("attrs").lower()
        body = match.group("body").strip()
        if not body:
            continue

        is_big_pipe = (
            "application/vnd.drupal-ajax" in attrs
            or "data-big-pipe-replacement" in attrs
        )
        is_drupal_settings = "drupal-settings-json" in attrs

        if is_big_pipe:
            try:
                commands = json.loads(body)
            except json.JSONDecodeError:
                continue
            if isinstance(commands, list):
                for cmd in commands:
                    if not isinstance(cmd, dict):
                        continue
                    c_type = str(cmd.get("command", "")).lower()
                    data = cmd.get("data")
                    if c_type in ("insert", "replace", "html", "append", "prepend") and isinstance(data, str):
                        fragments.append(data)
                    elif c_type == "settings" and isinstance(cmd.get("settings"), dict):
                        _deep_merge_dict(merged_settings, cmd["settings"])
        elif is_drupal_settings:
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                _deep_merge_dict(merged_settings, parsed)

    return fragments, merged_settings


def _deep_merge_dict(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    for key, val in incoming.items():
        if isinstance(val, dict) and isinstance(target.get(key), dict):
            _deep_merge_dict(target[key], val)
        else:
            target[key] = val


def hydrate_drupal_big_pipe(html: str) -> str:
    """Append Drupal BigPipe HTML replacement fragments so stdlib HTMLParser sees them."""
    fragments, _ = extract_big_pipe_fragments_and_settings(html)
    if not fragments:
        return html
    return html + "\n" + "\n".join(fragments)


def parse_html(html: str) -> HtmlNode:
    """Parse an HTML document (including any Drupal BigPipe fragments) into HtmlNode."""
    hydrated = hydrate_drupal_big_pipe(html)
    builder = _TreeBuilder()
    builder.feed(hydrated)
    builder.close()
    return builder.root


# ---------------------------------------------------------------------------
# Cookie & cURL extraction helper (for easy HA Config Flow onboarding)
# ---------------------------------------------------------------------------


def parse_cookie_input(raw_input: str) -> tuple[dict[str, str], str | None]:
    """Parse cookies (and optional User-Agent) from raw header, cookie string, JSON, or cURL.

    Accepts:
      - Full Chrome/Safari/Firefox "Copy as cURL" command
      - Raw `Cookie: name=value; ...` header line
      - Bare `name=value; name2=value2` cookie string
      - JSON object `{"name": "value"}`
    """
    text = raw_input.strip()
    if not text:
        return {}, None

    user_agent: str | None = None

    # 1. JSON dict input
    if text.startswith("{"):
        try:
            loaded = json.loads(text)
            if isinstance(loaded, dict):
                cookies = {
                    str(k).strip(): str(v).strip()
                    for k, v in loaded.items()
                    if str(k).strip()
                }
                return cookies, None
        except json.JSONDecodeError:
            pass

    # 2. "Copy as cURL" input
    if re.match(r"^curl(\.exe)?\s+", text, re.IGNORECASE):
        # Join backslash-escaped line continuations (bash/zsh) or ^ (cmd)
        normalized = re.sub(r"\\\r?\n", " ", text)
        normalized = re.sub(r"\^\r?\n", " ", normalized)
        try:
            tokens = shlex.split(normalized)
        except ValueError:
            tokens = normalized.split()

        cookie_parts: list[str] = []
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if tok in ("-b", "--cookie") and idx + 1 < len(tokens):
                cookie_parts.append(tokens[idx + 1])
                idx += 2
                continue
            if tok in ("-H", "--header") and idx + 1 < len(tokens):
                hdr = tokens[idx + 1]
                if ":" in hdr:
                    h_name, h_val = hdr.split(":", 1)
                    h_lower = h_name.strip().lower()
                    if h_lower == "cookie":
                        cookie_parts.append(h_val.strip())
                    elif h_lower == "user-agent":
                        user_agent = h_val.strip()
                idx += 2
                continue
            if tok in ("-A", "--user-agent") and idx + 1 < len(tokens):
                user_agent = tokens[idx + 1].strip()
                idx += 2
                continue
            idx += 1

        cookie_str = "; ".join(p.strip().strip(";") for p in cookie_parts if p.strip())
        if cookie_str:
            return _split_cookie_header(cookie_str), user_agent
        # Fallback if user prefixed a bare cookie string with "curl "
        bare = re.sub(r"^curl(\.exe)?\s+", "", text, flags=re.IGNORECASE).strip()
        if "=" in bare and not bare.startswith(("http://", "https://", "-")):
            return _split_cookie_header(bare), user_agent
        return {}, user_agent

    # 3. Header line or bare cookie string (strip optional "Cookie:" prefix)
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    return _split_cookie_header(text), user_agent


_RESERVED_COOKIE_ATTRS = frozenset(
    {"path", "domain", "expires", "max-age", "samesite", "priority", "secure", "httponly"}
)


def _split_cookie_header(cookie_header: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for pair in cookie_header.split(";"):
        pair = pair.strip()
        if not pair or "=" not in pair:
            continue
        name, value = pair.split("=", 1)
        name = name.strip()
        if name and name.lower() not in _RESERVED_COOKIE_ATTRS:
            cookies[name] = value.strip()
    return cookies


# ---------------------------------------------------------------------------
# Cloudflare, Drupal Auth & Email/SMS OTP form inspection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FormField:
    name: str
    field_type: str
    value: str
    label: str = ""
    checked: bool = False
    options: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedForm:
    action: str
    method: str
    form_id: str
    fields: list[FormField]

    def hidden_values(self) -> dict[str, str]:
        return {f.name: f.value for f in self.fields if f.field_type == "hidden" and f.name}

    def field_names(self) -> set[str]:
        return {f.name for f in self.fields if f.name}


def is_cloudflare_challenge(html: str, status_code: int = 200, headers: dict[str, str] | None = None) -> bool:
    """Detect Cloudflare managed challenge / bot verification pages."""
    if headers:
        lower_headers = {k.lower(): v for k, v in headers.items()}
        if lower_headers.get("cf-mitigated", "").lower() == "challenge":
            return True
    lower_html = html.lower()
    markers = (
        "/cdn-cgi/challenge-platform/",
        "performing security verification",
        "<title>just a moment...</title>",
        "cf-browser-verification",
        "challenges.cloudflare.com/turnstile",
    )
    if any(m in lower_html for m in markers):
        return True
    if status_code == 403 and "cloudflare" in lower_html and "ray id" in lower_html:
        return True
    return False


def is_authenticated_page(html: str, url: str = "") -> bool:
    """Return True if the response represents an authenticated MyWater portal page."""
    lower_html = html.lower()
    if "/user/login" in url.lower() and "block-cp-veolia-legacy-youraccounts" not in lower_html:
        return False
    return any(
        marker in lower_html
        for marker in (
            "block-cp-veolia-legacy-youraccounts",
            "block-cp-veolia-legacy-useraccountssummary",
            "block-cp-veolia-legacy-waterusagechartblock",
            "/user/logout",
        )
    )


def parse_html_forms(html: str) -> list[ParsedForm]:
    """Extract forms, inputs, selects, buttons, and associated labels from HTML."""
    doc = parse_html(html)
    labels_by_for: dict[str, str] = {}
    for lbl in doc.find_all("label"):
        target = lbl.attrs.get("for", "")
        if target:
            labels_by_for[target] = lbl.get_text()

    forms: list[ParsedForm] = []
    for form_node in doc.find_all("form"):
        fields: list[FormField] = []
        for node in form_node.iter_descendants():
            if node.tag == "input":
                name = node.attrs.get("name", "")
                ftype = node.attrs.get("type", "text").lower()
                value = node.attrs.get("value", "")
                el_id = node.attrs.get("id", "")
                label = labels_by_for.get(el_id, node.attrs.get("placeholder", ""))
                checked = "checked" in node.attrs
                fields.append(
                    FormField(
                        name=name,
                        field_type=ftype,
                        value=value,
                        label=label,
                        checked=checked,
                    )
                )
            elif node.tag == "select":
                name = node.attrs.get("name", "")
                el_id = node.attrs.get("id", "")
                label = labels_by_for.get(el_id, "")
                options: list[tuple[str, str]] = []
                for opt in node.find_all("option"):
                    options.append((opt.attrs.get("value", ""), opt.get_text()))
                fields.append(
                    FormField(
                        name=name,
                        field_type="select",
                        value=options[0][0] if options else "",
                        label=label,
                        options=options,
                    )
                )
            elif node.tag == "button":
                name = node.attrs.get("name", "")
                btype = node.attrs.get("type", "submit").lower()
                value = node.attrs.get("value", "") or node.get_text()
                fields.append(
                    FormField(
                        name=name,
                        field_type=f"button:{btype}",
                        value=value,
                        label=node.get_text(),
                    )
                )
        forms.append(
            ParsedForm(
                action=form_node.attrs.get("action", ""),
                method=form_node.attrs.get("method", "post").upper(),
                form_id=form_node.attrs.get("id", ""),
                fields=fields,
            )
        )
    return forms


def find_login_form(html: str) -> ParsedForm | None:
    """Locate the Drupal user login form containing username + password fields."""
    for form in parse_html_forms(html):
        names = form.field_names()
        has_pass = any(f.field_type == "password" for f in form.fields)
        if has_pass and ("name" in names or "username" in names or "mail" in names):
            return form
    return None


@dataclass(frozen=True)
class OtpChallenge:
    """Represents an Email/SMS OTP step returned after username/password login."""

    kind: str  # "channel_select" | "code_entry"
    form: ParsedForm
    prompt_text: str
    code_field_name: str | None = None
    channel_field_name: str | None = None
    channel_options: list[tuple[str, str]] = field(default_factory=list)
    remember_field_name: str | None = None
    submit_name: str | None = None
    submit_value: str | None = None


def detect_otp_challenge(html: str) -> OtpChallenge | None:
    """Detect whether an HTML page is an Email/SMS OTP delivery-choice or code-entry step."""
    doc = parse_html(html)
    body_text = doc.get_text()
    lower_body = body_text.lower()
    otp_keywords = (
        "verification code",
        "one-time",
        "one time",
        "passcode",
        "security code",
        "otp",
        "two-factor",
        "2fa",
        "multi-factor",
        "authenticate",
        "verify your identity",
        "sent a code",
        "send code",
        "text message",
        "sms",
    )
    if not any(k in lower_body for k in otp_keywords):
        return None

    forms = parse_html_forms(html)
    for form in forms:
        # Skip search/login forms
        if any(f.field_type == "password" for f in form.fields):
            continue

        remember_field: str | None = None
        for f in form.fields:
            if f.field_type == "checkbox" and any(
                k in (f.name + " " + f.label).lower()
                for k in ("remember", "trust", "skip", "device")
            ):
                remember_field = f.name
                break

        submit_field = next(
            (
                f
                for f in form.fields
                if f.field_type in ("submit", "button:submit")
                and not any(k in (f.label + " " + f.value).lower() for k in ("resend", "cancel", "back"))
            ),
            None,
        )

        # Case A: Text/number/tel input for OTP code
        code_input = next(
            (
                f
                for f in form.fields
                if f.field_type in ("text", "tel", "number")
                and f.name
                and not any(k in f.name.lower() for k in ("search", "keys"))
            ),
            None,
        )
        if code_input is not None:
            return OtpChallenge(
                kind="code_entry",
                form=form,
                prompt_text=_extract_otp_prompt(doc),
                code_field_name=code_input.name,
                remember_field_name=remember_field,
                submit_name=submit_field.name if submit_field else None,
                submit_value=submit_field.value if submit_field else None,
            )

        # Case B: Radio buttons or select for Email vs SMS delivery channel
        radios = [f for f in form.fields if f.field_type == "radio" and f.name]
        if radios:
            channel_field = radios[0].name
            options = [
                (r.value, r.label or r.value)
                for r in radios
                if r.name == channel_field
            ]
            return OtpChallenge(
                kind="channel_select",
                form=form,
                prompt_text=_extract_otp_prompt(doc),
                channel_field_name=channel_field,
                channel_options=options,
                remember_field_name=remember_field,
                submit_name=submit_field.name if submit_field else None,
                submit_value=submit_field.value if submit_field else None,
            )

        selects = [f for f in form.fields if f.field_type == "select" and f.name and f.options]
        if selects:
            sel = selects[0]
            return OtpChallenge(
                kind="channel_select",
                form=form,
                prompt_text=_extract_otp_prompt(doc),
                channel_field_name=sel.name,
                channel_options=sel.options,
                remember_field_name=remember_field,
                submit_name=submit_field.name if submit_field else None,
                submit_value=submit_field.value if submit_field else None,
            )

    return None


def _extract_otp_prompt(doc: HtmlNode) -> str:
    for cls in ("messages", "description", "form-item--description", "otp-message"):
        node = doc.find_first(class_name=cls)
        if node:
            txt = node.get_text()
            if txt:
                return txt[:240]
    return "Enter the verification code sent to your email or SMS."


# ---------------------------------------------------------------------------
# Portal Data Parsers (Account Summary, Multi-Account, Bill Detail)
# ---------------------------------------------------------------------------


def _parse_money(text: str | None) -> float | None:
    if not text:
        return None
    match = re.search(r"(-?)\s*\$?\s*([\d,]+(?:\.\d+)?)", text)
    if not match:
        return None
    sign = -1.0 if match.group(1) == "-" else 1.0
    try:
        return round(sign * float(match.group(2).replace(",", "")), 2)
    except ValueError:
        return None


def _parse_float(text: str | None) -> float | None:
    if not text:
        return None
    match = re.search(r"-?[\d,]+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _parse_date(text: str | None) -> date | None:
    if not text:
        return None
    cleaned = text.strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _parse_date_range(text: str | None) -> tuple[date | None, date | None]:
    if not text or "-" not in text:
        return None, None
    parts = [p.strip() for p in text.split("-", 1)]
    return _parse_date(parts[0]), _parse_date(parts[1])


def _extract_account_id_from_text(display_number: str | None) -> str | None:
    if not display_number:
        return None
    match = re.search(r"(\d{10,16})", display_number)
    if not match:
        return None
    digits = match.group(1)
    # Display account number has a "1000" prefix before the 10-digit portal accountId
    if len(digits) == 14 and digits.startswith("1000"):
        return digits[4:]
    return digits


def parse_account_options(html: str) -> list[AccountOption]:
    """Discover one or more water accounts visible on /account-summary."""
    doc = parse_html(html)
    seen: dict[str, AccountOption] = {}

    # 1. Check for account switcher <select> (rendered when >1 accounts exist)
    for sel in doc.find_all("select"):
        sel_id = sel.id.lower()
        sel_name = sel.attrs.get("name", "").lower()
        sel_cls = " ".join(sel.classes).lower()
        if any(k in (sel_id + sel_name + sel_cls) for k in ("account", "acct")):
            for opt in sel.find_all("option"):
                val = opt.attrs.get("value", "").strip()
                label = opt.get_text()
                m = re.search(r"(\d{8,14})", val)
                if not m:
                    continue
                acct_id = _extract_account_id_from_text(m.group(1)) or m.group(1)
                seen[acct_id] = AccountOption(
                    account_id=acct_id,
                    display_number=f"1000{acct_id}" if len(acct_id) == 10 else acct_id,
                    label=label,
                )

    # 2. Extract from account-scoped links (/water-usage/{id}, /account-summary/{id}, /account/{id}/bill/...)
    for link in doc.find_all("a"):
        href = link.attrs.get("href", "")
        m = re.search(r"/(?:water-usage|account-summary|bill-payments-history|account)/(\d{8,14})(?:/|$|\?)", href)
        if m:
            acct_id = m.group(1)
            if acct_id not in seen:
                seen[acct_id] = AccountOption(
                    account_id=acct_id,
                    display_number=f"1000{acct_id}" if len(acct_id) == 10 else acct_id,
                )

    # 3. Enrich with active account header block
    acct_block = doc.find_by_id("block-cp-veolia-legacy-youraccounts")
    if acct_block:
        acc_num_node = acct_block.find_first(class_name="acc-number")
        nick_node = acct_block.find_first("p", classes=("text", "data-nickname"))
        display_num = None
        if acc_num_node:
            m = re.search(r"(\d{10,16})", acc_num_node.get_text())
            if m:
                display_num = m.group(1)
        acct_id = _extract_account_id_from_text(display_num)
        label = nick_node.get_text() if nick_node else ""
        if acct_id:
            seen[acct_id] = AccountOption(
                account_id=acct_id,
                display_number=display_num or f"1000{acct_id}",
                label=label or seen.get(acct_id, AccountOption(acct_id, "")).label,
            )

    return list(seen.values())


def parse_water_summary_table(doc: HtmlNode) -> MeterSummary:
    """Parse table.water-summary-table (shared by /account-summary and /account/{id}/bill/{billId})."""
    table = doc.find_first("table", class_name="water-summary-table")
    if not table:
        return MeterSummary()

    tbody = table.find_first("tbody") or table
    row = tbody.find_first("tr")
    if not row:
        return MeterSummary()

    meter_number: str | None = None
    current_reading: float | None = None
    previous_reading: float | None = None
    total_ccf: float | None = None
    total_gal: float | None = None
    read_type: str | None = None

    for td in row.find_all("td"):
        td_label = td.attrs.get("td-label", "").strip().lower()
        if td_label == "meter number":
            meter_number = td.get_text() or None
        elif td_label == "meter reading":
            cur_node = td.find_first("span", class_name="current_meter_read")
            prev_node = td.find_first("span", class_name="previous_meter_read")
            current_reading = _parse_float(cur_node.get_text() if cur_node else td.get_text())
            if prev_node:
                previous_reading = _parse_float(prev_node.get_text())
        elif td_label == "total usage":
            usage_txt = td.get_text()
            ccf_m = re.search(r"([\d,]+(?:\.\d+)?)\s*CCF", usage_txt, re.IGNORECASE)
            gal_m = re.search(r"([\d,]+(?:\.\d+)?)\s*gal", usage_txt, re.IGNORECASE)
            if ccf_m:
                total_ccf = float(ccf_m.group(1).replace(",", ""))
            if gal_m:
                total_gal = float(gal_m.group(1).replace(",", ""))
            if total_ccf is not None and total_gal is None:
                total_gal = round(total_ccf * GALLONS_PER_CCF, 2)
        elif td_label == "read type":
            read_type = td.get_text() or None

    return MeterSummary(
        meter_number=meter_number,
        current_reading=current_reading,
        previous_reading=previous_reading,
        total_usage_ccf=total_ccf,
        total_usage_gallons=total_gal,
        read_type=read_type,
    )


def parse_account_summary(html: str, fallback_account_id: str | None = None) -> AccountSummary:
    """Parse /account-summary HTML (including Drupal BigPipe blocks) into an AccountSummary."""
    _, drupal_settings = extract_big_pipe_fragments_and_settings(html)
    doc = parse_html(html)

    # Account header block
    display_account_number: str | None = None
    account_label: str | None = None
    account_id: str | None = None

    acct_block = doc.find_by_id("block-cp-veolia-legacy-youraccounts") or doc
    nick_node = acct_block.find_first("p", classes=("text", "data-nickname"))
    if nick_node:
        account_label = nick_node.get_text() or None
    acc_num_node = acct_block.find_first(class_name="acc-number")
    if acc_num_node:
        m = re.search(r"(\d{10,16})", acc_num_node.get_text())
        if m:
            display_account_number = m.group(1)
            account_id = _extract_account_id_from_text(display_account_number)

    # Water usage card (#block-cp-veolia-legacy-waterusagechartblock or drupalSettings)
    current_bill_gallons: float | None = None
    wu_block = doc.find_by_id("block-cp-veolia-legacy-waterusagechartblock") or doc
    total_gal_node = wu_block.find_by_id("total_gallons")
    if total_gal_node:
        current_bill_gallons = _parse_float(total_gal_node.get_text())
    if current_bill_gallons is None:
        wu_settings = drupal_settings.get("waterUsage")
        if isinstance(wu_settings, dict):
            raw_total = wu_settings.get("totalGallons") or wu_settings.get("totalGallonsForAllMeters")
            if raw_total is not None:
                try:
                    current_bill_gallons = float(raw_total)
                except (ValueError, TypeError):
                    pass
            if not account_id and wu_settings.get("accountId"):
                account_id = str(wu_settings["accountId"]).strip()
    if not account_id:
        for link in wu_block.find_all("a"):
            m = re.search(r"/water-usage/(\d{8,14})", link.attrs.get("href", ""))
            if m:
                account_id = m.group(1)
                break

    # Billing summary card (#block-cp-veolia-legacy-useraccountssummary, fallback to full doc)
    balance_due: float | None = None
    due_date: date | None = None
    due_date_raw: str | None = None
    bill_date: date | None = None
    service_start: date | None = None
    service_end: date | None = None
    last_payment_amount: float | None = None
    last_payment_date: date | None = None
    latest_bill_id: str | None = None

    summary_block = doc.find_by_id("block-cp-veolia-legacy-useraccountssummary") or doc
    bal_node = summary_block.find_first(class_name="due-balance")
    if bal_node:
        balance_due = _parse_money(bal_node.get_text())

    due_node = summary_block.find_first(class_name="due-date-data")
    if due_node:
        due_date_raw = due_node.get_text() or None
        due_date = _parse_date(due_date_raw)

    total_bal_due = summary_block.find_first(class_name="total-bal-due")
    if total_bal_due:
        bt = total_bal_due.find_first(class_name="bill-text")
        if bt:
            bill_date = _parse_date(bt.get_text())

    svc_dates = summary_block.find_first(class_name="service-dates")
    if svc_dates:
        bt = svc_dates.find_first(class_name="bill-text")
        if bt:
            service_start, service_end = _parse_date_range(bt.get_text())

    prev_bal = summary_block.find_first(class_name="prev-bal")
    if prev_bal:
        bt = prev_bal.find_first(class_name="bill-text")
        if bt:
            lp_text = bt.get_text()
            last_payment_amount = _parse_money(lp_text)
            date_m = re.search(r"\(([^)]+)\)", lp_text)
            if date_m:
                last_payment_date = _parse_date(date_m.group(1))

    # Latest bill detail link: /account/{accountId}/bill/{billId}
    for link in summary_block.find_all("a"):
        href = link.attrs.get("href", "")
        m = re.search(r"/account/(\d{8,14})/bill/([^/?#]+)", href)
        if m:
            if not account_id:
                account_id = m.group(1)
            latest_bill_id = m.group(2)
            break
        pdf_m = re.search(r"/download-bill-pdf/([^/?#]+)/(\d{8,14})", href)
        if pdf_m and not latest_bill_id:
            latest_bill_id = pdf_m.group(1)
            if not account_id:
                account_id = pdf_m.group(2)

    if not account_id:
        options = parse_account_options(html)
        if options:
            account_id = options[0].account_id
    if not account_id:
        account_id = fallback_account_id or ""

    meter = parse_water_summary_table(doc)

    # Extract Drupal autologout timeout (ms -> seconds) if exposed in drupalSettings
    autologout_timeout_seconds: int | None = None
    autologout_cfg = drupal_settings.get("autologout")
    if isinstance(autologout_cfg, dict) and autologout_cfg.get("timeout") is not None:
        try:
            raw_timeout = float(autologout_cfg["timeout"])
            # drupal/autologout reports timeout in milliseconds (e.g. 900000 = 15m)
            autologout_timeout_seconds = (
                int(raw_timeout // 1000) if raw_timeout > 10000 else int(raw_timeout)
            )
        except (ValueError, TypeError):
            pass

    return AccountSummary(
        account_id=account_id,
        display_account_number=display_account_number,
        account_label=account_label,
        balance_due=balance_due,
        due_date=due_date,
        due_date_raw=due_date_raw,
        bill_date=bill_date,
        service_start=service_start,
        service_end=service_end,
        last_payment_amount=last_payment_amount,
        last_payment_date=last_payment_date,
        current_bill_gallons=current_bill_gallons,
        latest_bill_id=latest_bill_id,
        autologout_timeout_seconds=autologout_timeout_seconds,
        meter=meter,
    )


def parse_bill_detail(html: str, bill_id: str) -> BillBreakdown:
    """Parse /account/{accountId}/bill/{billId} HTML into a BillBreakdown."""
    doc = parse_html(html)

    bill_amount: float | None = None
    due_status: str | None = None
    bill_date: date | None = None
    service_start: date | None = None
    service_end: date | None = None

    summary = doc.find_first(class_name="bill-detail-summary") or doc
    bal_node = summary.find_first(class_name="due-balance")
    if bal_node:
        bill_amount = _parse_money(bal_node.get_text())
    due_node = summary.find_first(class_name="due-date-data")
    if due_node:
        due_status = due_node.get_text() or None

    tbd = doc.find_first(class_name="total-bal-due")
    if tbd:
        bt = tbd.find_first(class_name="bill-text")
        if bt:
            bill_date = _parse_date(bt.get_text())
    sd = doc.find_first(class_name="service-dates")
    if sd:
        bt = sd.find_first(class_name="bill-text")
        if bt:
            service_start, service_end = _parse_date_range(bt.get_text())

    consumption_charge: float | None = None
    base_charge: float | None = None
    fee_surcharge_tax: float | None = None

    u_block = doc.find_by_id("block-cp-veolia-legacy-understandingyourbill") or doc
    for item in u_block.find_all(class_name="service-consumption-list-item"):
        h3 = item.find_first("h3")
        if not h3:
            continue
        heading = h3.get_text()
        amount = _parse_money(heading)
        low = heading.lower()
        if "consumption" in low:
            consumption_charge = amount
        elif "base" in low:
            base_charge = amount
        elif any(k in low for k in ("fee", "surcharge", "tax")):
            fee_surcharge_tax = amount

    meter = parse_water_summary_table(doc)

    return BillBreakdown(
        bill_id=bill_id,
        bill_amount=bill_amount,
        due_status=due_status,
        bill_date=bill_date,
        service_start=service_start,
        service_end=service_end,
        consumption_charge=consumption_charge,
        base_charge=base_charge,
        fee_surcharge_tax=fee_surcharge_tax,
        billed_ccf=meter.total_usage_ccf,
        billed_gallons=meter.total_usage_gallons,
    )


# ---------------------------------------------------------------------------
# CSV Parsers with DST Fall-Back Quirk Handling
# ---------------------------------------------------------------------------


def _detect_csv_unit(headers: list[str]) -> str:
    joined = " ".join(headers).lower()
    if "(ccf)" in joined or " ccf" in joined:
        return "CCF"
    return "GAL"


def parse_hourly_csv(
    csv_text: str,
    tz: ZoneInfo | timezone,
) -> list[HourlyUsagePoint]:
    """Parse HOURLY CSV from /cp-vna-suez-water-usage/csv/... into UTC-normalized points.

    Handles the live-verified mywater.veolia.us DST fall-back quirk where a 25-hour
    fall-back day emits two identical `00:00:00`–`01:00:00` local rows instead of
    two `01:00:00`–`02:00:00` rows.
    """
    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    try:
        header = next(reader)
    except StopIteration:
        return []

    unit = _detect_csv_unit(header)

    # Group raw rows by (meter_id, local_start_date) preserving portal row order
    grouped: dict[tuple[str, date], list[tuple[datetime, datetime, float, str]]] = {}
    group_order: list[tuple[str, date]] = []

    for row in reader:
        if len(row) < 4:
            continue
        meter_id = row[0].strip()
        start_raw = row[1].strip()
        end_raw = row[2].strip()
        val_raw = row[3].strip()
        flag = row[4].strip().upper() if len(row) >= 5 else FLAG_NO_DATA
        if not meter_id or not start_raw:
            continue
        try:
            start_naive = datetime.strptime(start_raw, "%Y-%m-%d %H:%M:%S")
            end_naive = (
                datetime.strptime(end_raw, "%Y-%m-%d %H:%M:%S")
                if end_raw
                else start_naive + timedelta(hours=1)
            )
            value = float(val_raw)
        except ValueError:
            continue

        key = (meter_id, start_naive.date())
        if key not in grouped:
            grouped[key] = []
            group_order.append(key)
        grouped[key].append((start_naive, end_naive, value, flag))

    points: list[HourlyUsagePoint] = []
    seen_utc: dict[tuple[str, datetime], int] = {}

    for meter_id, local_day in group_order:
        day_rows = grouped[(meter_id, local_day)]
        day_start_local = datetime(local_day.year, local_day.month, local_day.day, 0, 0, tzinfo=tz)
        next_day = local_day + timedelta(days=1)
        next_day_local = datetime(next_day.year, next_day.month, next_day.day, 0, 0, tzinfo=tz)
        day_start_utc = day_start_local.astimezone(timezone.utc)
        next_day_utc = next_day_local.astimezone(timezone.utc)
        expected_hours = int((next_day_utc - day_start_utc).total_seconds() // 3600)

        # Detect DST fall-back 25-hour day with duplicated local timestamps
        raw_starts = [r[0] for r in day_rows]
        has_dup_local = len(raw_starts) != len(set(raw_starts))
        use_sequential_utc = expected_hours == 25 and len(day_rows) == 25 and has_dup_local

        local_seen_counts: dict[datetime, int] = {}

        for idx, (start_naive, end_naive, value, flag) in enumerate(day_rows):
            if use_sequential_utc:
                start_utc = day_start_utc + timedelta(hours=idx)
                end_utc = start_utc + timedelta(hours=1)
            else:
                occ = local_seen_counts.get(start_naive, 0)
                local_seen_counts[start_naive] = occ + 1
                start_local = start_naive.replace(tzinfo=tz, fold=1 if occ > 0 else 0)
                start_utc = start_local.astimezone(timezone.utc)
                end_utc = start_utc + timedelta(hours=1)
                # Guard against duplicate UTC start even on partial fall-back windows
                if (meter_id, start_utc) in seen_utc and occ > 0:
                    start_utc = start_utc + timedelta(hours=1)
                    end_utc = start_utc + timedelta(hours=1)

            if unit == "CCF":
                ccf = round(value, 6)
                gallons = round(value * GALLONS_PER_CCF, 4)
            else:
                gallons = round(value, 4)
                ccf = round(value / GALLONS_PER_CCF, 6)

            point = HourlyUsagePoint(
                meter_id=meter_id,
                start_utc=start_utc,
                end_utc=end_utc,
                gallons=gallons,
                ccf=ccf,
                data_flag=flag,
            )
            key_utc = (meter_id, start_utc)
            if key_utc in seen_utc:
                # Prefer a valid reading over NO DATA if overlapping chunks return the same hour
                prev_idx = seen_utc[key_utc]
                if point.is_valid_reading or not points[prev_idx].is_valid_reading:
                    points[prev_idx] = point
            else:
                seen_utc[key_utc] = len(points)
                points.append(point)

    points.sort(key=lambda p: (p.start_utc, p.meter_id))
    return points


def parse_daily_csv(csv_text: str) -> list[DailyUsagePoint]:
    """Parse DAILY CSV from /cp-vna-suez-water-usage/csv/.../DAILY/..."""
    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    try:
        header = next(reader)
    except StopIteration:
        return []

    unit = _detect_csv_unit(header)
    points: list[DailyUsagePoint] = []

    for row in reader:
        if len(row) < 4:
            continue
        meter_id = row[0].strip()
        start_raw = row[1].strip()
        val_raw = row[3].strip()
        flag = row[4].strip().upper() if len(row) >= 5 else FLAG_NO_DATA
        if not meter_id or not start_raw:
            continue
        try:
            day = datetime.strptime(start_raw[:10], "%Y-%m-%d").date()
            value = float(val_raw)
        except ValueError:
            continue

        if unit == "CCF":
            ccf = round(value, 6)
            gallons = round(value * GALLONS_PER_CCF, 4)
        else:
            gallons = round(value, 4)
            ccf = round(value / GALLONS_PER_CCF, 6)

        points.append(
            DailyUsagePoint(
                meter_id=meter_id,
                day=day,
                gallons=gallons,
                ccf=ccf,
                data_flag=flag,
            )
        )

    points.sort(key=lambda p: (p.day, p.meter_id))
    return points
