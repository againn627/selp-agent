"""ReAct 主循环 — QThread 信号驱动

架构参考 claude-code 的 query.ts，用 Qt Signal 替代 callback：
- 模型流式 chunk → 实时更新 UI
- 工具调用 → 执行 → 结果写入消息历史 → 继续循环
- finish_reason == "stop" → 结束
"""

import json
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from ..logging_utils import get_logger
from ..llm.client import LLMClient
from ..tools.base import ToolRegistry


class AgentSignals(QObject):
    """Agent 与 UI 之间的信号"""
    thinking_start = Signal()          # 开始思考
    thinking_delta = Signal(str)       # 思考增量文本
    thinking_end = Signal()            # 思考结束
    text_start = Signal()              # 开始输出文本
    text_delta = Signal(str)           # 文本增量
    text_end = Signal()                # 文本输出结束
    tool_call_start = Signal(str, str)      # 工具调用开始 (name, tool_call_id)
    tool_call = Signal(str, str, str)       # 工具调用 (name, args_json, tool_call_id)
    tool_result = Signal(str, str, str)     # 工具结果 (name, result, tool_call_id)
    compact_start = Signal()           # 开始压缩历史记录
    compact_end = Signal()             # 压缩完成
    finished = Signal(str)             # 循环结束 (final_text)
    error = Signal(str)                # 错误


class _StopLoop(Exception):
    """内部哨兵：正常结束循环"""
    pass


def _format_error(e: Exception) -> str:
    """把异常翻译为用户友好的中文提示。"""
    name = type(e).__name__
    module = getattr(type(e), "__module__", "")
    full_name = f"{module}.{name}" if module else name

    if "APIConnectionError" in name:
        return "网络连接失败，请检查网络后重试。"
    if "APITimeoutError" in name:
        return "请求超时，请稍后重试。"
    if "AuthenticationError" in name:
        return "API Key 无效或已过期，请检查模型配置。"
    if "RateLimitError" in name:
        return "请求过于频繁，请稍后再试。"
    if "BadRequestError" in name:
        return f"请求参数错误: {e}"
    if "APIStatusError" in name:
        return f"API 服务异常: {e}"
    if "InternalServerError" in name:
        return "API 服务器内部错误，请稍后重试。"

    # 兜底：保留原始异常信息
    return f"执行异常 ({name}): {e}"


