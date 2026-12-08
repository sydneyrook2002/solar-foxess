"""Minimal client for the FoxESS Cloud Open API."""

from __future__ import annotations

import hashlib
import re
from collections import deque
import contextlib
import contextvars
import threading
import time
from email.utils import parsedate_to_datetime
from typing import Any

import requests

_RATE_LIMITS: dict[tuple[str, str], float] = {}
QUOTA_PAUSE_SECONDS = 1800
_FOXESS_HOSTS = {
    "https://www.foxesscloud.com",
    "https://open.foxesscloud.com",
    "https://portal.foxesscloud.us",
}


class FoxESSError(RuntimeError):
    """Raised when the FoxESS Cloud API returns an error response."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


# Every request this server makes to FoxESS, so the real spend can be read instead of guessed.
# An entry is (time, endpoint path, purpose, plant label). The purpose says WHY the call was made:
#   today-live  today's readings, which change until the day ends (the only calls that should keep happening)
#   past-day    a finished day or report fetched once and stored (should drop to zero once stored)
#   metadata    device list, plant details, quota (kept in memory for an hour or so)
_CALL_LOG: deque = deque(maxlen=20000)
_PURPOSE: contextvars.ContextVar[str] = contextvars.ContextVar("foxess_purpose", default="")
_KEY_LABELS: dict[str, str] = {}
_PENDING: list[tuple[float, str, str, str]] = []
_PENDING_LOCK = threading.Lock()


def _fingerprint(api_key: str) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:10]


# The gateway puts a one-item list here for the length of a call, to learn how many requests that call really sent.
REQUEST_TALLY: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar("foxess_request_tally", default=None)


def register_key_label(api_key: str, label: str) -> None:
    """Remember which plant an API key belongs to, so calls can be counted per plant (the key itself is never stored)."""
    if api_key:
        _KEY_LABELS[_fingerprint(api_key)] = label


@contextlib.contextmanager
def foxess_purpose(name: str):
    token = _PURPOSE.set(name)
    try:
        yield
    finally:
        _PURPOSE.reset(token)


def _classify(path: str) -> str:
    explicit = _PURPOSE.get()
    if explicit:
        return explicit
    if "real/query" in path or path.endswith("/generation"):
        return "today-live"
    if any(x in path for x in ("history/query", "report/query", "fault")):
        return "today-live"  # untagged history is a live window, which can only be about now
    return "metadata"


def _record_call(path: str, api_key: str) -> None:
    tally = REQUEST_TALLY.get()
    if tally is not None:
        tally[0] += 1
    entry = (time.time(), path, _classify(path), _KEY_LABELS.get(_fingerprint(api_key), "unknown"))
    _CALL_LOG.append(entry)
    with _PENDING_LOCK:
        _PENDING.append(entry)


def drain_pending_calls() -> list[tuple[float, str, str, str]]:
    with _PENDING_LOCK:
        out = list(_PENDING)
        _PENDING.clear()
    return out


def call_stats(window_seconds: int = 3600) -> dict[str, Any]:
    cutoff = time.time() - window_seconds
    by_purpose: dict[str, int] = {}
    by_endpoint: dict[str, int] = {}
    for ts, path, purpose, _label in list(_CALL_LOG):
        if ts >= cutoff:
            by_purpose[purpose] = by_purpose.get(purpose, 0) + 1
            name = path.rsplit("/", 1)[-1]
            by_endpoint[name] = by_endpoint.get(name, 0) + 1
    return {"windowSeconds": window_seconds, "total": sum(by_purpose.values()), "byPurpose": by_purpose, "byEndpoint": by_endpoint}


class FoxESSClient:
    """Client for FoxESS Cloud Open API v0/v1 endpoints."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://www.foxesscloud.com",
        lang: str = "en",
        timeout: int = 15,
    ) -> None:
        if not api_key:
            raise ValueError("api_key must not be empty.")
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        if self.base_url not in _FOXESS_HOSTS:
            raise FoxESSError("Select one of the supported FoxESS API regions.")
        self._rate_limit_key = (self.base_url, hashlib.sha256(self.api_key.encode()).hexdigest())
        self.lang = lang
        self.timeout = timeout
        self._session = requests.Session()

    def _build_headers(self, path: str) -> dict[str, str]:
        timestamp = str(int(time.time() * 1000))
        to_sign = fr"{path}\r\n{self.api_key}\r\n{timestamp}"
        signature = hashlib.md5(to_sign.encode("utf-8")).hexdigest().lower()
        return {
            "token": self.api_key,
            "timestamp": timestamp,
            "signature": signature,
            "lang": self.lang,
            "Content-Type": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        now = time.time()
        if _RATE_LIMITS.get(self._rate_limit_key, 0) > now:
            raise FoxESSError("FoxESS requests are paused after rate limiting. Try again later.")
        _record_call(path, self.api_key)
        url = f"{self.base_url}{path}"
        headers = self._build_headers(path)
        try:
            response = self._session.request(
                method=method,
                url=url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise FoxESSError("FoxESS could not be reached. Try again later.", status_code=502) from None
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After", "")
            try:
                seconds = int(retry_after) if retry_after.isdigit() else parsedate_to_datetime(retry_after).timestamp() - now
            except (TypeError, ValueError, OverflowError):
                seconds = 60
            for key, until in list(_RATE_LIMITS.items()):
                if until <= now:
                    _RATE_LIMITS.pop(key, None)
            _RATE_LIMITS[self._rate_limit_key] = now + max(1, seconds)
            raise FoxESSError("FoxESS rate limit reached. Automatic retries are paused.")
        if response.status_code in (401, 403):
            raise FoxESSError(
                f"FoxESS rejected this API key (HTTP {response.status_code}). Re-authenticate or update the key in Settings.",
                status_code=401,
            )
        if 300 <= response.status_code < 400:
            raise FoxESSError("FoxESS redirected this API request. Check the configured region.")
        if response.status_code >= 400:
            raise FoxESSError(f"FoxESS returned HTTP {response.status_code}.", status_code=502)
        try:
            payload = response.json()
        except ValueError:
            raise FoxESSError("FoxESS returned an unreadable response.", status_code=502) from None
        if not isinstance(payload, dict):
            raise FoxESSError("FoxESS returned an unexpected response.", status_code=502)

        errno = payload.get("errno")
        if str(errno) == "40400":
            _RATE_LIMITS[self._rate_limit_key] = time.time() + 60
            raise FoxESSError("FoxESS rate limit reached. Automatic retries are paused.")
        if errno not in (0, None):
            msg = payload.get("msg") or "Unknown FoxESS API error"
            lowered = str(msg).lower()
            if re.search(r"exceed|quota|daily|reached the limit|too many", lowered) and not re.search(r"frequen", lowered):
                # The key's daily allowance is spent. Stop spending requests on it for a while: it resets at 05:30 IST.
                _RATE_LIMITS[self._rate_limit_key] = time.time() + QUOTA_PAUSE_SECONDS
                raise FoxESSError("This FoxESS key has used its daily allowance. Live readings pause and the last ones are shown until it resets at 05:30 IST.")
            if str(errno) in ("401", "40256", "40257", "41807", "41808"):
                raise FoxESSError(
                    f"FoxESS rejected this API key (error {errno}: {msg}). Re-authenticate in Settings.",
                    status_code=401,
                )
            raise FoxESSError(f"FoxESS API error {errno}: {msg}")

        return payload.get("result", payload)

    def list_devices(self, current_page: int = 1, page_size: int = 100) -> dict[str, Any]:
        """Return paginated devices associated with the account."""
        return self._request(
            "POST",
            "/op/v0/device/list",
            json_body={"currentPage": current_page, "pageSize": page_size},
        )

    def get_device_detail(self, sn: str) -> dict[str, Any]:
        """Return metadata and configuration details for a device serial number."""
        return self._request("GET", "/op/v1/device/detail", params={"sn": sn})

    def get_real_time_data(
        self,
        sn: str,
        variables: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Query live telemetry variables for an inverter."""
        body: dict[str, Any] = {"sn": sn}
        if variables:
            body["variables"] = variables
        return self._request("POST", "/op/v0/device/real/query", json_body=body)

    def get_history_data(
        self,
        sn: str,
        variables: list[str],
        begin_ms: int,
        end_ms: int,
    ) -> list[dict[str, Any]]:
        """Query historical telemetry between begin_ms and end_ms (epoch ms).

        FoxESS Cloud limits each history/query request to 24 hours, so longer
        windows are chunked into <=24h requests and merged per variable. A whole
        solar day goes as one request (checked against FoxESS on 8 Dec 2026).
        """
        max_window_ms = 24 * 3600 * 1000
        if end_ms - begin_ms <= max_window_ms:
            body = {
                "sn": sn,
                "variables": variables,
                "begin": begin_ms,
                "end": end_ms,
            }
            return self._request("POST", "/op/v0/device/history/query", json_body=body)

        merged_by_var: dict[str, dict[str, Any]] = {}
        device_sn = sn
        cursor = begin_ms
        while cursor < end_ms:
            chunk_end = min(cursor + max_window_ms, end_ms)
            body = {
                "sn": sn,
                "variables": variables,
                "begin": cursor,
                "end": chunk_end,
            }
            chunk_res = self._request("POST", "/op/v0/device/history/query", json_body=body)
            if isinstance(chunk_res, list) and chunk_res:
                device_sn = chunk_res[0].get("deviceSN", device_sn)
                for series in chunk_res[0].get("datas", []):
                    var_name = series.get("variable")
                    if not var_name:
                        continue
                    if var_name not in merged_by_var:
                        merged_by_var[var_name] = {
                            "unit": series.get("unit", ""),
                            "name": series.get("name", var_name),
                            "variable": var_name,
                            "data": [],
                        }
                    merged_by_var[var_name]["data"].extend(series.get("data", []))
            cursor = chunk_end + 1000

        return [{"deviceSN": device_sn, "datas": list(merged_by_var.values())}]

    def get_variables(self) -> dict[str, Any]:
        """Return the full FoxESS variable dictionary."""
        return self._request("GET", "/op/v0/device/variable/get")

    def get_generation(self, sn: str) -> dict[str, Any]:
        """Return today/month/cumulative generation summary for a device."""
        return self._request("GET", "/op/v0/device/generation", params={"sn": sn})

    def get_fault_history(self, sn: str, date: str) -> dict[str, Any]:
        return self._request("POST", "/op/v0/device/fault/history", json_body={"sn": sn, "date": date})

    def get_report(
        self,
        sn: str,
        dimension: str,
        year: int,
        month: int | None = None,
        day: int | None = None,
        variables: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Query aggregated energy report (day, month, or year)."""
        body: dict[str, Any] = {
            "sn": sn,
            "dimension": dimension,
            "year": year,
            "variables": variables
            or [
                "generation",
                "feedin",
                "gridConsumption",
                "chargeEnergyToTal",
                "dischargeEnergyToTal",
                "loads",
                "PVEnergyTotal",
            ],
        }
        if month is not None:
            body["month"] = month
        if day is not None:
            body["day"] = day
        return self._request("POST", "/op/v0/device/report/query", json_body=body)

    def get_plant_list(self, current_page: int = 1, page_size: int = 50) -> dict[str, Any]:
        """Return paginated power stations/plants associated with the account."""
        return self._request(
            "POST",
            "/op/v0/plant/list",
            json_body={"currentPage": current_page, "pageSize": page_size},
        )

    def get_plant_detail(self, station_id: str) -> dict[str, Any]:
        """Return plant metadata including capacity (kWp), city, timezone, and install date."""
        return self._request("GET", "/op/v0/plant/detail", params={"id": station_id})

    def get_module_list(self, current_page: int = 1, page_size: int = 50) -> dict[str, Any]:
        """Return Wi-Fi/communication data logger modules and firmware/signal status."""
        return self._request(
            "POST",
            "/op/v0/module/list",
            json_body={"currentPage": current_page, "pageSize": page_size},
        )

    def get_wifi_info(self, module_sn: str) -> dict[str, Any]:
        """The Wi-Fi a data logger is on: ssid, ip, gateway, mask. Fails while the logger is offline."""
        return self._request("POST", "/op/v0/module/getWifiInfo", json_body={"sn": module_sn})

    def get_module_signal(self, module_sn: str) -> dict[str, Any]:
        """The data logger's Wi-Fi signal right now, in dBm (one sample; the Open API gives no history)."""
        return self._request("POST", "/op/v0/module/getSignal", json_body={"sn": module_sn})

    def get_access_count(self) -> dict[str, Any]:
        """Return daily FoxESS Open API call quota (total & remaining)."""
        return self._request("GET", "/op/v0/user/getAccessCount")

    def get_device_setting(self, sn: str, key: str) -> dict[str, Any]:
        """Query a named inverter setting (only supported on compatible models)."""
        return self._request("POST", "/op/v0/device/setting/get", json_body={"sn": sn, "key": key})

    def get_scheduler(self, sn: str) -> dict[str, Any]:
        """Query battery time-of-use scheduler groups when supported by hardware."""
        return self._request("POST", "/op/v1/device/scheduler/get", json_body={"deviceSN": sn})
