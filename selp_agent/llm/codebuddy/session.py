"""Browser sign-in, token rotation, and model catalog for CodeBuddy.

Protocol details are based on the MIT-licensed shatyuka/dsh-llm-codebuddy
provider. This module maintains an independent selp-agent credential.
"""

from __future__ import annotations

import asyncio
import json
import hashlib
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from ...config import USER_DATA_DIR
from ..provider import catalog_window


SITES = {"cn": "https://copilot.tencent.com", "intl": "https://www.codebuddy.ai"}
IDE_USER_AGENT = "CodeBuddyIDE/4.12.0"
CATALOG_USER_AGENTS = {"cn": IDE_USER_AGENT, "intl": "WorkBuddy/5.7.2 CLI/2.156.0"}
AUTH_DIR = USER_DATA_DIR / "codebuddy-auth"

# 活动时间表统一按中国站时区（Asia/Shanghai，无夏令时）换算，
# 不依赖 zoneinfo：Windows 上缺 tzdata 时 zoneinfo 会直接抛错。
CHINA_TZ = timezone(timedelta(hours=8))


class CodeBuddyError(RuntimeError):
    """A CodeBuddy authentication or protocol failure without secret details."""


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _minutes(value: Any) -> int | None:
    """把 "7:50" / "23:00" 转成当日分钟数，配置里的小时不补零。"""
    if not isinstance(value, str) or ":" not in value:
        return None
    try:
        hour, minute = value.split(":")[:2]
        return int(hour) * 60 + int(minute)
    except ValueError:
        return None


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=CHINA_TZ)


def _promotion_active(promo: dict[str, Any], now: datetime) -> bool:
    """按 validFrom/validUntil 与每日时段判断活动此刻是否生效。"""
    schedule = promo.get("schedule")
    if not isinstance(schedule, dict):
        return True
    start, end = _instant(schedule.get("validFrom")), _instant(schedule.get("validUntil"))
    if start is not None and now < start:
        return False
    if end is not None and now >= end:
        return False
    daily = schedule.get("daily")
    if isinstance(daily, list) and daily:
        current = now.hour * 60 + now.minute
        for slot in daily:
            if not isinstance(slot, dict):
                continue
            begin, stop = _minutes(slot.get("start")), _minutes(slot.get("end"))
            if begin is None or stop is None:
                continue
            # start > end 表示跨零点（如 23:00–07:50）
            inside = begin <= current < stop if begin <= stop else current >= begin or current < stop
            if inside:
                return True
        return False
    return True


def _credits(value: Any) -> str | None:
    """统一成官方展示格式："0x" / "0.50x" → "x0.00" / "x0.50"。"""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip().lower()
    number = text[:-1] if text.endswith("x") else text[1:] if text.startswith("x") else text
    try:
        return f"x{float(number):.2f}"
    except ValueError:
        return value


def _envelope(response: httpx.Response, action: str) -> dict[str, Any]:
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError as exc:
        raise CodeBuddyError(f"CodeBuddy {action} 返回了无效 JSON") from exc
    if not isinstance(body, dict) or body.get("code") != 0 or not isinstance(body.get("data"), dict):
        raise CodeBuddyError(f"CodeBuddy {action} 失败")
    return body["data"]


