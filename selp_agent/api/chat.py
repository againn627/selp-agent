"""Idempotent task commands; all clients consume the durable session sync stream."""

from __future__ import annotations

from pathlib import Path
from contextlib import contextmanager
from ..attachments import AttachmentError, store_image
from ..async_io import OperationCancelled
from ..llm.vision import IMAGE_EXTENSIONS
from ..llm.vision_image import MAX_IMAGES_PER_MESSAGE
import json
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Literal

from .._backend_ref import get_backend
from ..agent.loop import AgentRunner, run_agent_in_thread
from ..agent.plan import build_plan_context, plan_needs_reset
from ..change_tracking import ChangeRecorder
from ..global_events import bus as events



router = APIRouter()


class Attachment(BaseModel):
    type: Literal["image", "file", "directory"]
    path: str
    name: str = ""


class MessageQuote(BaseModel):
    """offset/end 为正文中引用标签的码点范围，anchor 为页面选区偏移。"""
    id: str
    offset: int = Field(ge=0)
    end: int = Field(gt=0)
    selected_text: str = Field(min_length=1)
    anchor_start: int = Field(ge=0)
    anchor_end: int = Field(ge=0)
    session_id: str | None = None
    message_id: str | None = Field(default=None, pattern=r"^[0-9]{1,18}$")
    target_path: str | None = None
    source_mode: bool | None = None
    start_line: int | None = Field(default=None, ge=1)
    start_column: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    end_column: int | None = Field(default=None, ge=1)


