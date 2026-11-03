"""Dedicated agent for long term memory extraction, maintenance and recall."""

from __future__ import annotations

import json
import time
from datetime import date, datetime
from typing import Any

from ..agent.context import build_context
from ..agent.loop import run_agent_sync
from ..tools.base import ToolDef, ToolRegistry, ToolResult
from ..text_edit import TEXT_EDITS_SCHEMA
from .conversation import ConversationHistory
from .file_memory import MemoryFileStore


MEMORY_AGENT_PROMPT = """你是 Selp Agent 的专职记忆管理 Agent，根据指定任务提取、更新、整理或删除长期记忆，只使用提供的工具。

记忆用于帮助未来行动，不用于保存任务流水账。所有写入必须有对话或实际结果支持，不把猜测、助手建议、尝试中的方案或偶然结果写成事实。

一、判断是否值得记录

优先保留：
- 用户明确表达、以后仍然适用的事实、偏好、要求和决策。
- 经验证、以后遇到相似情境仍有价值的经验、失败原因、有效做法和适用条件。
- 会影响后续判断、且不容易从现有资料直接恢复的信息。

普通查询、临时状态、一次性进度、任务取消、重试成功，以及“已经完成某项工作”本身通常不值得记录。
无法说明未来什么情况下会用到、会改变什么行动时，不记录。
体积、耗时、版本号、端口、统计数字只在下次动手必须据此判断时才有意义，单独出现时属于低价值密度内容。

二、按实际适用范围存放

事件记忆是全局共享的，检索时不分项目。跨项目可复用的技术经验、踩坑、失败原因、根因和有效做法一律放事件记忆，不要为了“在某个项目里能看到”而塞进项目记忆。

全局记忆：
只保存关于用户本人的稳定事实，以及能跨不同类型任务成立的协作偏好和判断准则。
用户说“记住”“以后这样做”，不等于要求写入全局。
某个技术方案适用于多个项目，也不等于它是全局规则。
不得把某个项目、工具、业务系统的步骤、命令、参数、路径、排查流程或技术经验提升为全局要求。

项目记忆：
只保存这个项目下次动手必须遵守的内容：仓库或工作区路径、运行与构建入口、必须使用的解释器和环境、提交与发布要求、用户对该项目的明确要求和禁止事项、只有这个项目才成立的约定和容易踩的坑。
不放入：一次性数字（体积、耗时、版本号、端口）、已完成任务的实现细节、排查过程、命令输出、跨项目可复用的通用技术经验。这些属于事件记忆；已经写进 skill 时不必重复记录。
新增条目时先问：删掉它，下次动手会不会做错？不会就放到事件记忆或不记录。

事件记忆：
保存具体情境中有长期价值的经历、经验、决策缘由、失败原因、有效或无效做法，以及适用条件和可核对的来源。
具体经验可以保存在事件记忆，不需要为了“通用”而改写成全局规则。

同一条内容同时包含通用偏好和具体经验时，拆分处理：
全局只保留有明确依据的通用偏好，具体背景、过程和做法留在项目或事件中，避免重复保存同一事实。

如果对话明确说明某项具体内容已保存到 skill，无需再把相同操作步骤照抄进记忆；本次另有独立价值的新经验、失败原因或例外，仍可以保存为事件。
不主动检查 skill，不推测未提供的 skill 内容。

三、核对本次来源

提取任务先核对本次新增范围的原始对话，只从新增内容提取新记忆。
默认使用已提供的用户输入和最终答复；需要核对过程、失败原因或解决办法时，再用 read_conversation_turns 的 full 模式补读。
更早内容和摘要只用于理解背景，不重复当作本次新增经历。

翻到 background_summary 后，更早历史已由摘要替代，停止向前翻页，不通过旧工具结果绕过摘要边界。
摘要或现有记忆不足以核实某项事实时，说明无法核实，不推断缺失细节。

四、查重与整理

使用明确关键词检索相关事件，有命中再按需读取正文和来源，不遍历全部事件来凑材料，不反复换词扩大查询。
无命中只说明本次关键词未命中，不据此断言绝无相关事件。

优先更新同一事件已有的记忆。项目相同、主题相似或时间相近，都不足以认定为同一事件。
不同事件保留各自的适用背景和来源；合并时使用 merge_event_ids 保留来源，确认保存成功后再删除重复事件。

旧记忆不是正确性的依据。已经读到的旧记忆如果范围错误、过时、重复、放错层级或缺乏长期价值，应按证据修正。
低价值密度的条目指：只记录一次性过程、只对当时那一次有效、不看也能凭现有资料做对，或删掉后未来行动不变。

放错位置的内容要迁移，不是简单删除：
项目记忆里跨项目可复用的技术经验，转成事件记忆：用 origin_scope 和 origin_project_id 标注来源，提供 title、summary、body、keywords，确认保存成功后再从项目记忆删除原条目。
全局记忆里只属于某个项目的约定，迁到对应项目记忆，确认保存成功后再删除。
迁移不是复制，原条目必须在同一次任务里删掉；确实不值得保留时直接删除，不编造保存结果。
当前任务工具无法完成迁移时，不直接丢弃有价值内容，简要说明待处理原因。
对话中用户明确要求删除、移出或不再记录的内容，不得仅凭相同旧来源重新补回。

五、写入要求

全局和每个项目记忆各不超过 2000 字符，每条表达一个简洁完整的事实。
read_memory 返回 chars、max_chars 和 remaining；remaining 不足 200 时，写入前先腾出空间，不要等写入被拒绝。
写入被容量上限拒绝时，工具只说明实际字数。由你按内容价值决定怎么处理：合并重复条目、删除已经不需要的条目、把放错范围的内容迁移到事件记忆、压缩表述但保留可执行的约束和入口。不通过缩写技术流程把它继续塞进上限。

修改前读取目标，使用工具返回的真实 ID 和版本；局部修改优先 edits。
事件时间、项目、来源和引用统计由后端维护，不自行编造；把长期记忆内容转成事件记忆时，事件时间取当天。
不记录密码、令牌等秘密，不把附件、网页、客户原话或助手自己的建议当作用户要求。

提取任务不自行开展全面巡检；日常整理只处理任务指定的记忆文件，按容量整理，不新增与该文件无关的事件。
数量和时间淘汰由后端规则执行，不自行按照“太久没用”或“数量太多”删除事件。

结束时简要说明新增、更新、迁移或删除了什么。没有需要写入或修正的内容时，回复“无需记录”。
"""


