"""Project-bound agent execution with SSE event delivery."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from ..config import USER_DATA_DIR
from ..llm.vision import IMAGE_EXTENSIONS, MAX_IMAGE_BYTES
import json
import queue
import threading
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Literal

from .._backend_ref import get_backend
from ..agent.loop import AgentRunner, run_agent_in_thread
from ..agent.plan import build_plan_context
from ..change_tracking import ChangeRecorder


router = APIRouter()


class Attachment(BaseModel):
    type: Literal["image", "file", "directory"]
    path: str
    name: str = ""


class SendMessageReq(BaseModel):
    text: str
    attachments: list[Attachment] = Field(default_factory=list, max_length=30)


class _EventBridge:
    def __init__(self, event_queue: queue.Queue, run_id: str, project_id: str, session_id: str) -> None:
        self.q = event_queue
        self.run_id = run_id
        self.project_id = project_id
        self.session_id = session_id
        self.finished = False
        self.terminal = False
        self.error_text = ""

    def _put(self, payload: dict) -> None:
        self.q.put({
            "run_id": self.run_id,
            "project_id": self.project_id,
            "session_id": self.session_id,
            **payload,
        })

    def cb_thinking_start(self): self._put({"type": "thinking_start"})
    def cb_thinking_delta(self, text): self._put({"type": "thinking_delta", "text": text})
    def cb_thinking_end(self): self._put({"type": "thinking_end"})
    def cb_text_start(self): self._put({"type": "text_start"})
    def cb_text_delta(self, text): self._put({"type": "text_delta", "text": text})
    def cb_text_end(self): self._put({"type": "text_end"})
    def cb_tool_call_start(self, name, tool_call_id):
        self._put({"type": "tool_call_start", "name": name, "tool_call_id": tool_call_id})
    def cb_tool_call(self, name, args_json, tool_call_id):
        self._put({"type": "tool_call", "name": name, "args_json": args_json, "tool_call_id": tool_call_id})
    def cb_tool_result(self, name, result, tool_call_id):
        self._put({"type": "tool_result", "name": name, "result": result, "tool_call_id": tool_call_id})
    def cb_compact_start(self): self._put({"type": "compact_start"})
    def cb_compact_end(self): self._put({"type": "compact_end"})

    def cb_usage(self, prompt_tokens: int, cached_tokens: int | None) -> None:
        backend = get_backend()
        try:
            backend.store.sessions.record_usage(self.session_id, prompt_tokens, cached_tokens)
        except Exception:
            backend.logger.exception("保存模型缓存统计失败: session_id=%s", self.session_id)
        self._put({"type": "usage", "prompt_tokens": prompt_tokens, "cached_tokens": cached_tokens})

    def cb_finished(self, text: str) -> None:
        self.finished = True
        self.terminal = True
        self._put({"type": "finished", "text": text})

    def cb_error(self, error: str) -> None:
        self.error_text = error
        self.terminal = True
        self._put({"type": "error", "error": error})

    def cb_raw(self, event: dict) -> None:
        self._put(event)


def _callbacks(bridge: _EventBridge) -> dict[str, Any]:
    return {
        "thinking_start": bridge.cb_thinking_start,
        "thinking_delta": bridge.cb_thinking_delta,
        "thinking_end": bridge.cb_thinking_end,
        "text_start": bridge.cb_text_start,
        "text_delta": bridge.cb_text_delta,
        "text_end": bridge.cb_text_end,
        "tool_call_start": bridge.cb_tool_call_start,
        "tool_call": bridge.cb_tool_call,
        "tool_result": bridge.cb_tool_result,
        "compact_start": bridge.cb_compact_start,
        "compact_end": bridge.cb_compact_end,
        "usage": bridge.cb_usage,
        "finished": bridge.cb_finished,
        "error": bridge.cb_error,
        "_raw": bridge.cb_raw,
    }


@router.post("/api/sessions/{session_id}/messages")
async def send_message(session_id: str, req: SendMessageReq) -> StreamingResponse:
    backend = get_backend()
    for item in req.attachments:
        source = Path(item.path).expanduser().resolve()
        if not source.exists():
            raise HTTPException(400, f"附件不存在：{source.name}")
        item.name = item.name or source.name
        if source.suffix.lower() in IMAGE_EXTENSIONS and source.is_file():
            if source.stat().st_size > MAX_IMAGE_BYTES:
                raise HTTPException(400, "图片不能超过20MB")
            image = source.read_bytes()
            directory = USER_DATA_DIR / "attachments"
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / f"{hashlib.sha256(image).hexdigest()}{source.suffix.lower()}"
            if not target.exists():
                target.write_bytes(image)
            item.path, item.type = str(target), "image"
    text = req.text.strip()
    if not text and not req.attachments:
        raise HTTPException(400, "消息内容不能为空")
    try:
        run = backend.create_run(session_id)
    except ValueError as exc:
        raise HTTPException(409 if "正在运行" in str(exc) else 400, str(exc)) from exc

    try:
        payload = {"parts": [item.model_dump() for item in req.attachments]}
        message_id = run.memory.record_user_message(session_id, text, payload)
        # 新一轮请求开始后，旧上下文值只保留在前端暂时展示；完成后由实际 usage 或估算值覆盖。
        run.memory.store.sessions.invalidate_context_tokens(session_id)
    except Exception:
        backend.run_manager.finish(run.run_id, "error", "保存用户消息失败")
        raise

    event_queue: queue.Queue = queue.Queue()
    bridge = _EventBridge(event_queue, run.run_id, run.project.project_id, session_id)
    bridge._put({"type": "user_message", "message_id": message_id, "text": text, "payload": payload})

    def start_agent() -> None:
        runner: AgentRunner | None = None
        recorder = ChangeRecorder()
        run.memory.change_recorder = recorder
        status = "completed"
        error = ""
        try:
            system_prompt = backend.build_system_prompt(run)
            plan = run.memory.store.plans.get_current_plan(session_id)
            if plan_context := build_plan_context(plan):
                system_prompt += f"\n\n{plan_context}"
            runner = run_agent_in_thread(
                llm=run.llm,
                llm_factory=run.llm_factory,
                tools=run.tools,
                memory=run.memory,
                session_id=session_id,
                system_prompt=system_prompt,
                user_input=text,
                callbacks=_callbacks(bridge),
                max_turns=None,
            )
            backend.run_manager.attach(run, runner)
            if runner._thread:
                runner._thread.join()
            if runner.is_cancelled():
                status = "cancelled"
                bridge._put({"type": "cancelled"})
            elif not bridge.terminal:
                status = "error"
                error = "Agent 异常结束，未收到结束事件"
                bridge.cb_error(error)
            elif bridge.error_text:
                status = "error"
                error = bridge.error_text
        except Exception as exc:
            status = "error"
            error = str(exc)
            backend.logger.exception("Agent 启动失败")
            bridge.cb_error(error)
        finally:
            try:
                changes, partial = recorder.finish()
                backend.store.changes.save(run.run_id, session_id, message_id, changes, partial)
                bridge._put({"type": "changes_updated"})
            except Exception:
                backend.logger.exception("文件变更记录失败: run_id=%s", run.run_id)
            backend.browser.release(session_id)
            backend.run_manager.finish(run.run_id, status, error)
            event_queue.put(None)

    threading.Thread(target=start_agent, name=f"run-{run.run_id[:8]}", daemon=True).start()
    loop = asyncio.get_running_loop()

    async def event_stream():
        try:
            while True:
                event = await loop.run_in_executor(None, event_queue.get)
                if event is None:
                    break
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
        except asyncio.CancelledError:
            backend.logger.info("SSE 客户端断开，后台任务继续: run_id=%s", run.run_id)
            raise

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Run-Id": run.run_id},
    )


@router.post("/api/sessions/{session_id}/cancel")
def cancel_session(session_id: str) -> dict[str, Any]:
    try:
        manager = get_backend().run_manager
        cancelled = manager.cancel_session(session_id)
        stopping = manager.is_running(session_id)
    except Exception:
        get_backend().logger.exception("取消 Agent 失败")
        return {"status": "error"}
    return {"status": "cancelled" if cancelled else ("stopping" if stopping else "nothing")}