class SendMessageReq(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    text: str
    quotes: list[MessageQuote] = Field(default_factory=list)
    attachments: list[Attachment] = Field(default_factory=list, max_length=MAX_IMAGES_PER_MESSAGE)


class TargetReq(BaseModel):
    run_id: str
    attempt_no: int = Field(ge=1)


class RetryReq(TargetReq):
    request_id: str = Field(min_length=1, max_length=128)


class SupplementReq(TargetReq):
    request_id: str = Field(min_length=1, max_length=128)
    text: str = ""
    quotes: list[MessageQuote] = Field(default_factory=list)
    attachments: list[Attachment] = Field(default_factory=list, max_length=MAX_IMAGES_PER_MESSAGE)


def _prepare_attachments(items: list[Attachment]) -> list[dict]:
    """校验附件并把图片转存到聊天附件目录。"""
    for item in items:
        source = Path(item.path).expanduser().resolve()
        if not source.exists():
            raise HTTPException(400, f"附件不存在：{source.name}")
        item.name = item.name or source.name
        if source.suffix.lower() in IMAGE_EXTENSIONS and source.is_file():
            try:
                item.path, item.type = str(store_image(source)), "image"
            except AttachmentError as exc:
                raise HTTPException(400, str(exc)) from exc
    return [item.model_dump() for item in items]


class _EventBridge:
    def __init__(self, run_id: str, project_id: str, session_id: str,
                 model_ref: str = "", run=None) -> None:
        self.run_id = run_id
        self.project_id = project_id
        self.session_id = session_id
        self.model_ref = model_ref or ""
        self.run = run
        self.finished = False
        self.terminal = False
        self.error_text = ""
        self.system_prompt = ""
        self.user_input = ""
        self.usage_recorded = False

    @staticmethod
    def _split_model_ref(ref: str) -> tuple[str | None, str | None]:
        """create_llm_factory 的 model_id 形如 'provider:model'。"""
        if not ref:
            return None, None
        head, sep, tail = ref.partition(":")
        return (head or None, tail or None) if sep else (None, ref)

    def _put(self, payload: dict) -> None:
        event = {
            "run_id": self.run_id,
            "project_id": self.project_id,
            "session_id": self.session_id,
            **payload,
        }
        # Content is persisted with its stable message id by MemoryManager/LiveMessages.
        # Only non-content signals enter this channel; clients never build content from callbacks.
        if payload.get("type") in {"thinking_start", "thinking_delta", "thinking_end", "text_start", "text_delta", "text_end", "tool_call_start", "tool_call", "tool_result"}:
            return
        backend = get_backend()
        if self.run and backend.run_manager._runs.get(self.run_id) is not self.run:
            return
        if payload.get("type") == "sub_agent_start":
            with backend.store.transaction() as conn:
                row = conn.execute("SELECT id FROM messages WHERE session_id=? AND tool_call_id=? AND kind='tool_call'", (self.session_id, payload.get("parent_tool_call_id"))).fetchone()
                if row:
                    conn.execute("UPDATE messages SET sub_session_id=? WHERE id=?", (payload["sub_session_id"], row[0]))
                    backend.store.sync.message(conn, row[0])
        if payload.get("type") == "sub_agent_end":
            with backend.store.transaction() as conn:
                row = conn.execute("SELECT id FROM messages WHERE session_id=? AND tool_call_id=? AND kind='tool_call'",
                                   (self.session_id, payload.get("parent_tool_call_id"))).fetchone()
                if row:
                    backend.store.sync.message(conn, row[0])
        # Sub-agent text/tool callbacks also have authoritative sub_messages mutations.
        if payload.get("source") == "sub_agent":
            return
        backend.store.sync.emit(self.session_id, {"type": "signal", "signal": {**event, "attempt_no": self.run.attempt_no if self.run else 1}})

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
    def cb_tool_result(self, name, result, tool_call_id, code="OK", attachments=None):
        self._put({"type": "tool_result", "name": name, "result": result, "tool_call_id": tool_call_id,
                   "code": code, "attachments": attachments or []})
    def cb_compact_start(self): self._put({"type": "compact_start"})
    def cb_compact_end(self): self._put({"type": "compact_end"})

    def cb_usage(self, prompt_tokens: int, cached_tokens: int | None) -> None:
        # 旧版兼容回调：只维护 sessions 表的缓存统计字段。
        # SSE usage 事件统一由 cb_usage_detail 发送一次（带全字段），
        # 这里若再推一次会让前端把同一笔 token 累加两遍（显示翻倍）。
        backend = get_backend()
        try:
            backend.store.sessions.record_usage(self.session_id, prompt_tokens, cached_tokens)
        except Exception:
            backend.logger.exception("保存模型缓存统计失败: session_id=%s", self.session_id)

    def record_usage(
        self,
        info: dict,
        scene: str = "chat",
        owner_key: str | None = None,
        run_id: str | None = None,
        push_sse: bool = False,
        model_ref: str | None = None,
        extra: dict | None = None,
    ) -> None:
        """把一次模型用量记入账本（按 scene+owner_key 幂等累加）。

        子 Agent 复用这个 sink：scene='sub_agent'、owner_key=子 agent 实例 id、
        run_id=父轮，单独成条；push_sse=False 避免前端把子 Agent 的 token
        再累加到主轮图标上。
        """
        backend = get_backend()
        prompt_tokens = info.get("prompt_tokens")
        cached_tokens = info.get("cached_tokens")
        completion_tokens = info.get("completion_tokens")
        if push_sse:
            # 只有主轮 usage 推给前端（含 run_id 由 _put 补齐）。
            self._put({
                "type": "usage",
                "prompt_tokens": prompt_tokens,
                "cached_tokens": cached_tokens,
                "completion_tokens": completion_tokens,
            })
        if not isinstance(prompt_tokens, int) or prompt_tokens <= 0:
            return
        if push_sse:
            self.usage_recorded = True
        try:
            provider_id, model_id = self._split_model_ref(model_ref if model_ref is not None else self.model_ref)
            started_at = getattr(self.run, "started_at", None) if self.run else None
            breakdown: dict = {}
            # 上下文拆分只对主轮有意义（子 Agent/后台任务的拆分快照无意义）。
            if scene == "chat":
                memory = getattr(self.run, "memory", None) if self.run else None
                estimator = getattr(memory, "estimate_context_breakdown", None) if memory else None
                if callable(estimator):
                    breakdown = estimator(self.session_id, self.system_prompt, self.user_input)
            backend.store.usage.record(
                run_id=run_id if run_id is not None else self.run_id,
                session_id=self.session_id,
                project_id=self.project_id,
                provider_id=provider_id,
                model_id=model_id,
                started_at=started_at if isinstance(started_at, (int, float)) else time.time(),
                prompt_tokens=prompt_tokens,
                cached_tokens=cached_tokens,
                completion_tokens=completion_tokens or 0,
                system_prompt_tokens=breakdown.get("system_prompt_tokens"),
                history_tokens=breakdown.get("history_tokens"),
                tools_tokens=breakdown.get("tools_tokens"),
                input_user_tokens=breakdown.get("input_user_tokens"),
                scene=scene,
                owner_key=owner_key or (f"{self.run_id}:{self.run.attempt_no}" if scene == "chat" and self.run else None),
                extra=extra,
            )
        except Exception:
            backend.logger.exception("保存 token 用量失败: scene=%s owner=%s", scene, owner_key or self.run_id)

    def cb_usage_detail(self, info: dict) -> None:
        """主轮完整用量：推 SSE + 记入 chat 账。"""
        self.record_usage(info, scene="chat", push_sse=True)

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
        "usage_detail": bridge.cb_usage_detail,
        "finished": bridge.cb_finished,
        "error": bridge.cb_error,
        "_raw": bridge.cb_raw,
        # 内部下沉给子 Agent：单独记账（scene=sub_agent，run_id=父轮），不推 SSE。
        "_record_usage": bridge.record_usage,
        "_parent_run_id": bridge.run_id,
    }


