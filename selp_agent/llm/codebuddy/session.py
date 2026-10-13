"""Browser sign-in, token rotation, and model catalog for CodeBuddy.

Protocol details are based on the MIT-licensed shatyuka/dsh-llm-codebuddy
provider. This module maintains an independent selp-agent credential.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from ...config import USER_DATA_DIR


SITES = {"cn": "https://copilot.tencent.com", "intl": "https://www.codebuddy.ai"}
IDE_USER_AGENT = "CodeBuddyIDE/4.12.0"
CATALOG_USER_AGENTS = {"cn": IDE_USER_AGENT, "intl": "WorkBuddy/5.7.2 CLI/2.156.0"}
AUTH_PATH = USER_DATA_DIR / "codebuddy-auth.json"


class CodeBuddyError(RuntimeError):
    """A CodeBuddy authentication or protocol failure without secret details."""


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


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

    def __init__(self, path: Path = AUTH_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._pending: dict[str, tuple[str, float]] = {}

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
            self._save(storage)
            self._pending.pop(state, None)
        return {"status": "complete", "account": self.status()}

    def logout(self) -> None:
        with self._lock:
            self._pending.clear()
            self.path.unlink(missing_ok=True)

    def identity(self) -> dict[str, Any]:
        with self._lock:
            data = self._load()
            if data is None:
                raise CodeBuddyError("CodeBuddy 尚未登录，请先在模型设置中登录")
            auth = _object(data["auth"])
            if time.time() >= float(auth.get("expiresAt", 0)) - 60:
                if time.time() >= float(auth.get("refreshExpiresAt", 0)):
                    raise CodeBuddyError("CodeBuddy 登录已过期，请重新登录")
                account = _object(data["account"])
                headers = self._headers(data)
                headers["X-Refresh-Token"] = auth["refreshToken"]
                try:
                    with httpx.Client(timeout=20) as client:
                        fresh = _envelope(client.post(
                            f"{SITES[data['site']]}/v2/plugin/auth/token/refresh", headers=headers,
                        ), "刷新登录")
                except (httpx.HTTPError, CodeBuddyError) as exc:
                    raise CodeBuddyError("CodeBuddy 登录刷新失败，请稍后重试或重新登录") from exc
                now = time.time()
                data["auth"] = {
                    "accessToken": fresh["accessToken"],
                    "refreshToken": fresh["refreshToken"],
                    "expiresAt": now + float(fresh["expiresIn"]),
                    "refreshExpiresAt": now + float(fresh["refreshExpiresIn"]),
                    "domain": fresh["domain"],
                }
                data["account"] = account
                self._save(data)
            return data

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
        return [model for model in models if isinstance(model.get("id"), str) and model["id"]]


session = CodeBuddySession()
