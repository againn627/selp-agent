"""CodeBuddy credit usage, kept separate from model calling."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx

from .session import IDE_USER_AGENT, SITES, CodeBuddyError, CodeBuddySession


def _number(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (ValueError, TypeError):
        return None


def _window(name: str, used: float | None, limit: float | None, reset: str | None) -> dict[str, Any]:
    result: dict[str, Any] = {"name": name}
    if limit is not None:
        result.update({"used": max(used or 0, 0), "limit": max(limit, 0)})
        result["remaining"] = max(result["limit"] - result["used"], 0)
    if reset:
        result["resets_at"] = reset
    return result


def _personal_reset(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        end = datetime.fromisoformat(value)
        if end.time().isoformat() == "23:59:59":
            return (end + timedelta(seconds=1)).isoformat(sep=" ")
    except ValueError:
        pass
    return value


def parse_usage(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    for path in (("data", "Response", "Data", "Accounts"),
                 ("data", "data", "Response", "Data", "Accounts"),
                 ("Response", "Data", "Accounts")):
        value: Any = raw
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if isinstance(value, list):
            windows = []
            for index, item in enumerate(value):
                if not isinstance(item, dict):
                    continue
                limit = _number(item.get("CycleCapacitySizePrecise"))
                left = _number(item.get("CycleCapacityRemainPrecise"))
                used = None if limit is None else max(limit - (left or 0), 0)
                windows.append(_window(
                    str(item.get("PackageCode") or item.get("ResourceId") or f"resource_{index}"),
                    used, limit, _personal_reset(item.get("CycleEndTime")),
                ))
            measured = [window for window in windows if "limit" in window]
            eligible = [w for w in measured if w["remaining"] > 0] or measured
            resets = sorted(w["resets_at"] for w in eligible if w.get("resets_at"))
            primary = _window("total", sum(w["used"] for w in measured),
                              sum(w["limit"] for w in measured), resets[0] if resets else None) if measured else None
            return {"windows": windows, "primary": primary}
    data = raw.get("data", raw)
    if isinstance(data, dict):
        data = data.get("data", data)
    if not isinstance(data, dict):
        return None
    limit = _number(data.get("limitNum"))
    if limit is None:
        return None
    primary = _window("enterprise", _number(data.get("credit")), limit, data.get("cycleResetTime"))
    return {"windows": [primary], "primary": primary}


def get_usage(session: CodeBuddySession) -> dict[str, Any] | None:
    identity = session.identity()
    account = identity["account"]
    enterprise = bool(account.get("enterpriseId"))
    path = ("/v2/billing/meter/get-enterprise-user-usage" if enterprise
            else "/v2/billing/meter/get-user-resource")
    body: dict[str, Any] = {}
    if not enterprise:
        day = datetime.now().strftime("%Y-%m-%d")
        body = {
            "PageNumber": 1, "PageSize": 200, "ProductCode": "p_tcaca", "Status": [0, 3],
            "SlicePeriodStartTime": f"{day} 00:00:00",
            "SlicePeriodEndTime": f"{day} 23:59:59",
        }
    headers = session._headers(identity)
    headers.update({"Content-Type": "application/json", "User-Agent": IDE_USER_AGENT})
    if enterprise:
        headers["X-Tenant-Id"] = account["enterpriseId"]
    try:
        with httpx.Client(timeout=20) as client:
            response = client.post(f"{SITES[identity['site']]}{path}", headers=headers, json=body)
            response.raise_for_status()
            raw = response.json()
        if isinstance(raw, dict) and raw.get("code", 0) != 0:
            return None
        return parse_usage(raw)
    except (httpx.HTTPError, ValueError, CodeBuddyError):
        return None