def _stream_run(
    backend,
    run,
    session_id: str,
    text: str,
    message_id: int,
    user_event: dict | None,
) -> dict:
    """启动 Agent 并把事件流回给前端。

    user_event 为 None 表示本条 SSE 不新增用户消息（重试沿用已有的一轮），
    此时 text 为空，模型直接接着上一次失败前落库的上下文继续请求。
    """
    events.publish("run.started", session_id=session_id, run_id=run.run_id)
    bridge = _EventBridge(
        run.run_id, run.project.project_id, session_id,
        model_ref=getattr(run, "model_id", ""), run=run,
    )
    bridge.user_input = text
    if user_event is not None:
        bridge._put({"type": "user_message", "message_id": message_id, **user_event})
        events.publish("message.created", session_id=session_id, message_id=message_id)

    # 补充消息与当前 SSE 流共用同一队列；落库在交付那一刻发生，保证 DB 顺序
    # 等于模型实际看到的顺序。
    def _record_supplement(supplement_text, supplement_attachments, created_at, request_id, quotes):
        message_id = run.memory._insert_message(
            session_id=session_id, role="user", content=supplement_text, attachments=supplement_attachments, kind="supplement",
            created_at=created_at, client_request_id=request_id, quotes=quotes,
        )
        # 补充落库后补发全局事件：会话级 SSE 只推给正看着该会话的订阅者，
        # 覆盖不到"另一端打开着但没订阅本轮流"的情况；全局事件让两端都能
        # 用 DB 快照收敛出这条补充，与发送主消息走同一套通知。
        # 全局事件只是失效通知，丢了也无妨，不影响落库结果。
        try:
            events.publish("message.created", session_id=session_id, message_id=message_id)
        except Exception:
            pass
        return message_id

    run.supplements.configure(
        emit=bridge.cb_raw,
        record=_record_supplement,
    )

    def start_agent() -> None:
        runner: AgentRunner | None = None
        recorder = ChangeRecorder(backend.store, run.run_id)
        run.memory.change_recorder = recorder
        status = "completed"
        error = ""
        try:
            if run.cancel_requested:
                raise OperationCancelled()
            system_prompt = backend.build_system_prompt(run)
            bridge.system_prompt = system_prompt
            plan = run.memory.store.plans.get_current_plan(session_id)
            if plan_needs_reset(plan):
                # 自动收尾会保留指针供本轮复活；新一轮开始时清掉，避免旧计划影响新任务。
                run.memory.store.plans.set_current_plan(session_id, None)
                plan = None
            if plan_context := build_plan_context(plan):
                system_prompt += f"\n\n{plan_context}"
            if run.cancel_requested:
                raise OperationCancelled()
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
                supplements=run.supplements,
            )
            backend.run_manager.attach(run, runner)
            if runner._thread:
                runner._thread.join()
            if runner.is_cancelled() or run.cancel_requested:
                status = "cancelled"
                bridge._put({"type": "cancelled"})
            elif not bridge.terminal:
                status = "error"
                error = "Agent 异常结束，未收到结束事件"
                bridge.cb_error(error)
            elif bridge.error_text:
                status = "error"
                error = bridge.error_text
        except OperationCancelled:
            status = "cancelled"
        except Exception as exc:
            status = "error"
            error = str(exc)
            backend.logger.exception("Agent 启动失败")
            bridge.cb_error(error)
        finally:
            run.memory.live.close()
            try:
                changes, partial = recorder.finish()
                backend.store.changes.save(run.run_id, session_id, message_id, changes, partial)
                bridge._put({"type": "changes_updated"})
            except Exception:
                backend.logger.exception("文件变更记录失败: run_id=%s", run.run_id)
            # 模型未返回 usage 也要给本轮留一条账（token 记 0、状态标注），
            # 保证「每一轮都能查到」；有真账时不重复记。
            if not bridge.usage_recorded:
                try:
                    provider_id, model_id = bridge._split_model_ref(bridge.model_ref)
                    backend.store.usage.record(
                        run_id=run.run_id,
                        owner_key=f"{run.run_id}:{run.attempt_no}",
                        session_id=session_id,
                        project_id=run.project.project_id,
                        provider_id=provider_id,
                        model_id=model_id,
                        started_at=getattr(run, "started_at", time.time()),
                        prompt_tokens=0,
                        cached_tokens=0,
                        completion_tokens=0,
                        status="estimated",
                        extra={"reason": "模型未返回 usage"},
                    )
                except Exception:
                    backend.logger.exception("用量兜底记账失败: run_id=%s", run.run_id)
            # 失败原因落库：会话重载、轮询刷新后界面仍能显示，而不是只剩“执行失败”。
            if status == "error" and error:
                try:
                    run.memory.record_error_message(session_id, error)
                except Exception:
                    backend.logger.exception("保存失败原因失败: run_id=%s", run.run_id)
            # Cleanup failure must not prevent the authoritative terminal mutation.
            try:
                backend.browser.release(session_id)
            except Exception:
                backend.logger.exception("浏览器占用清理失败: session_id=%s", session_id)
            # run 结束后未交付的补充一律丢弃并通知前端；reason 让前端区分
            # “已完成，补充未生效”和“已停止/出错，补充被丢弃”。必须先于 finish，
            # 否则 run 已从会话索引中移除，拿不到队列。
            backend.run_manager.reject_pending_supplements(
                session_id,
                status if status in ("completed", "cancelled", "error") else "cancelled",
            )
            backend.run_manager.finish(run.run_id, status, error, attempt_no=run.attempt_no)
            events.publish(
                "run.finished" if status == "completed" else ("run.cancelled" if status == "cancelled" else "run.error"),
                session_id=session_id, run_id=run.run_id, status=status, error=error,
            )


    threading.Thread(target=start_agent, name=f"run-{run.run_id[:8]}", daemon=True).start()
    return {"run_id": run.run_id, "attempt_no": run.attempt_no, "message_id": message_id}


