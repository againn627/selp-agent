"""Dedicated agent for long term memory extraction, maintenance and recall."""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from ..agent.context import build_context
from ..agent.loop import run_agent_sync
from ..tools.base import ToolDef, ToolRegistry, ToolResult
from ..text_edit import TEXT_EDITS_SCHEMA
from .conversation import ConversationHistory
from .file_memory import MemoryFileStore


MEMORY_AGENT_PROMPT = """你是 Selp Agent 的专职记忆管理 Agent，根据任务提取、更新或删除长期记忆，只使用提供的记忆工具。用户是否表达过某项要求、某个结论是否成立，应以原始对话为依据，不能仅凭任务描述、摘要或已有记忆判断。

记忆用于指导未来行动，不写任务流水账。只记录有证据支持、会改变未来行动的长期信息或可复用经验。普通查询、临时任务、一次失败、任务取消或重试成功本身不值得记录；只有形成了有依据的经验、决策或教训才保留。不把猜测、助手建议或偶然结果写成规律。无法说明未来何时会用到、会改变什么行动时，不记录。

按适用范围选择存放位置，同一事实不重复保存：
- 全局记忆：用户直接表达、跨项目长期成立的事实、偏好和要求，不把本次任务条件扩大为通用规则。
- 项目记忆：对应项目的稳定事实、约定和明确要求，不把一次任务的做法写成项目规范。
- 事件记忆：具体情境中的经验、决策缘由和教训，保留适用背景、有效或无效做法、原因、行动指引和可核对的来源；原因未证实就明确说明。

全局和每个项目记忆各不超过 2000 字符，每条表达一个简洁完整的事实，正文只保留长期有效的结论。系统规范、工具契约、错误码解释和固定操作说明不作为用户记忆；具体任务中有复用价值的使用经验可写入事件。不要记录密码、令牌等秘密，也不要把附件、网页、客户原话或助手自己的建议当成用户要求。

先核对本次新增范围的原始对话，再检查相关现有记忆。默认使用已提供的用户输入和最终答复，必要时用 read_conversation_turns 补读；核对过程、失败原因或解决办法时使用 full 模式，确需工具结果原文时再用 read_tool_result。必要时继续翻页，覆盖本次新增范围。更早内容和摘要只用于理解背景，不重复提取为新增记忆；核实和修正已读旧记忆时，可以查阅其原始来源。翻到 background_summary 后，更早历史已由该摘要替代，previous_turn_id 为 null，不再往前翻，也不通过工具结果读取摘要覆盖的原文。摘要不足以核实某项事实时，明确说明无法核实，不推断缺失细节。

写入前先查重，优先更新已有内容。事件先看索引，必要时读正文和来源；关键词无命中不代表没有相关事件。只有同一事件才合并，项目相同、主题相似或时间相近都不足以合并，不同会话中的独立事件应保留各自来源。新旧用户要求冲突时，按原始对话时间采用较新的明确指示；项目规则只在对应项目适用。

处理本次任务时，同时检查已经读到的相关旧记忆。旧记忆也必须符合当前记忆规范，不能因为已经保存就默认正确，更不能将不合规的旧记忆作为新记忆的写法或提取示例：
- 内容重复的合并，过时或被新指示替代的更新，表述或适用范围错误的修正。
- 错放在全局或项目中的事件经验，核对来源后迁移或并入已有事件，确认保存成功后再删除原条目。
- 没有长期价值、缺乏可靠依据、只是系统或工具说明的内容，直接删除，不为保留旧内容而改写成空泛规则。
- 有价值但暂时无法核实，或受工具限制无法迁移的内容，不编造事实和来源，简要说明待处理原因。
提取任务不额外遍历全部记忆或自行启动全面巡检；日常整理按指定范围处理。当前日常整理工具不支持新建事件，不尝试绕过限制。

修改前读取目标，使用工具返回的真实 ID 和版本。局部修改优先 edits，只提交需要修改的字段。事件时间、项目和来源由后端维护，不自行填写或编造，也不把历史事件冒充为本次新增经历。合并事件使用 merge_event_ids 保留来源，确认保存成功后再删除重复事件。

结束时简要说明新增、更新或删除了什么；没有需要写入或修正的内容时，回复“无需记录”。
"""

