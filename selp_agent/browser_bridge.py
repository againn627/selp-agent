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
from .attachments import store_image_bytes
from .config import USER_DATA_DIR
from .tools.base import ToolDef, ToolResult
from .tools.status import CODE_BROWSER_BUSY, CODE_CANCELLED, CODE_RESULT_UNKNOWN, CODE_USER_HANDOFF

def object_schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _error_code(response: dict) -> str:
    """Electron 侧的可恢复错误只回文字，这里折算成工具状态码，让界面和模型分辨“不是工具坏了”。"""
    if response.get("code"):
        return response["code"]
    message = str(response.get("error") or "")
    if "接管" in message:
        return CODE_USER_HANDOFF
    if "其他任务" in message or "其他会话" in message:
        return CODE_BROWSER_BUSY
    if "超时" in message or "结果未知" in message:
        return CODE_RESULT_UNKNOWN
    return "BROWSER_ERROR"


class BrowserBridge:
    def __init__(self):
        self.socket = None
        self.loop = None
        self.lock = threading.RLock()
        self.pending: dict[str, concurrent.futures.Future] = {}
        # 每条请求配一个 Event：回包到达时立即唤醒等待线程，替代 0.1s 轮询。
        self.pending_events: dict[str, threading.Event] = {}
        # 正在用浏览器的会话。浏览器不再全局互斥：每个会话用自己标签，
        # 这里只记录“哪些会话在用”，便于排查和 release。
        self.owners: set[str] = set()
        # 用户接管只针对某个会话；"" 表示未暂停，"*" 表示对所有会话生效。
        self.paused_session = ""
        self.needs_observation: dict[str, str] = {}

    @property
    def available(self):
        return self.socket is not None

    def held(self, session_id: str) -> bool:
        """当前会话是否被用户接管：别的会话接管不影响自己。"""
        return bool(self.paused_session) and self.paused_session in ("*", session_id)

    def wait_until_resumed(self, session_id: str, cancelled: dict) -> bool:
        """用户接管期间不推进模型或工具，停止任务仍能立即打断等待。"""
        while self.held(session_id):
            if cancelled.get("value"):
                return False
            time.sleep(0.1)
        return not cancelled.get("value", False)

    async def connect(self, socket):
        old = self.socket
        with self.lock:
            # 旧连接可能已经半死（进程被外部结束、网络断了但没收到断开事件），
            # 一条僵死连接不能永久占位把新窗口/mac 都拒在门外，新连接直接接管。
            self.socket, self.loop = socket, asyncio.get_running_loop()
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("内置浏览器连接已重建"))
            for wake in self.pending_events.values():
                wake.set()
        if old is not None and old is not socket:
            try:
                await old.close(code=1000)
            except Exception:
                pass
        try:
            while True:
                message = await socket.receive_json()
                if message.get("event") == "control":
                    paused = bool(message.get("paused"))
                    self.paused_session = str(message.get("session_id") or "*") if paused else ""
                    if paused:
                        with self.lock:
                            for session_id in self.owners if self.paused_session == "*" else [self.paused_session]:
                                self.needs_observation[session_id] = uuid.uuid4().hex
                    continue
                request_id = message.get("request_id")
                with self.lock:
                    future = self.pending.get(request_id)
                    wake = self.pending_events.get(request_id)
                if future and not future.done():
                    future.set_result(message)
                if wake:
                    wake.set()
        except WebSocketDisconnect:
            pass
        finally:
            with self.lock:
                # 只有自己还是当前连接时才清理：旧连接的断开不能抹掉新连接的归属。
                if self.socket is socket:
                    self.socket = None
                    self.owners.clear()
                    self.paused_session = ""
                    for future in self.pending.values():
                        if not future.done():
                            future.set_exception(ConnectionError("内置浏览器连接已断开"))
                    for wake in self.pending_events.values():
                        wake.set()

    def send(self, message):
        if not self.socket or not self.loop:
            raise ConnectionError("内置浏览器未连接，请使用桌面应用")
        return asyncio.run_coroutine_threadsafe(self.socket.send_json(message), self.loop)

    def release(self, session_id):
        with self.lock:
            released = session_id in self.owners
            self.owners.discard(session_id)
            self.needs_observation.pop(session_id, None)
            # 接管开关跟着会话走：这个会话结束时必须复位，否则下次同一个会话的工具
            # 会一直卡在“等用户交还”上。
            cleared = self.paused_session in ("*", session_id) and self.paused_session != ""
            if cleared:
                self.paused_session = ""
        if not (released or cleared):
            return
        try:
            # 没进过 owners 也要通知：工具可能一直在等用户交还，从没发过命令。
            self.send({"tool": "release", "session_id": session_id, "clear_pause": cleared})
        except (ConnectionError, concurrent.futures.TimeoutError):
            pass

    def call(self, tool: str, arguments: dict, context: dict):
        if context.get("cancelled", {}).get("value"):
            return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
        waited = self.held(context["session_id"])
        if not self.wait_until_resumed(context["session_id"], context.get("cancelled", {})):
            return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
        if waited:
            return ToolResult("用户已交还浏览器。页面可能已变化，请先调用 read 重新观察，不要重复之前的点击。", code=CODE_USER_HANDOFF)
        session_id = context["session_id"]
        # 带 observe 回执的动作也会观察页面，接管后要让模型重新观察再操作。
        observing = tool in ("read", "screenshot") or bool(arguments.get("observe"))
        with self.lock:
            observation_version = self.needs_observation.get(session_id)
            needs_observation = observation_version is not None
        if needs_observation and not observing and not (tool == "tabs" and arguments.get("action") == "list"):
            return ToolResult("用户已交还浏览器，原操作未执行。请先 read 或 screenshot 重新观察当前页面。", code=CODE_USER_HANDOFF)
        with self.lock:
            self.owners.add(session_id)
            request_id = uuid.uuid4().hex
            future = concurrent.futures.Future()
            wake = threading.Event()
            self.pending[request_id] = future
            self.pending_events[request_id] = wake
        try:
            project = context["project"]
            try:
                self.send({"request_id": request_id, "session_id": session_id, "project_id": project.project_id,
                           "tool": tool, "arguments": arguments}).result(timeout=5)
            except concurrent.futures.TimeoutError:
                # 发送排队超时：命令可能已经发出去了，不能当没发生。
                self.release(session_id)
                return ToolResult("浏览器连接响应超时，结果未知。请重新读取页面确认状态后再操作。", code=CODE_RESULT_UNKNOWN)
            deadline = time.monotonic() + arguments.get("timeout_seconds", 20) + 10
            # 回包到达即 set()，这里最长等 0.1s 是为了周期性检查取消/接管/超时；
            # 正常回包会立刻唤醒，不再像轮询那样平均白等 50ms。
            while not wake.wait(timeout=0.1):
                if context.get("cancelled", {}).get("value"):
                    self.release(session_id)
                    return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
                if self.held(session_id):
                    if not self.wait_until_resumed(session_id, context.get("cancelled", {})):
                        self.release(session_id)
                        return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
                    return ToolResult("用户已交还浏览器。原操作已中断，请先重新观察页面，不要重复旧操作。", code=CODE_USER_HANDOFF)
                if time.monotonic() >= deadline:
                    self.release(session_id)
                    return ToolResult("浏览器操作超时，结果未知。请重新读取页面确认状态后再操作。", code=CODE_RESULT_UNKNOWN)
            response = future.result()
            if response.get("error"):
                if _error_code(response) == CODE_USER_HANDOFF:
                    if not self.wait_until_resumed(session_id, context.get("cancelled", {})):
                        return ToolResult("浏览器操作已取消", code=CODE_CANCELLED)
                return ToolResult(response["error"], code=_error_code(response))
            data = response.get("result", {})
            if observing:
                with self.lock:
                    # 观察过程中又发生接管时，这次结果不能覆盖新的观察要求。
                    if self.needs_observation.get(session_id) == observation_version:
                        self.needs_observation.pop(session_id, None)
            attachments = []
            if encoded := data.pop("image", None):
                image = base64.b64decode(encoded, validate=True)
                if len(image) > 20 * 1024 * 1024 or not image.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("无效的浏览器截图")
                # 与粘贴图片、read_image 共用 attachments/ 去重落盘，
                # 稳定路径直接写进工具回执，模型不必再去临时目录找截图文件。
                target = store_image_bytes(image, ".png")
                data["screenshot_path"] = str(target)
                attachments.append({"type": "image", "path": str(target), "name": "网页截图"})
            return ToolResult(json.dumps(data, ensure_ascii=False), attachments=attachments)
        finally:
            with self.lock:
                self.pending.pop(request_id, None)
                self.pending_events.pop(request_id, None)

    def tools(self):
        string = {"type": "string"}
        tab = {"tab_id": string}
        element = {**tab, "snapshot_id": string, "element_id": string}
        definitions = [
            ("tabs", "管理网页标签。list/create/select/close；create可指定url，其他操作提供tab_id。", object_schema({"action": {"enum": ["list", "create", "select", "close"]}, "url": string, **tab}, ["action"])),
            ("navigate", "打开网址或前进、后退、刷新。首次使用可省略tab_id创建标签。", object_schema({**tab, "url": string, "action": {"enum": ["open", "back", "forward", "reload"]}}, ["action"])),
            ("read", "读取指定标签页。mode默认interactive只返回可交互元素（省token），full返回正文和元素，text只返回正文；selector可限定页面区域，max_chars限制正文长度，max_elements限制元素数，delta=true只返回相对上次观察的变化。返回 snapshot_id、observe_token 和元素 element_id，供后续操作定位。导航或页面变化后重新读取。", object_schema({**tab, "mode": {"enum": ["interactive", "full", "text"]}, "selector": string, "max_chars": {"type": "number", "minimum": 0}, "max_elements": {"type": "number", "minimum": 1}, "delta": {"type": "boolean"}}, ["tab_id"])),
            ("screenshot", "通过 CDP 截取当前页面视口，返回图片、实际宽高、screenshot_id 和已落盘的 screenshot_path（可直接用 Markdown 图片语法引用给用户）。用户调整尺寸、导航或滚动后旧截图坐标失效，坐标点击前需重新截图；优先使用 read 返回的元素定位。", object_schema(tab, ["tab_id"])),
            ("click", "使用snapshot_id和element_id点击元素；坐标点击提供screenshot_id,x,y。可传 observe='interactive'/'full'/'text' 直接返回操作后的页面变化，配合 read 返回的 observe_token 可校验基准未过期。", object_schema({**element, "screenshot_id": string, "x": {"type": "number", "minimum": 0}, "y": {"type": "number", "minimum": 0}, "observe": {"enum": ["interactive", "full", "text"]}, "observe_token": string}, ["tab_id"])),
            ("input", "批量填写输入框。提供snapshot_id和items数组，每项含element_id、text、可选replace(默认true)。一次调用可填多个字段，比逐个填写快得多。可传 observe 和 observe_token 获取操作后的页面变化。", object_schema({**tab, "snapshot_id": string, "items": {"type": "array", "items": object_schema({"element_id": string, "text": string, "replace": {"type": "boolean"}}, ["element_id", "text"]), "minItems": 1}, "observe": {"enum": ["interactive", "full", "text"]}, "observe_token": string}, ["tab_id", "snapshot_id", "items"])),
            ("key", "按键。key如Enter、Tab、Escape、ArrowDown、a；modifiers可含control/shift/alt/meta。可传 observe 和 observe_token 获取操作后的页面变化。", object_schema({**tab, "key": string, "modifiers": {"type": "array", "items": {"enum": ["control", "shift", "alt", "meta"]}}, "observe": {"enum": ["interactive", "full", "text"]}, "observe_token": string}, ["tab_id", "key"])),
            ("scroll", "按CSS像素滚动页面或指定元素。", object_schema({**element, "x": {"type": "number"}, "y": {"type": "number"}}, ["tab_id", "y"])),
            ("wait", "等待条件满足。text表示可见文字，url表示地址包含，element表示可见元素的CSS选择器。", object_schema({**tab, "condition": object_schema({"type": {"enum": ["text", "url", "element"]}, "value": string}, ["type", "value"]), "timeout_seconds": {"type": "number", "minimum": 0, "maximum": 60}}, ["tab_id", "condition"])),
        ]
        return [ToolDef(name, description, schema, lambda context, _name=name, **args: self.call(_name, args, context)) for name, description, schema in definitions]
