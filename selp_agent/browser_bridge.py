"""Authenticated connection to Electron; browser commands belong to one run."""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import json
import threading
import time
import uuid

from starlette.websockets import WebSocketDisconnect
from .config import USER_DATA_DIR
from .tools.base import ToolDef, ToolResult
from .tools.status import CODE_BROWSER_BUSY, CODE_CANCELLED, CODE_RESULT_UNKNOWN, CODE_USER_HANDOFF


def object_schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


class BrowserBridge:
    def __init__(self):
        self.socket = None
        self.loop = None
        self.lock = threading.RLock()
        self.pending: dict[str, concurrent.futures.Future] = {}
        self.owner = ""
        self.paused = False

    @property
    def available(self):
        return self.socket is not None

    async def connect(self, socket):
        if self.socket:
            await socket.close(code=1008)
            return
        self.socket, self.loop = socket, asyncio.get_running_loop()
        try:
            while True:
                message = await socket.receive_json()
                if message.get("event") == "control":
                    self.paused = bool(message.get("paused"))
                    continue
                with self.lock:
                    future = self.pending.get(message.get("request_id"))
                if future and not future.done():
                    future.set_result(message)
        except WebSocketDisconnect:
            pass
        finally:
            with self.lock:
                self.socket = None
                self.owner = ""
                self.paused = False
                for future in self.pending.values():
                    if not future.done():
                        future.set_exception(ConnectionError("内置浏览器连接已断开"))

    def send(self, message):
        if not self.socket or not self.loop:
            raise ConnectionError("内置浏览器未连接，请使用桌面应用")
        return asyncio.run_coroutine_threadsafe(self.socket.send_json(message), self.loop)

    def release(self, session_id):
        with self.lock:
            if self.owner != session_id:
                return
            self.owner = ""
            try:
                self.send({"tool": "release", "session_id": session_id})
            except ConnectionError:
                pass

    def call(self, tool: str, arguments: dict, context: dict):
        if context.get("cancelled", {}).get("value"):
            return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
        waited = self.paused
        while self.paused:
            if context.get("cancelled", {}).get("value"):
                return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
            time.sleep(0.1)
        if waited:
            return ToolResult("用户已交还浏览器。页面可能已变化，请先调用 read 重新观察，不要重复之前的点击。", code=CODE_USER_HANDOFF)
        session_id = context["session_id"]
        with self.lock:
            if self.owner and self.owner != session_id:
                return ToolResult("浏览器正在被其他会话使用。", code=CODE_BROWSER_BUSY)
            self.owner = session_id
            request_id = uuid.uuid4().hex
            future = concurrent.futures.Future()
            self.pending[request_id] = future
        try:
            project = context["project"]
            self.send({"request_id": request_id, "session_id": session_id, "project_id": project.project_id,
                       "tool": tool, "arguments": arguments}).result(timeout=5)
            deadline = time.monotonic() + arguments.get("timeout_seconds", 20) + 10
            while True:
                if context.get("cancelled", {}).get("value"):
                    self.release(session_id)
                    return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
                if time.monotonic() >= deadline:
                    self.release(session_id)
                    return ToolResult("浏览器操作超时，结果未知。请重新读取页面确认状态后再操作。", code=CODE_RESULT_UNKNOWN)
                try:
                    response = future.result(timeout=0.1)
                    break
                except concurrent.futures.TimeoutError:
                    pass
            if response.get("error"):
                return ToolResult(response["error"], code=response.get("code", "BROWSER_ERROR"))
            data = response.get("result", {})
            attachments = []
            if encoded := data.pop("image", None):
                image = base64.b64decode(encoded, validate=True)
                if len(image) > 20 * 1024 * 1024 or not image.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("无效的浏览器截图")
                directory = USER_DATA_DIR / "screenshots" / session_id
                directory.mkdir(parents=True, exist_ok=True)
                target = directory / f"{request_id}.png"
                target.write_bytes(image)
                attachments.append({"type": "image", "path": str(target), "name": "网页截图"})
            return ToolResult(json.dumps(data, ensure_ascii=False), attachments=attachments)
        finally:
            with self.lock:
                self.pending.pop(request_id, None)

    def tools(self):
        string = {"type": "string"}
        tab = {"tab_id": string}
        element = {**tab, "snapshot_id": string, "element_id": string}
        definitions = [
            ("tabs", "管理网页标签。list/create/select/close；create可指定url，其他操作提供tab_id。", object_schema({"action": {"enum": ["list", "create", "select", "close"]}, "url": string, **tab}, ["action"])),
            ("navigate", "打开网址或前进、后退、刷新。首次使用可省略tab_id创建标签。", object_schema({**tab, "url": string, "action": {"enum": ["open", "back", "forward", "reload"]}}, ["action"])),
            ("read", "读取指定标签页的可见正文和交互元素，返回 snapshot_id 和元素的 element_id，供 click、input 等后续操作定位。导航或页面变化后重新读取，使用最新的快照和元素编号。", object_schema(tab, ["tab_id"])),
            ("screenshot", "截取网页可见区域，返回图片及尺寸、页面版本。", object_schema(tab, ["tab_id"])),
            ("click", "使用snapshot_id和element_id点击元素；坐标点击提供screenshot_id,x,y。", object_schema({**element, "screenshot_id": string, "x": {"type": "number", "minimum": 0}, "y": {"type": "number", "minimum": 0}}, ["tab_id"])),
            ("input", "填写输入框。提供snapshot_id、element_id、text；replace默认为true。", object_schema({**element, "text": string, "replace": {"type": "boolean"}}, ["tab_id", "snapshot_id", "element_id", "text"])),
            ("key", "按键。key如Enter、Tab、Escape、ArrowDown、a；modifiers可含control/shift/alt/meta。", object_schema({**tab, "key": string, "modifiers": {"type": "array", "items": {"enum": ["control", "shift", "alt", "meta"]}}}, ["tab_id", "key"])),
            ("scroll", "按CSS像素滚动页面或指定元素。", object_schema({**element, "x": {"type": "number"}, "y": {"type": "number"}}, ["tab_id", "y"])),
            ("wait", "等待条件满足。text表示可见文字，url表示地址包含，element表示可见元素的CSS选择器。", object_schema({**tab, "condition": object_schema({"type": {"enum": ["text", "url", "element"]}, "value": string}, ["type", "value"]), "timeout_seconds": {"type": "number", "minimum": 0, "maximum": 60}}, ["tab_id", "condition"])),
        ]
        return [ToolDef(name, description, schema, lambda context, _name=name, **args: self.call(_name, args, context)) for name, description, schema in definitions]