def _saved_command(backend, session_id, request_id, operation):
    row = backend.store.fetchone("SELECT operation, response FROM session_commands WHERE session_id=? AND request_id=?", (session_id, request_id))
    if row:
        if row["operation"] != operation:
            raise HTTPException(409, "请求 ID 已用于其他操作")
        return json.loads(row["response"])
    return None


def _save_command(backend, session_id, request_id, operation, result):
    backend.store.execute("INSERT INTO session_commands VALUES (?, ?, ?, ?)", (session_id, request_id, operation, json.dumps(result)))


@router.post("/api/sessions/{session_id}/messages")
def send_message(session_id: str, req: SendMessageReq) -> dict:
    backend = get_backend()
    with backend.run_manager._lock:
        if saved := _saved_command(backend, session_id, req.request_id, "send"):
            return saved
        attachments = _prepare_attachments(req.attachments)
        text = req.text.strip()
        if not text and not attachments:
            raise HTTPException(400, "消息内容不能为空")
        run = None
        try:
            with backend.store.transaction():
                run = backend.create_run(session_id)
                message_id = run.memory._insert_message(session_id=session_id, role="user", kind="user", content=text,
                                                       attachments=attachments, client_request_id=req.request_id,
                                                       quotes=[q.model_dump() for q in req.quotes])
                result = {"run_id": run.run_id, "attempt_no": run.attempt_no, "message_id": message_id}
                _save_command(backend, session_id, req.request_id, "send", result)
        except Exception as exc:
            if run:
                backend.run_manager._runs.pop(run.run_id, None)
                backend.run_manager._by_session.pop(session_id, None)
            if isinstance(exc, ValueError):
                raise HTTPException(409, str(exc)) from exc
            raise
        run.memory.store.sessions.invalidate_context_tokens(session_id)
        _stream_run(backend, run, session_id, text, message_id, {"text": text, "attachments": attachments})
        return result


