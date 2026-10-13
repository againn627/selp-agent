"""Protocol-boundary checks for the optional CodeBuddy model provider."""

from __future__ import annotations

import json

import httpx
import pytest

from selp_agent.llm.codebuddy import client as client_module
from selp_agent.llm.codebuddy.session import CodeBuddySession
from selp_agent.llm.codebuddy.usage import parse_usage


def test_browser_login_refresh_and_catalog(tmp_path, monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == "/v2/plugin/auth/state":
            return httpx.Response(200, json={"code": 0, "data": {
                "state": "state-1", "authUrl": "https://www.codebuddy.cn/login",
            }})
        if path == "/v2/plugin/auth/token":
            return httpx.Response(200, json={"code": 0, "data": {
                "accessToken": "first", "refreshToken": "refresh-1", "domain": "tenant",
                "expiresIn": 1, "refreshExpiresIn": 3600,
            }})
        if path == "/v2/plugin/login/account":
            assert request.headers["authorization"] == "Bearer first"
            return httpx.Response(200, json={"code": 0, "data": {"uid": "user-1", "nickname": "用户"}})
        if path == "/v2/plugin/auth/token/refresh":
            assert request.headers["x-refresh-token"] == "refresh-1"
            return httpx.Response(200, json={"code": 0, "data": {
                "accessToken": "second", "refreshToken": "refresh-2", "domain": "tenant",
                "expiresIn": 3600, "refreshExpiresIn": 7200,
            }})
        if path == "/v3/config":
            assert request.headers["authorization"] == "Bearer second"
            return httpx.Response(200, json={"code": 0, "data": {
                "models": [
                    {"id": "tool-model", "supportsToolCall": True},
                    {"id": "other-model", "supportsToolCall": False},
                ],
                "agents": [{"name": "craft", "models": ["tool-model"]}],
            }})
        raise AssertionError(path)

    original_client = httpx.Client
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(transport=transport))
    session = CodeBuddySession(tmp_path / "auth.json")
    login = session.start_login("cn")
    assert login["state"] == "state-1"
    assert session.poll_login(login["state"])["status"] == "complete"
    assert session.status()["logged_in"] is True
    assert session.identity()["auth"]["accessToken"] == "second"
    assert [model["id"] for model in session.models()] == ["tool-model"]
    assert all("accessToken" not in str(request.url) for request in calls)
    session.logout()
    assert session.status()["logged_in"] is False


def test_streamed_tool_call_uses_existing_agent_event_shape(monkeypatch):
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        chunks = [
            {"choices": [{"delta": {"content": "先搜索。", "tool_calls": [
                {"index": 0, "id": "call_1", "function": {"name": "search", "arguments": '{"q":'}}
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": '"test"}'}}
            ]}, "finish_reason": "tool_calls"}]},
            {"usage": {"prompt_tokens": 42}, "choices": []},
        ]
        data = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})

    original_client = httpx.Client
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(transport=transport))
    monkeypatch.setattr(client_module.session, "identity", lambda: {
        "site": "cn", "auth": {"accessToken": "token"}, "account": {"uid": "user"},
    })
    provider = client_module.CodeBuddyClient("tool-model")
    events = list(provider.chat([{"role": "user", "content": "搜索"}], [
        {"type": "function", "function": {"name": "search", "parameters": {"type": "object"}}},
    ]))
    assert payloads[0]["tools"][0]["function"]["name"] == "search"
    assert events[0] == {"type": "text_delta", "text": "先搜索。"}
    assert events[1]["type"] == "tool_call_start"
    assert events[-2] == {"type": "usage", "prompt_tokens": 42}
    assert events[-1]["reason"] == "tool_calls"
    assert events[-1]["tool_calls"][0]["function"]["arguments"] == '{"q":"test"}'


def test_truncated_stream_is_rejected(monkeypatch):
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, text='data: {"choices":[{"delta":{"content":"partial"},"finish_reason":"stop"}]}\n\n',
    ))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(transport=transport))
    monkeypatch.setattr(client_module.session, "identity", lambda: {
        "site": "cn", "auth": {"accessToken": "token"}, "account": {"uid": "user"},
    })
    with pytest.raises(client_module.CodeBuddyError, match="未正常结束"):
        list(client_module.CodeBuddyClient("tool-model").chat([{"role": "user", "content": "hi"}]))


def test_credit_snapshots_preserve_remaining_and_reset():
    personal = parse_usage({"data": {"Response": {"Data": {"Accounts": [
        {"PackageCode": "base", "CycleCapacitySizePrecise": "100", "CycleCapacityRemainPrecise": "0", "CycleEndTime": "2026-10-14 23:59:59"},
        {"PackageCode": "grant", "CycleCapacitySizePrecise": "50", "CycleCapacityRemainPrecise": "40", "CycleEndTime": "2026-11-14 23:59:59"},
    ]}}}})
    assert personal["primary"]["remaining"] == 40
    assert personal["primary"]["resets_at"] == "2026-11-15 00:00:00"
    enterprise = parse_usage({"data": {"limitNum": 200, "credit": 35, "cycleResetTime": "2026-11-01"}})
    assert enterprise["primary"]["remaining"] == 165
