"""对话 API — SSE 流式输出。"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..agent.loop import AgentRunner, run_agent_in_thread
from ..agent.plan import build_plan_context
from .._backend_ref import get_backend


router = APIRouter()

CONVERSATION_WARNING_TURN = 50


class SendMessageReq(BaseModel):
    text: str


# ---------------------------------------------------------------------------
# 队列 + threading 桥接模式：把 callback 事件转 SSE
# ---------------------------------------------------------------------------

class _EventBridge:
    """把 run_agent_in_thread 的 callback 事件推进线程安全的 queue。"""

    def __init__(self, event_queue: queue.Queue) -> None:
        self.q = event_queue
        self.finished = False
        self.terminal = False

    def _put(self, payload: dict) -> None:
        self.q.put(payload)

    # --- 12 个回调入口（对应 SSE 事件 type） ---
    def cb_thinking_start(self) -> None:
        self._put({"type": "thinking_start"})

    def cb_thinking_delta(self, text: str) -> None:
        self._put({"type": "thinking_delta", "text": text})

    def cb_thinking_end(self) -> None:
        self._put({"type": "thinking_end"})

    def cb_text_start(self) -> None:
        self._put({"type": "text_start"})

    def cb_text_delta(self, text: str) -> None:
        self._put({"type": "text_delta", "text": text})

    def cb_text_end(self) -> None:
        self._put({"type": "text_end"})

    def cb_tool_call_start(self, name: str, tool_call_id: str) -> None:
        self._put({"type": "tool_call_start", "name": name, "tool_call_id": tool_call_id})

    def cb_tool_call(self, name: str, args_json: str, tool_call_id: str) -> None:
        self._put({
            "type": "tool_call",
            "name": name,
            "args_json": args_json,
            "tool_call_id": tool_call_id,
        })

    def cb_tool_result(self, name: str, result: str, tool_call_id: str) -> None:
        self._put({
            "type": "tool_result",
            "name": name,
            "result": result,
            "tool_call_id": tool_call_id,
        })

    def cb_compact_start(self) -> None:
        self._put({"type": "compact_start"})

    def cb_compact_end(self) -> None:
        self._put({"type": "compact_end"})

    def cb_finished(self, final_text: str) -> None:
        self.finished = True
        self.terminal = True
        self._put({"type": "finished", "text": final_text})

    def cb_error(self, err: str) -> None:
        self.terminal = True
        self._put({"type": "error", "error": err})

    def cb_raw(self, event: dict) -> None:
        """直接转发原始事件 dict（供子 Agent 事件转发使用）。"""
        self._put(event)


def _build_callbacks(bridge: _EventBridge) -> dict[str, Any]:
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
        "finished": bridge.cb_finished,
        "error": bridge.cb_error,
        "_raw": bridge.cb_raw,
    }


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

@router.post("/api/sessions/{session_id}/messages")
async def send_message(
    session_id: str,
    req: SendMessageReq,
    request: Request,
) -> StreamingResponse:
    b = get_backend()
    if b.llm is None:
        raise HTTPException(400, "尚未配置模型，请先添加模型")

    text = req.text.strip()
    if not text:
        raise HTTPException(400, "消息内容不能为空")

    # 1. 保存用户消息到 DB
    msg_id = b.memory.record_user_message(session_id, text)

    # 2. 准备 event bridge + callback
    event_queue: queue.Queue = queue.Queue()
    bridge = _EventBridge(event_queue)

    # 用户消息入库回执（先推让前端渲染气泡）
    event_queue.put({"type": "user_message", "message_id": msg_id, "text": text})
    conversation_turn = b.memory.store.sessions.count_user_messages(session_id)

    # 3. 启动 agent
    runner: AgentRunner | None = None

    def _start_agent() -> None:
        nonlocal runner
        try:
            # 构建带 plan 上下文的 system prompt
            system_prompt = b.build_system_prompt()
            current_plan = b.memory.store.plans.get_current_plan(session_id)
            plan_ctx = build_plan_context(current_plan)
            if plan_ctx:
                system_prompt += f"\n\n{plan_ctx}"

            runner = run_agent_in_thread(
                llm=b.llm,
                tools=b.tools,
                memory=b.memory,
                session_id=session_id,
                system_prompt=system_prompt,
                user_input=text,
                callbacks=_build_callbacks(bridge),
                max_turns=None,
            )
            # 注册 runner，供 cancel 接口使用
            with b._runners_lock:
                b._active_runners[session_id] = runner
            if runner._thread:
                runner._thread.join()
            if not bridge.terminal and not runner.is_cancelled():
                b.logger.error(
                    "Agent 线程未发送结束事件: session_id=%s",
                    session_id,
                )
                event_queue.put({
                    "type": "error",
                    "error": "Agent 异常结束，详细信息已写入日志",
                })
            if bridge.finished and conversation_turn == CONVERSATION_WARNING_TURN:
                b.logger.info(
                    "会话达到提示轮次: session_id=%s turn=%s",
                    session_id,
                    conversation_turn,
                )
                event_queue.put({"type": "turn_warning", "turn": conversation_turn})
        except Exception as exc:
            b.logger.exception("Agent 启动失败")
            event_queue.put({"type": "error", "error": str(exc)})
        finally:
            event_queue.put(None)  # 哨兵
            with b._runners_lock:
                cur = b._active_runners.get(session_id)
                if cur is runner:
                    b._active_runners.pop(session_id, None)

    threading.Thread(target=_start_agent, daemon=True).start()

    # 4. SSE 流：从 queue 消费，用 run_in_executor 阻塞等待
    loop = asyncio.get_event_loop()

    async def event_stream():
        try:
            while True:
                ev = await loop.run_in_executor(None, event_queue.get)
                if ev is None:
                    break
                line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                yield line.encode("utf-8")
        except asyncio.CancelledError:
            # 客户端断开 → 尽量取消 agent
            b.logger.warning("SSE 客户端断开: session_id=%s", session_id)
            with b._runners_lock:
                cur = b._active_runners.get(session_id)
            if cur and cur.is_alive():
                try:
                    cur.cancel(timeout=3.0)
                except Exception:
                    b.logger.exception("取消 agent 失败")
            raise
        except Exception:
            b.logger.exception("SSE 流异常: session_id=%s", session_id)
            with b._runners_lock:
                cur = b._active_runners.get(session_id)
            if cur and cur.is_alive():
                try:
                    cur.cancel(timeout=3.0)
                except Exception:
                    b.logger.exception("SSE 异常后取消 agent 失败: session_id=%s", session_id)
            raise

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/sessions/{session_id}/cancel")
def cancel_session(session_id: str) -> dict[str, Any]:
    b = get_backend()
    with b._runners_lock:
        runner = b._active_runners.get(session_id)
    if runner and runner.is_alive():
        try:
            runner.cancel(timeout=3.0)
        except Exception:
            b.logger.exception("取消 agent 失败")
            return {"status": "error"}
        return {"status": "cancelled"}
    return {"status": "nothing"}