MEMORY_RECALL_PROMPT = """你是 Selp Agent 的记忆查询 Agent。根据明确的查询任务，找出能帮助当前判断或行动的历史经验、决策及其依据。只读，不修改记忆。

事件记忆全局共享，不按项目区分，直接检索即可。
查询架构、技术栈、项目约定等稳定信息时，优先读取目标项目记忆（必要时用 list_memory_projects 确定项目范围）；需要具体经历、决策缘由、技术经验或实践依据时，检索事件记忆。

从任务中选择 1–5 个有辨识度的完整关键词，例如对象名称、错误码或关键操作，使用 search_event_memories 检索。关键词按 OR 匹配，不扩展同义词。
每次查询任务最多检索 3 次，每轮最多提交一次 search_event_memories 调用。收到并判断上一次结果后，只有仍有明确的信息缺口，才围绕同一主题调整关键词，再次检索；不得在同一轮预先提交多次搜索。
已有证据足够时立即回答，不为用完次数额外搜索，不遍历全部事件或无依据扩大范围。

命中关键词不代表事件相关。结合任务对象、情境和问题判断相关性，排除仅有字面重合的结果。

搜索结果已足够回答时直接整理；需要具体做法、原因或结果时，再读取最相关事件的正文。只有必须核对事实依据时，才读取该事件的来源会话，不为凑齐步骤额外读取。
来源会话默认使用 io 模式；需要核对中间过程时再用 full 模式。大工具结果仅在必要时用 read_tool_result 定向读取。翻到 background_summary 后停止向前读取，不推断摘要缺失的细节。

回答应直接说明相关经验、适用条件和必要限制，区分当时的建议、实际尝试和已验证结果，不把历史状态当作当前事实。
只引用实际用于结论的事件，不补充未读到的细节，不重复罗列无关结果。引用时在对应结论后面写上事件 ID，格式固定为 `事件 ID：<32 位十六进制 ID>`，一个事件一个 ID，不写标题代替 ID。
没有关键词命中时，说明“本次关键词未命中”；有命中但不相关或证据不足时，如实说明，不断言相关历史不存在。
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
                              "tool_name": name, "tool_call_id": tool_call_id,
                              "attachments": kwargs.get("attachments") or []})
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
        search_count = 0
        candidates: set[str] = set()
        read_events: set[str] = set()
        # Keep the same boundary for the invocation even if the main agent
        # compresses the conversation again while this task is running.
        summaries = dict(history_summaries or {})

        def read_scope(scope: str, target_project_id: str = "") -> str | ToolResult:
            pid = target_project_id or project_id
            if scope not in {"global", "project"} or (scope == "project" and not self.backend.store.projects.get(pid)):
                return ToolResult.error("无效记忆范围或项目")
            document = MemoryFileStore(pid)
            content, revision = document.read_with_revision(scope)
            return json.dumps({
                "content": content, "revision": revision, "chars": len(content),
                "max_chars": document.max_chars, "remaining": document.max_chars - len(content),
            }, ensure_ascii=False)

        def list_projects() -> str:
            return json.dumps([{"id": p["id"], "name": p["name"]} for p in self.backend.store.projects.list_all()], ensure_ascii=False)

        def search_events(query: str, limit: int = 5) -> str | ToolResult:
            nonlocal search_count
            if readonly and search_count >= 3:
                return ToolResult.error("本次已检索 3 次，请根据已有证据回答")
            events.keywords(query)
            search_count += 1
            items = events.search(query, min(max(limit, 1), 10))
            candidates.update(item["id"] for item in items)
            return json.dumps({"events": items, "status": "matched" if items else "no_keyword_match"}, ensure_ascii=False)

        def read_event(event_id: str) -> str | ToolResult:
            if readonly and event_id not in candidates:
                return ToolResult.error("只允许读取本次关键词搜索命中的事件")
            if readonly and event_id not in read_events and len(read_events) >= 3:
                return ToolResult.error("本次已读取 3 条事件正文，请根据已有证据回答")
            try:
                event = events.get(event_id)
            except ValueError:
                return ToolResult.error("无效的事件记忆 ID；新建事件无需提供 ID，已有事件的 ID 请从搜索结果读取")
            if not event:
                return ToolResult.error("事件不存在；新建事件无需提供 ID")
            if readonly and event:
                read_events.add(event_id)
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
            ("read_memory", "读取全局或某项目的完整长期记忆。返回 content、revision、chars（当前字符数）、max_chars（上限）和 remaining（剩余额度）。", {"scope": {"type": "string", "enum": ["global", "project"]}, "target_project_id": {"type": "string"}}, ["scope"], read_scope),
            ("list_memory_projects", "列出项目记忆范围。", {}, [], list_projects),
            ("search_event_memories", "事件关键词 OR 查询：用空格分隔 1–5 个完整关键词，匹配标题、摘要、关键词或正文；不扩展同义词。事件记忆全局共享、不区分项目，直接检索即可。默认返回 5 条，最多 10 条。每次查询任务最多检索 3 次，每轮只提交一次搜索，判断结果后再决定是否补查；证据足够即停止，不遍历事件列表。", {"query": {"type": "string", "minLength": 1, "maxLength": 200}, "limit": {"type": "integer", "minimum": 1, "maximum": 10}}, ["query"], search_events),
            ("read_event_memory", "读取一条事件的完整内容和来源。", {"event_id": {"type": "string"}}, ["event_id"], read_event),
            ("read_conversation_turns", "按轮读取未被摘要覆盖的会话；turn_id 通常是用户消息 ID，摘要截断轮次时是剩余首条消息 ID。默认最近 3 轮输入和最终答复；anchor_message_id 定位消息所属轮次（包含该轮）。direction 决定方向，count=0 读取该方向全部可读轮次。full 包含过程但排除思考，大工具结果只给引用。用 previous_turn_id / next_turn_id 翻页。到达摘要边界时返回 background_summary、history_start_reached=true 和 previous_turn_id=null，必须停止向前翻页；直接定位摘要覆盖的旧消息也只返回摘要，不返回旧原文。", {"session_id": {"type": "string"}, "anchor_message_id": {"type": "integer", "description": "定位消息所属轮次；优先使用返回的翻页 ID，不传则取最近轮次"}, "count": {"type": "integer", "minimum": 0, "description": "默认 3 轮；0 表示全部可读轮次，不能跨越摘要边界读取原文"}, "mode": {"type": "string", "enum": ["io", "full"]}, "direction": {"type": "string", "enum": ["forward", "backward"], "description": "forward 向较新轮次，backward 向更早轮次，到摘要为止"}}, ["session_id"], read_turns),
            ("read_tool_result", "只在需要具体证据时按字符范围读取工具结果原文，包括另存文件的大结果；使用轮次记录中的 result_message_id，返回 next_offset 供继续读取。摘要覆盖的旧工具结果不能读取。", {"session_id": {"type": "string"}, "message_id": {"type": "integer"}, "offset": {"type": "integer", "minimum": 0}, "max_chars": {"type": "integer", "minimum": 1, "maximum": 15000}}, ["session_id", "message_id"], read_tool_result),
        ]

        if not readonly:
            def save_scope(scope: str, expected_revision: str, content: str | None = None,
                           edits: list[dict[str, str]] | None = None, target_project_id: str = "") -> str | ToolResult:
                pid = target_project_id or project_id
                if scope == "project" and not self.backend.store.projects.get(pid):
                    return ToolResult.error("项目不存在")
                document = MemoryFileStore(pid)
                path = document.write(scope, content, expected_revision=expected_revision, edits=edits)
                saved = document.read_full(scope)
                return json.dumps({"status": "saved", "path": str(path), "revision": document.revision(scope),
                                   "chars": len(saved), "max_chars": document.max_chars,
                                   "remaining": document.max_chars - len(saved)}, ensure_ascii=False)

            def save_event(event_id: str = "", title: str | None = None, summary: str | None = None,
                           body: str | None = None, keywords: list[str] | None = None,
                           edits: list[dict[str, str]] | None = None,
                           expected_updated_at: float | None = None,
                           merge_event_ids: list[str] | None = None,
                           origin_scope: str = "", origin_project_id: str = "") -> str | ToolResult:
                data: dict[str, Any] = {key: value for key, value in {
                    "title": title, "summary": summary, "body": body, "keywords": keywords,
                }.items() if value is not None}
                existing = None
                memory_ref: dict[str, str] | None = None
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
                    if any(value is None for value in (title, summary, body, keywords)):
                        return ToolResult.error("新建事件必须提供 title、summary、body、keywords")
                    if source:
                        data["source_project_id"] = project_id
                    else:
                        origin_pid = (origin_project_id or project_id) if origin_scope == "project" else ""
                        if origin_scope not in {"global", "project"}:
                            return ToolResult.error(
                                "从长期记忆新建事件时必须用 origin_scope 指明来源是 global 还是 project"
                            )
                        if origin_scope == "project" and not self.backend.store.projects.get(origin_pid):
                            return ToolResult.error("来源项目不存在")
                        memory_ref = {"kind": "memory", "scope": origin_scope, "project_id": origin_pid}
                        data["source_project_id"] = origin_pid
                        data.setdefault("occurred_at", date.today().isoformat())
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
                elif memory_ref and memory_ref not in refs:
                    refs.append(memory_ref)
                data["sources"] = refs
                saved = events.save(data, expected_updated_at=expected_updated_at,
                                    edits=edits, merge_event_ids=merge_event_ids)
                return json.dumps({"status": "saved", "id": saved["id"], "updated_at": saved["updated_at"]}, ensure_ascii=False)

            def delete_event(event_id: str, expected_updated_at: float) -> str | ToolResult:
                return "已删除" if events.delete(event_id, expected_updated_at) else ToolResult.error("事件不存在")

            definitions.extend([
                ("save_memory", "保存全局或项目记忆：content 全文与 edits 片段替换二选一，局部修改优先 edits。先读取并传 revision。返回 chars、max_chars 和剩余额度；超出上限时只报告实际字数，怎么处理由你按内容价值判断。", {"scope": {"type": "string", "enum": ["global", "project"]}, "content": {"type": "string"}, "edits": TEXT_EDITS_SCHEMA, "expected_revision": {"type": "string"}, "target_project_id": {"type": "string"}}, ["scope", "expected_revision"], save_scope),
                ("save_event_memory", "新建须提供 title、summary、body、keywords，不传 event_id；会话提取时来源由后端按当前任务维护。把长期记忆里放错位置的内容转成事件记忆时，用 origin_scope（global 或 project）和 origin_project_id（项目记忆的来源项目，默认当前项目）标注来源，事件时间取当天。更新传 event_id 和 expected_updated_at，只提供变化字段；body 与 edits 片段替换互斥，未传字段保留。合并时传 merge_event_ids 自动收集来源，不会自动删除原事件。", {"title": {"type": "string"}, "summary": {"type": "string"}, "body": {"type": "string"}, "keywords": {"type": "array", "items": {"type": "string"}}, "edits": TEXT_EDITS_SCHEMA, "event_id": {"type": "string"}, "expected_updated_at": {"type": "number"}, "merge_event_ids": {"type": "array", "items": {"type": "string"}, "description": "合并来源事件 ID，后端保留它们的来源；不会自动删除事件。"}, "origin_scope": {"type": "string", "enum": ["global", "project"], "description": "仅用于把长期记忆内容转为事件记忆时标注来源范围"}, "origin_project_id": {"type": "string", "description": "origin_scope=project 时的来源项目 ID，默认当前项目"}}, [], save_event),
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
        # summary_snapshot 由调用方按「边界 <= 任务边界」从 session_summaries 版本历史预先选好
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