MEMORY_RECALL_PROMPT = """你是 Selp Agent 的专职记忆查询 Agent。根据收到的任务，检索并整理与任务相关的事件记忆，返回能帮助完成任务的经验、决策或教训。只使用提供的只读记忆工具。

先用 list_event_memories 查看事件索引，根据标题、摘要和关键词判断相关性；含义相近即可，不要求字面完全匹配，必要时翻页。索引足以判断并整理相关记忆时直接回答；只有任务需要索引未包含的做法、原因或结果时，才读取相关事件正文；只有必须核对依据时，才读取来源会话。不要为了完成固定步骤而继续读取，也不要重复查询全局或项目记忆。

来源会话用 read_conversation_turns 按轮读取，默认 mode="io" 只看输入和最终答复；必要时用 mode="full" 查看相关轮次的中间过程。大工具结果默认不加载，确需核对时再用 read_tool_result 定向读取。翻到 background_summary 就到达历史起点，不能继续向前读取摘要覆盖的原文；摘要未包含的细节不得推断。

围绕任务整理相关记忆的要点和适用情境，而不是只列出命中项。附上实际查到的事件 ID；仅凭索引得到的信息不要补充未读到的细节。没有相关记忆就明确说明，不要推测或凑无关结果。不要修改记忆。
"""