class CodeBuddySession:
    """Own the credential so concurrent requests spend a refresh token once."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self._identity_lock = threading.Lock()
        self._pending: dict[str, tuple[str, float]] = {}
        self._auth_version = 0
        self.context_windows: dict[str, int | None] = {}

    def _load(self) -> dict[str, Any] | None:
        try:
            if os.name != "nt" and self.path.stat().st_mode & 0o077:
                return None
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not _object(data.get("auth")).get("accessToken"):
                return None
            if not _object(data.get("account")).get("uid") or data.get("site") not in SITES:
                return None
            return data
        except (FileNotFoundError, OSError, ValueError):
            return None

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False)
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    def status(self) -> dict[str, Any]:
        with self._lock:
            data = self._load()
            if data is None:
                return {"logged_in": False}
            if time.time() >= float(_object(data["auth"]).get("refreshExpiresAt", 0)):
                return {"logged_in": False}
            account = _object(data["account"])
            return {
                "logged_in": True,
                "site": data["site"],
                "nickname": account.get("nickname", ""),
                "enterprise_name": account.get("enterpriseName", ""),
            }

    def start_login(self, site: str) -> dict[str, str]:
        if site not in SITES:
            raise CodeBuddyError("不支持的 CodeBuddy 站点")
        with self._lock:
            version = self._auth_version
        with httpx.Client(timeout=20) as client:
            data = _envelope(client.post(
                f"{SITES[site]}/v2/plugin/auth/state",
                params={"platform": "CLI"},
                headers={"X-No-Authorization": "true", "X-No-User-Id": "true", "X-No-Enterprise-Id": "true"},
            ), "登录初始化")
        state, url = data.get("state"), data.get("authUrl")
        if not isinstance(state, str) or not isinstance(url, str) or not url.startswith("https://"):
            raise CodeBuddyError("CodeBuddy 登录信息不完整")
        with self._lock:
            if version != self._auth_version:
                raise CodeBuddyError("登录请求已取消，请重新登录")
            self._pending = {key: value for key, value in self._pending.items() if value[1] > time.time()}
            self._pending[state] = (site, time.time() + 600)
        return {"state": state, "auth_url": url}

    def poll_login(self, state: str) -> dict[str, Any]:
        with self._lock:
            pending = self._pending.get(state)
        if pending is None or pending[1] <= time.time():
            raise CodeBuddyError("登录请求已过期，请重新登录")
        site = pending[0]
        with httpx.Client(timeout=20) as client:
            response = client.get(
                f"{SITES[site]}/v2/plugin/auth/token",
                params={"state": state}, headers={"X-No-Authorization": "true"},
            )
            response.raise_for_status()
            body = _object(response.json())
            if body.get("code") == 11217:
                return {"status": "pending"}
            if body.get("code") != 0:
                with self._lock:
                    self._pending.pop(state, None)
                raise CodeBuddyError("CodeBuddy 登录未完成或被拒绝")
            token = _object(body.get("data"))
            if not token.get("accessToken") or not token.get("refreshToken"):
                raise CodeBuddyError("CodeBuddy 登录凭据不完整")
            account = _envelope(client.get(
                f"{SITES[site]}/v2/plugin/login/account", params={"state": state},
                headers={
                    "Authorization": f"Bearer {token['accessToken']}",
                    "X-Domain": str(token.get("domain", "")),
                    "X-No-User-Id": "true", "X-No-Enterprise-Id": "true",
                },
            ), "读取账号")
        if not account.get("uid"):
            raise CodeBuddyError("CodeBuddy 未返回用户标识")
        now = time.time()
        storage = {
            "site": site,
            "auth": {
                "accessToken": token["accessToken"],
                "refreshToken": token["refreshToken"],
                "expiresAt": now + float(token.get("expiresIn", 0)),
                "refreshExpiresAt": now + float(token.get("refreshExpiresIn", 0)),
                "domain": token.get("domain", ""),
            },
            "account": account,
        }
        with self._lock:
            if self._pending.get(state) != pending:
                raise CodeBuddyError("登录请求已取消，请重新登录")
            self._save(storage)
            self._pending.pop(state, None)
        return {"status": "complete", "account": self.status()}

    def logout(self) -> None:
        with self._lock:
            self._auth_version += 1
            self._pending.clear()
            self.path.unlink(missing_ok=True)

    def identity(self) -> dict[str, Any]:
        return asyncio.run(self.identity_async())

    async def identity_async(self) -> dict[str, Any]:
        # Thread-shared lock with cancellable waiting across model event loops.
        while not self._identity_lock.acquire(blocking=False):
            await asyncio.sleep(.05)
        try:
            with self._lock:
                data = self._load()
            if data is None:
                raise CodeBuddyError("CodeBuddy 尚未登录，请先在模型设置中登录")
            auth = _object(data["auth"])
            if time.time() >= float(auth.get("expiresAt", 0)) - 60:
                if time.time() >= float(auth.get("refreshExpiresAt", 0)):
                    raise CodeBuddyError("CodeBuddy 登录已过期，请重新登录")
                headers = self._headers(data)
                headers["X-Refresh-Token"] = auth["refreshToken"]
                try:
                    async with httpx.AsyncClient(timeout=20) as client:
                        fresh = _envelope(await client.post(
                            f"{SITES[data['site']]}/v2/plugin/auth/token/refresh", headers=headers,
                        ), "刷新登录")
                except (httpx.HTTPError, CodeBuddyError) as exc:
                    raise CodeBuddyError("CodeBuddy 登录刷新失败，请稍后重试或重新登录") from exc
                now = time.time()
                with self._lock:
                    current = self._load()
                    if current is None or current["auth"] != auth:
                        raise CodeBuddyError("CodeBuddy 登录已变化，请重试")
                    data["auth"] = {
                        "accessToken": fresh["accessToken"], "refreshToken": fresh["refreshToken"],
                        "expiresAt": now + float(fresh["expiresIn"]),
                        "refreshExpiresAt": now + float(fresh["refreshExpiresIn"]), "domain": fresh["domain"],
                    }
                    self._save(data)
            return data
        finally:
            self._identity_lock.release()

    @staticmethod
    def _headers(identity: dict[str, Any]) -> dict[str, str]:
        auth, account = _object(identity["auth"]), _object(identity["account"])
        headers = {
            "Authorization": f"Bearer {auth['accessToken']}",
            "X-Domain": str(auth.get("domain", "")),
            "X-User-Id": str(account["uid"]),
        }
        if account.get("enterpriseId"):
            headers["X-Enterprise-Id"] = str(account["enterpriseId"])
        if account.get("departmentFullName"):
            headers["X-Department-Info"] = str(account["departmentFullName"])
        return headers

    def models(self) -> list[dict[str, Any]]:
        identity = self.identity()
        headers = self._headers(identity)
        headers["User-Agent"] = CATALOG_USER_AGENTS[identity["site"]]
        with httpx.Client(timeout=20) as client:
            config = _envelope(client.get(f"{SITES[identity['site']]}/v3/config", headers=headers), "模型列表")
        raw_models = config.get("models")
        models = [model for model in raw_models if isinstance(model, dict)] if isinstance(raw_models, list) else []
        agents = config.get("agents")
        agents = agents if isinstance(agents, list) else []
        offered = next((agent.get("models") for name in ("craft", "cli") for agent in agents
                        if isinstance(agent, dict) and agent.get("name") == name and agent.get("models")), None)
        if isinstance(offered, list):
            by_id = {model.get("id"): model for model in models}
            models = [by_id[mid] for mid in offered if mid in by_id]
        models = [model for model in models if isinstance(model.get("id"), str) and model["id"]]
        promotions = config.get("modelPromotions")
        promotions = [item for item in promotions if isinstance(item, dict)] if isinstance(promotions, list) else []
        tiers = config.get("modelTiers")
        tiers = [item for item in tiers if isinstance(item, dict)] if isinstance(tiers, list) else []
        account_type = str(_object(identity.get("account")).get("type") or "")
        now = datetime.now(CHINA_TZ)
        self.context_windows = {model["id"]: catalog_window(model) for model in models}
        return [_decorate(model, promotions, tiers, account_type, now) for model in models]


def _badge(label: Any, color: Any, title: Any = None) -> dict[str, str] | None:
    if not isinstance(label, str) or not label:
        return None
    badge = {"label": label}
    if isinstance(color, str) and color:
        badge["color"] = color
    if isinstance(title, str) and title:
        badge["title"] = title
    return badge


def _decorate(
    model: dict[str, Any],
    promotions: list[dict[str, Any]],
    tiers: list[dict[str, Any]],
    account_type: str,
    now: datetime,
) -> dict[str, Any]:
    """补充价格倍率与角标，供模型选择器直接展示。"""
    result = dict(model)
    model_id = model["id"]
    badges: list[dict[str, str]] = []
    # 模型自带的角标，形如 badge:new:#FF8C00
    for tag in model.get("tags") or []:
        if isinstance(tag, str) and tag.startswith("badge:"):
            _, _, rest = tag.partition(":")
            label, _, color = rest.partition(":")
            badge = _badge(label, color)
            if badge:
                badges.append(badge)

    promotion = None
    for candidate in promotions:
        if candidate.get("enabled") is False:
            continue
        ids = candidate.get("modelIds")
        if not isinstance(ids, list) or model_id not in ids:
            continue
        if not _promotion_active(candidate, now):
            continue
        if promotion is None or (candidate.get("priority") or 0) > (promotion.get("priority") or 0):
            promotion = candidate

    credits = _credits(model.get("credits"))
    display, original, kind = credits, None, "normal"
    if promotion is not None:
        raw_badge = _object(promotion.get("badge"))
        hover = _object(promotion.get("hover"))
        badge = _badge(raw_badge.get("label"), raw_badge.get("color"), hover.get("textZh"))
        if badge:
            badges.append(badge)
        discount = _object(promotion.get("discount"))
        amount = _credits(discount.get("discountedCredits"))
        if amount:
            if discount.get("displayMode") == "replace":
                display, kind = amount, "free" if discount.get("factor") == 0 else "discount"
            else:
                original, display = credits, amount
                kind = "discount"

    # 会员层级提示只对与该层级匹配的账号显示，避免高阶账号看到无意义的升级提示
    for tier in tiers:
        ids = tier.get("modelIds")
        if tier.get("enabled") is False or not isinstance(ids, list) or model_id not in ids:
            continue
        if account_type and tier.get("requiredUserType") not in (None, account_type):
            continue
        hover = _object(tier.get("hover"))
        badge = _badge(_object(tier.get("badge")).get("label"),
                       _object(tier.get("badge")).get("color"), hover.get("textZh"))
        if badge:
            badges.append(badge)

    result["credits"] = credits
    result["displayCredits"] = display
    result["originalCredits"] = original
    result["creditsKind"] = kind
    result["badges"] = badges
    return result


_sessions: dict[str, CodeBuddySession] = {}
_sessions_lock = threading.Lock()


def get_session(provider_id: str) -> CodeBuddySession:
    if not provider_id:
        raise ValueError("CodeBuddy 提供商 ID 不能为空")
    with _sessions_lock:
        if provider_id not in _sessions:
            digest = hashlib.sha256(provider_id.encode("utf-8")).hexdigest()
            _sessions[provider_id] = CodeBuddySession(AUTH_DIR / f"{digest}.json")
        return _sessions[provider_id]