@router.post("/api/sessions/{session_id}/retry")
def retry_session(session_id: str, req: RetryReq) -> dict:
    backend = get_backend()
    with backend.run_manager._lock:
        if saved := _saved_command(backend, session_id, req.request_id, "retry"):
            return saved
        last_user = backend.store.sessions.get_last_user_message(session_id)
        previous = backend.store.fetchone("SELECT * FROM runs WHERE id=? AND session_id=?", (req.run_id, session_id))
        if not last_user or last_user["run_id"] != req.run_id or not previous or previous["status"] not in ("error", "cancelled") or previous["attempt_no"] != req.attempt_no:
            raise HTTPException(409, "任务已变化，请刷新后重试")
        run = None
        try:
            with backend.store.transaction():
                run = backend.create_run(session_id, resume_run_id=req.run_id)
                backend.store.sessions.drop_last_error_message(session_id)
                result = {"run_id": run.run_id, "attempt_no": run.attempt_no, "message_id": last_user["id"]}
                _save_command(backend, session_id, req.request_id, "retry", result)
        except Exception as exc:
            if run:
                backend.run_manager._runs.pop(run.run_id, None)
                backend.run_manager._by_session.pop(session_id, None)
            if isinstance(exc, ValueError):
                raise HTTPException(409, str(exc)) from exc
            raise
        _stream_run(backend, run, session_id, "", last_user["id"], None)
        return result


@contextmanager
def _target(session_id: str, req: TargetReq):
    backend = get_backend()
    with backend.run_manager._lock:
        run = backend.run_manager._runs.get(req.run_id)
        if not run or run.session_id != session_id or run.attempt_no != req.attempt_no:
            raise HTTPException(409, "任务已变化，本次操作未执行")
        yield backend, run


@router.post("/api/sessions/{session_id}/supplement")
def supplement_message(session_id: str, req: SupplementReq) -> dict[str, Any]:
    backend = get_backend()
    with backend.run_manager._lock:
        if saved := _saved_command(backend, session_id, req.request_id, "supplement"):
            return saved
        with _target(session_id, req):
            text = req.text.strip()
            if not text and not req.attachments:
                raise HTTPException(400, "补充内容不能为空")
            attachments = _prepare_attachments(req.attachments)
            item = backend.run_manager.supplement(session_id, text, attachments, req.request_id,
                                                  quotes=[q.model_dump() for q in req.quotes])
            if item is None:
                raise HTTPException(409, "当前没有正在运行的任务")
            result = {"status": "queued", "id": item["id"]}
            _save_command(backend, session_id, req.request_id, "supplement", result)
            return result


@router.delete("/api/sessions/{session_id}/supplement/{item_id}")
def withdraw_supplement(session_id: str, item_id: str) -> dict[str, Any]:
    """生效前撤回补充；已被模型采用则拒绝。"""
    if not get_backend().run_manager.withdraw_supplement(session_id, item_id):
        raise HTTPException(409, "补充已生效或已失效")
    return {"status": "withdrawn"}


@router.post("/api/sessions/{session_id}/pause")
def pause_session(session_id: str, req: TargetReq) -> dict[str, Any]:
    with _target(session_id, req) as (backend, run):
        if not run.supplements.pause():
            raise HTTPException(409, "任务已结束")
        backend.store.sync.emit(session_id, {"type": "signal", "signal": {"type": "paused", "value": True, **req.model_dump()}})
        return {"status": "paused"}


@router.post("/api/sessions/{session_id}/resume")
def resume_session(session_id: str, req: TargetReq) -> dict[str, Any]:
    with _target(session_id, req) as (backend, run):
        run.supplements.resume()
        backend.store.sync.emit(session_id, {"type": "signal", "signal": {"type": "paused", "value": False, **req.model_dump()}})
        return {"status": "resumed"}


@router.post("/api/sessions/{session_id}/cancel")
def cancel_session(session_id: str, req: TargetReq) -> dict[str, Any]:
    with _target(session_id, req) as (backend, run):
        run.cancel_requested = True
        runner = run.runner
        run.supplements.reject_all("cancelled")
        backend.store.sync.emit(session_id, {"type": "signal", "signal": {"type": "stopping", "run_id": run.run_id, "attempt_no": run.attempt_no}})
        events.publish("run.cancel_requested", session_id=session_id)
    # Never wait for a worker while holding the manager lock. The authoritative
    # terminal status is written only after the main and child workers exit.
    if runner:
        runner.cancel(timeout=0)
    return {"status": "stopping"}