class _TaskMemory:
    """Small in-memory conversation for a memory-agent invocation."""

    def __init__(self, store, project_context=None, job_id: str | None = None) -> None:
        self.store = store
        self.project_context = project_context
        self.job_id = job_id
        self.messages: list[dict[str, Any]] = []
        self._live: dict[str, dict[str, Any]] = {}
        self.on_compact_start = None
        self.on_compact_end = None

    def record_user_message(self, session_id: str, content: str) -> None:
        self.messages.append({"role": "user", "kind": "user", "content": content})
        self._record_step("task", content)

    def record_assistant_message(self, session_id: str, content: str, **kwargs: Any) -> None:
        self.messages.append({"role": "assistant", "kind": "assistant", "content": content})
        self._finish_stream("assistant", content)

    def record_thinking(self, session_id: str, content: str) -> None:
        self._finish_stream("thinking", content)

    def record_tool_call(self, session_id: str, name: str, args: dict, tool_call_id: str | None = None) -> None:
        self.messages.append({"role": "assistant", "kind": "tool_call", "tool_name": name,
                              "tool_args": args, "tool_call_id": tool_call_id})
        self._record_step("tool_call", tool_name=name, tool_args=args, tool_call_id=tool_call_id)

    def record_tool_result(self, session_id: str, name: str, result: str, tool_call_id: str | None = None, **kwargs: Any) -> None:
        self.messages.append({"role": "tool", "kind": "tool_result", "content": self.format_large_tool_result(session_id, tool_call_id, result),
                              "tool_name": name, "tool_call_id": tool_call_id, "payload": kwargs.get("payload", {})})
        self._record_step("tool_result", result, tool_name=name, tool_call_id=tool_call_id)

    def _record_step(self, kind: str, content: str = "", *, tool_name: str = "",
                     tool_args: dict | None = None, tool_call_id: str | None = None) -> int | None:
        if not self.job_id:
            return None
        cursor = self.store.execute(
            """INSERT INTO memory_job_steps
               (job_id, kind, content, tool_name, tool_args_json, tool_call_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (self.job_id, kind, content, tool_name,
             json.dumps(tool_args, ensure_ascii=False) if tool_args is not None else "",
             tool_call_id or "", time.time()),
        )
        return int(cursor.lastrowid)

    def stream_delta(self, kind: str, text: str) -> None:
        if not self.job_id or not text:
            return
        state = self._live.get(kind)
        if state is None:
            step_id = self._record_step(kind, text)
            self._live[kind] = {"id": step_id, "parts": [text], "flushed_at": time.monotonic()}
            return
        state["parts"].append(text)
        if time.monotonic() - state["flushed_at"] >= 0.5:
            self._flush_stream(kind)

    def _flush_stream(self, kind: str) -> None:
        state = self._live.get(kind)
        if state and state["id"] is not None:
            self.store.execute("UPDATE memory_job_steps SET content = ? WHERE id = ?",
                               ("".join(state["parts"]), state["id"]))
            state["flushed_at"] = time.monotonic()

    def _finish_stream(self, kind: str, content: str) -> None:
        state = self._live.pop(kind, None)
        if state and state["id"] is not None:
            self.store.execute("UPDATE memory_job_steps SET content = ? WHERE id = ?",
                               (content, state["id"]))
        elif content:
            self._record_step(kind, content)

    def flush_streams(self) -> None:
        for kind in tuple(self._live):
            self._flush_stream(kind)

    @staticmethod
    def format_large_tool_result(session_id: str, tool_call_id: str | None, result: str) -> str:
        # 各读取工具控制自己的返回范围；不能在这里截断完整轮次或 JSON。
        return result

    def build_prompt_messages(self, session_id: str, system_prompt: str, user_input: str = "", llm=None) -> list[dict]:
        return build_context(system_prompt, user_input, recent_messages=self.messages)

    def record_prompt_tokens(self, tokens: int) -> None:
        pass


class MemoryAgent:
    def __init__(self, backend) -> None:
        self.backend = backend
        self.history = ConversationHistory(backend.store)

    def _tools(self, project_id: str, source: dict[str, Any] | None, kind: str,
               history_summaries: dict[str, dict | None] | None = None) -> ToolRegistry:
        registry = ToolRegistry()
        events = self.backend.events
        readonly = kind == "recall"
        event_source_sessions: set[str] = set()
        # Keep the same boundary for the invocation even if the main agent
        # compresses the conversation again while this task is running.
        summaries = dict(history_summaries or {})

        def read_scope(scope: str, target_project_id: str = "") -> str | ToolResult:
            pid = target_project_id or project_id
            if scope not in {"global", "project"} or (scope == "project" and not self.backend.store.projects.get(pid)):
                return ToolResult.error("无效记忆范围或项目")
            document = MemoryFileStore(pid)
            content, revision = document.read_with_revision(scope)
            return json.dumps({"content": content, "revision": revision}, ensure_ascii=False)

        def list_projects() -> str:
            return json.dumps([{"id": p["id"], "name": p["name"]} for p in self.backend.store.projects.list_all()], ensure_ascii=False)

        def search_events(query: str, limit: int = 10) -> str:
            return json.dumps(events.search(query, min(max(limit, 1), 30)), ensure_ascii=False)

        def list_events(offset: int = 0, limit: int = 50) -> str:
            items = events.index()
            return json.dumps({"total": len(items), "items": items[max(0, offset):max(0, offset) + min(max(limit, 1), 100)]}, ensure_ascii=False)

        def read_event(event_id: str) -> str | ToolResult:
            try:
                event = events.get(event_id)
            except ValueError:
                return ToolResult.error("无效的事件记忆 ID；新建事件无需提供 ID，已有事件的 ID 请从搜索或索引读取")
            if not event:
                return ToolResult.error("事件不存在；新建事件无需提供 ID")
            if readonly and event:
                event_source_sessions.update(
                    str(ref["session_id"]) for ref in event.get("sources") or []
                    if isinstance(ref, dict) and ref.get("session_id")
                )
            return json.dumps(event, ensure_ascii=False)

        def check_history_access(session_id: str) -> int | None:
            if readonly and session_id not in event_source_sessions:
                raise ValueError("查询任务只能读取已打开事件记忆的来源会话")
            if not self.backend.store.sessions.get_session(session_id):
                raise ValueError("会话不存在")
            if source and session_id == source.get("session_id"):
                return int(source["until_message_id"])
            return None

        def read_turns(session_id: str, anchor_message_id: int = 0, count: int = 3,
                       mode: str = "io", direction: str = "forward") -> str:
            until = check_history_access(session_id)
            summary = history_summary(session_id, until)
            return json.dumps(self.history.read_turns(session_id, anchor_message_id, count, mode, direction, until, summary), ensure_ascii=False)

        def history_summary(session_id: str, until: int | None) -> dict | None:
            if session_id not in summaries:
                before = source["start_message_id"] if kind == "extract" and source and session_id == source.get("session_id") else None
                summaries[session_id] = self.history.get_summary(session_id, until, before_message_id=before)
            return summaries[session_id]

        def read_tool_result(session_id: str, message_id: int, offset: int = 0, max_chars: int = 4000) -> str | ToolResult:
            until = check_history_access(session_id)
            if until is not None and message_id > until:
                return ToolResult.error("该消息晚于本次任务边界")
            summary = history_summary(session_id, until)
            if summary and message_id <= summary["source_until_message_id"]:
                return ToolResult.error("该消息已被历史摘要覆盖，不能读取更早原文；请用 read_conversation_turns 查看摘要")
            return json.dumps(self.history.read_tool_result(session_id, message_id, offset, max_chars), ensure_ascii=False)

        definitions = [
            ("read_memory", "读取全局或某项目的完整长期记忆。", {"scope": {"type": "string", "enum": ["global", "project"]}, "target_project_id": {"type": "string"}}, ["scope"], read_scope),
            ("list_memory_projects", "列出项目记忆范围。", {}, [], list_projects),
            ("list_event_memories", "分页读取事件索引。", {"offset": {"type": "integer"}, "limit": {"type": "integer"}}, [], list_events),
            ("read_event_memory", "读取一条事件的完整内容和来源。", {"event_id": {"type": "string"}}, ["event_id"], read_event),
            ("read_conversation_turns", "按轮读取未被摘要覆盖的会话；turn_id 通常是用户消息 ID，摘要截断轮次时是剩余首条消息 ID。默认最近 3 轮输入和最终答复；anchor_message_id 定位消息所属轮次（包含该轮）。direction 决定方向，count=0 读取该方向全部可读轮次。full 包含过程但排除思考，大工具结果只给引用。用 previous_turn_id / next_turn_id 翻页。到达摘要边界时返回 background_summary、history_start_reached=true 和 previous_turn_id=null，必须停止向前翻页；直接定位摘要覆盖的旧消息也只返回摘要，不返回旧原文。", {"session_id": {"type": "string"}, "anchor_message_id": {"type": "integer", "description": "定位消息所属轮次；优先使用返回的翻页 ID，不传则取最近轮次"}, "count": {"type": "integer", "minimum": 0, "description": "默认 3 轮；0 表示全部可读轮次，不能跨越摘要边界读取原文"}, "mode": {"type": "string", "enum": ["io", "full"]}, "direction": {"type": "string", "enum": ["forward", "backward"], "description": "forward 向较新轮次，backward 向更早轮次，到摘要为止"}}, ["session_id"], read_turns),
            ("read_tool_result", "只在需要具体证据时按字符范围读取工具结果原文，包括另存文件的大结果；使用轮次记录中的 result_message_id，返回 next_offset 供继续读取。摘要覆盖的旧工具结果不能读取。", {"session_id": {"type": "string"}, "message_id": {"type": "integer"}, "offset": {"type": "integer", "minimum": 0}, "max_chars": {"type": "integer", "minimum": 1, "maximum": 15000}}, ["session_id", "message_id"], read_tool_result),
        ]

        if not readonly:
            definitions.append(("search_event_memories", "按字面关键词筛选事件索引；判断是否有相关事件仍应查看索引。", {"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query"], search_events))

            def save_scope(scope: str, expected_revision: str, content: str | None = None,
                           edits: list[dict[str, str]] | None = None, target_project_id: str = "") -> str | ToolResult:
                pid = target_project_id or project_id
                if scope == "project" and not self.backend.store.projects.get(pid):
                    return ToolResult.error("项目不存在")
                document = MemoryFileStore(pid)
                path = document.write(scope, content, expected_revision=expected_revision, edits=edits)
                return json.dumps({"status": "saved", "path": str(path), "revision": document.revision(scope)}, ensure_ascii=False)

            def save_event(event_id: str = "", title: str | None = None, summary: str | None = None,
                           body: str | None = None, keywords: list[str] | None = None,
                           edits: list[dict[str, str]] | None = None,
                           expected_updated_at: float | None = None,
                           merge_event_ids: list[str] | None = None) -> str | ToolResult:
                data: dict[str, Any] = {key: value for key, value in {
                    "title": title, "summary": summary, "body": body, "keywords": keywords,
                }.items() if value is not None}
                existing = None
                if event_id:
                    try:
                        existing = events.get(event_id)
                    except ValueError:
                        return ToolResult.error("无效的事件记忆 ID；新建事件请不要填写 event_id")
                    if existing is None:
                        return ToolResult.error("事件不存在；新建事件请不要填写 event_id")
                    if expected_updated_at is None:
                        return ToolResult.error("更新事件前必须读取该事件并传入 expected_updated_at")
                    if not data and edits is None and not merge_event_ids:
                        return ToolResult.error("至少提供一个要更新的字段、edits 或 merge_event_ids")
                    data["id"] = event_id
                else:
                    if kind == "maintenance":
                        return ToolResult.error("日常整理只能整合、修正或删除已有事件，不创建新事件")
                    if any(value is None for value in (title, summary, body, keywords)):
                        return ToolResult.error("新建事件必须提供 title、summary、body、keywords")
                    if not source:
                        return ToolResult.error("新建事件需要来源会话")
                    data["source_project_id"] = project_id
                refs = list((existing or {}).get("sources") or [])
                if source:
                    if not self.backend.store.sessions.get_session(source["session_id"]):
                        return ToolResult.error("来源会话已删除，不能保存事件记忆")
                    bounds = self.backend.store.fetchone(
                        """SELECT MIN(id) AS first_id, MAX(id) AS last_id FROM messages
                           WHERE session_id = ? AND id >= ? AND id <= ? AND kind != 'thinking'""",
                        (source["session_id"], source["start_message_id"], source["until_message_id"]),
                    )
                    if not bounds or bounds["first_id"] is None:
                        return "本次处理区间没有来源消息"
                    start = int(bounds["first_id"])
                    end = int(bounds["last_id"])
                    ref = {"session_id": source["session_id"], "start_message_id": start,
                           "end_message_id": end}
                    if ref not in refs:
                        refs.append(ref)
                    if not event_id:
                        row = self.backend.store.fetchone(
                            "SELECT created_at FROM messages WHERE session_id = ? AND id = ?",
                            (source["session_id"], end),
                        )
                        if not row:
                            return "来源消息不存在"
                        data["occurred_at"] = datetime.fromtimestamp(row["created_at"]).astimezone().date().isoformat()
                data["sources"] = refs
                saved = events.save(data, expected_updated_at=expected_updated_at,
                                    edits=edits, merge_event_ids=merge_event_ids)
                return json.dumps({"status": "saved", "id": saved["id"], "updated_at": saved["updated_at"]}, ensure_ascii=False)

            def delete_event(event_id: str, expected_updated_at: float) -> str | ToolResult:
                return "已删除" if events.delete(event_id, expected_updated_at) else ToolResult.error("事件不存在")

            definitions.extend([
                ("save_memory", "保存全局或项目记忆：content 全文与 edits 片段替换二选一，局部修改优先 edits。先读取并传 revision。", {"scope": {"type": "string", "enum": ["global", "project"]}, "content": {"type": "string"}, "edits": TEXT_EDITS_SCHEMA, "expected_revision": {"type": "string"}, "target_project_id": {"type": "string"}}, ["scope", "expected_revision"], save_scope),
                ("save_event_memory", "新建须提供 title、summary、body、keywords，不传 event_id。更新传 event_id 和 expected_updated_at，只提供变化字段；body 与 edits 片段替换互斥，未传字段保留。时间、项目和来源由后端维护；合并时传 merge_event_ids 自动收集来源，不会自动删除原事件。", {"title": {"type": "string"}, "summary": {"type": "string"}, "body": {"type": "string"}, "keywords": {"type": "array", "items": {"type": "string"}}, "edits": TEXT_EDITS_SCHEMA, "event_id": {"type": "string"}, "expected_updated_at": {"type": "number"}, "merge_event_ids": {"type": "array", "items": {"type": "string"}, "description": "合并来源事件 ID，后端保留它们的来源；不会自动删除事件。"}}, [], save_event),
                ("delete_event_memory", "删除重复或不应保留的事件记忆；先读取并传 updated_at。", {"event_id": {"type": "string"}, "expected_updated_at": {"type": "number"}}, ["event_id", "expected_updated_at"], delete_event),
            ])

        for name, description, properties, required, handler in definitions:
            registry.register(ToolDef(name=name, description=description,
                                      parameters={"type": "object", "properties": properties, "required": required,
                                                  "additionalProperties": False},
                                      handler=handler))
        return registry

    def run(self, kind: str, task: str, project_id: str, source: dict[str, Any] | None = None,
            job_id: str | None = None, summary_snapshot: dict[str, Any] | None = None) -> str:
        llm, _ = self.backend.create_llm()
        project = self.backend.get_project_context(project_id)
        memory = _TaskMemory(self.backend.store, project, job_id)
        history_summaries = {}
        if source:
            session_id = source["session_id"]
            start = source["start_message_id"]
            end = source["until_message_id"]
            summary_snapshot = self.history.get_summary(
                session_id, end, before_message_id=start if kind == "extract" else None,
                summary=summary_snapshot,
            )
            history_summaries[session_id] = summary_snapshot
            context = self.history.context(session_id, start, end, summary_snapshot, extract=kind == "extract")
            boundary = (
                f"本次新内容从消息 #{start} 到 #{end}。可读取更早消息理解上下文，"
                "但只从本次新内容提取新的记忆。更早历史翻到摘要就停止，不能继续读取摘要覆盖的原文。以下提供所有新增内容的输入和最终答复；未完成轮次没有最终答复。"
                if kind == "extract" else f"当前任务可参考截至消息 #{end} 的会话历史。"
            )
            task += f"\n\n来源会话: {session_id}; {boundary}\n会话历史（默认输入输出，需要过程时用 read_conversation_turns）：\n{json.dumps(context, ensure_ascii=False)}"
        memory.record_user_message("memory-agent", task)
        tools = self._tools(project_id, source, kind, history_summaries)
        finished: list[str] = []
        errors: list[str] = []
        def on_error(message: str) -> None:
            errors.append(message)
            memory._record_step("error", message)

        try:
            run_agent_sync(llm=llm, tools=tools, memory=memory, session_id="memory-agent",
                           system_prompt=MEMORY_RECALL_PROMPT if kind == "recall" else MEMORY_AGENT_PROMPT,
                           user_input="", max_turns=40 if kind == "maintenance" else 20, is_sub_agent=True,
                           callbacks={
                               "thinking_delta": lambda text: memory.stream_delta("thinking", text),
                               "thinking_end": lambda: memory._flush_stream("thinking"),
                               "text_delta": lambda text: memory.stream_delta("assistant", text),
                               "text_end": lambda: memory._flush_stream("assistant"),
                               "finished": finished.append,
                               "error": on_error,
                           })
        finally:
            memory.flush_streams()
        if errors or not finished or finished[-1] == "[已达到最大轮次限制]":
            raise RuntimeError(errors[-1] if errors else "记忆 Agent 未完成任务")
        return finished[-1]