class AgentWorker(QObject):
    """后台工作线程 — 执行 ReAct 循环"""

    # worker 完成时触发（无论正常/异常），用于通知 QThread 退出
    worker_done = Signal()

    def __init__(
        self,
        llm: LLMClient,
        tools: ToolRegistry,
        memory: Any,
        session_id: str,
        system_prompt: str,
        user_input: str,
        max_turns: int = 50,
    ):
        super().__init__()
        self.llm = llm
        self.tools = tools
        self.memory = memory
        self.session_id = session_id
        self.system_prompt = system_prompt
        self.user_input = user_input
        self.max_turns = max_turns
        self.messages: list[dict] = []
        self.signals = AgentSignals()
        self._cancelled = False
        self.logger = get_logger("selp_agent.agent.loop")

    def cancel(self):
        self._cancelled = True
        self.llm.cancel_current()

    def run(self):
        """在 QThread 中执行"""
        try:
            # 连接压缩回调到 UI 信号
            self.memory.on_compact_start = lambda: self.signals.compact_start.emit()
            self.memory.on_compact_end = lambda: self.signals.compact_end.emit()

            self.messages = self.memory.build_prompt_messages(
                session_id=self.session_id,
                system_prompt=self.system_prompt,
                user_input=self.user_input,
                llm=self.llm,
            )
            self._loop()
        except Exception as e:
            if not self._cancelled:
                self.logger.exception("Agent 循环异常")
                self.signals.error.emit(_format_error(e))
        except BaseException:
            self.logger.exception("Agent 收到不可恢复异常，进程即将退出")
            raise
        finally:
            self.worker_done.emit()

    def _loop(self):
        for turn in range(self.max_turns):
            if self._cancelled:
                return
            self.logger.info("Agent 开始新一轮执行: turn=%s", turn + 1)

            try:
                self._execute_turn()
            except _StopLoop:
                return
            except Exception as e:
                if self._cancelled:
                    return
                self.logger.exception("Agent 第 %s 轮执行异常", turn + 1)
                self.signals.error.emit(_format_error(e))
                return
        else:
            self.signals.finished.emit("[已达到最大轮次限制]")

    def _execute_turn(self):
        """执行单轮：调模型 → 处理结果 → 有工具则执行，无则结束"""
        thinking_started = False
        text_started = False
        text_buffer: list[str] = []

        for event in self.llm.chat(
            messages=self.messages,
            tools=self.tools.as_openai_schemas(),
        ):
            if self._cancelled:
                return

            etype = event["type"]

            if etype == "thinking_delta":
                if not thinking_started:
                    self.signals.thinking_start.emit()
                    thinking_started = True
                self.signals.thinking_delta.emit(event["text"])

            elif etype == "text_delta":
                if not text_started:
                    if thinking_started:
                        self.signals.thinking_end.emit()
                        thinking_started = False
                    self.signals.text_start.emit()
                    text_started = True
                text_buffer.append(event["text"])
                self.signals.text_delta.emit(event["text"])

            elif etype == "tool_call_start":
                self.signals.tool_call_start.emit(
                    event["name"], event.get("tool_call_id", "")
                )

            elif etype == "finish":
                if thinking_started:
                    self.signals.thinking_end.emit()
                    thinking_started = False

                reason = event["reason"]
                tool_calls = event.get("tool_calls", [])

                # 有工具调用 → 执行 → 继续循环
                if reason == "tool_calls" and tool_calls:
                    full_text = "".join(text_buffer)
                    self.messages.append({
                        "role": "assistant",
                        "content": full_text,
                        "tool_calls": tool_calls,
                    })

                    for tc in tool_calls:
                        name = tc["function"]["name"]
                        args = json.loads(tc["function"]["arguments"])
                        args_json = json.dumps(args, ensure_ascii=False)
                        tool_call_id = tc["id"]
                        self.logger.info("Agent 准备执行工具: name=%s tool_call_id=%s args=%s", name, tool_call_id, args_json)
                        self.signals.tool_call.emit(name, args_json, tool_call_id)

                        # 写文件/编辑文件前备份原始内容（用于回滚还原）
                        if name in ("write_file", "edit_file"):
                            self.memory.backup_file_before_write(
                                self.session_id, tool_call_id, args.get("path", ""),
                            )

                        result = self.tools.execute(name, **args)
                        raw_result = str(result)
                        # 超大结果持久化 + 格式化，给模型的消息只保留预览+路径
                        display_result = self.memory.format_large_tool_result(
                            self.session_id, tool_call_id, raw_result,
                        )
                        preview = raw_result[:300]
                        self.logger.info("Agent 工具执行完成: name=%s tool_call_id=%s preview=%s", name, tool_call_id, preview)
                        self.signals.tool_result.emit(name, raw_result, tool_call_id)

                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": tool_call_id,
                            "content": display_result,
                        })

                    if text_started:
                        self.signals.text_end.emit()
                    return  # 返回，外部循环继续下一轮

                # 无工具调用 → 最终输出
                else:
                    final = "".join(text_buffer)
                    if text_started:
                        self.signals.text_end.emit()
                    self.logger.info("Agent 执行结束: final_length=%s", len(final))
                    self.signals.finished.emit(final)
                    raise _StopLoop  # 跳出外层循环


def run_agent_in_thread(
    llm: LLMClient,
    tools: ToolRegistry,
    memory: Any,
    session_id: str,
    system_prompt: str,
    user_input: str,
    max_turns: int = 50,
) -> tuple[QThread, AgentSignals]:
    """创建并启动 AgentWorker 线程"""
    thread = QThread()
    worker = AgentWorker(llm, tools, memory, session_id, system_prompt, user_input, max_turns)
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.worker_done.connect(thread.quit)
    thread.finished.connect(worker.deleteLater)
    thread.finished.connect(thread.deleteLater)

    # 取消支持
    def cancel():
        worker.cancel()
        thread.quit()
        thread.wait(2000)

    thread._cancel = cancel  # type: ignore
    thread._signals = worker.signals  # type: ignore

    return thread, worker.signals
