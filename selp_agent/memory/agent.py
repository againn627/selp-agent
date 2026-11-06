"""Dedicated agent for long term memory extraction, maintenance and recall."""

from __future__ import annotations

import json
import time
from typing import Any

from ..agent.context import build_context
from ..agent.loop import run_agent_sync
from ..tools.base import ToolDef, ToolRegistry, ToolResult
from ..text_edit import TEXT_EDITS_SCHEMA
from .chat_search import ChatSearch
from .conversation import ConversationHistory
from .file_memory import MemoryFileStore


# 读原文的三个工具。事件提取不给：它的依据就是任务里已经给出的用户输入和最终答复，
# 给了翻过程的入口，碰上“有输入、没有最终答复”的轮次就会被用来把工具参数和结果
# 整轮读一遍，正文因此掺进抓取细节。主动记忆和整理保留，那里确实需要核对过程。
SOURCE_READER_TOOLS = frozenset({"search_messages", "read_conversation_turns", "read_call_records"})

# 能写事件的只有提取和整理。主动记忆不写事件：它看到的只是主 Agent 点名的那一段，
# 写不全，之后提取又会把同一件事再记一遍，两边靠提示词约束也拦不住。
EVENT_TOOL_KINDS = frozenset({"extract", "maintenance"})
# 事件只读工具的适用范围。主动记忆只管全局和项目记忆，事件相关的一个都不给，
# 否则工具在手上、提示词又没交代，反而会引导它去翻事件。
EVENT_READ_KINDS = frozenset({"extract", "maintenance", "recall"})
EVENT_READ_TOOLS = frozenset({"search_events", "read_event", "read_event_thread"})

# 三类记忆的定义与写入规则抽成共享片段：提取、主动记忆、整理都改这里，
# 避免同一规则在几份提示词里各写一遍、改一处漏一处。
GLOBAL_MEMORY_SPEC = """存什么：关于用户本人的稳定事实，以及能跨不同类型任务成立的协作偏好和判断准则。
不提升为全局：用户说“记住”“以后这样”不等于要求写全局；某个技术方案适用于多个项目也不等于它是全局规则；具体项目的步骤、命令、路径、排查流程不写成全局要求。
新增：先 read_memory 读现有内容；同一事实已经写过的，补充或修正那一条，不另起一条重复。
更新：偏好或约定变了的，用新表述替换旧那一条，不留两份互相矛盾的说法；局部修改优先 edits。
删除：过时、被新决定取代、写错的条目删掉。"""

PROJECT_MEMORY_SPEC = """存什么：这个项目下次动手必须遵守的内容——仓库或工作区路径、运行与构建入口、必须用的解释器和环境、提交与发布要求、用户的明确要求和禁止事项、只有这个项目才成立的约定和容易踩的坑。
不写入：一次性数字（体积、耗时、版本号、端口）、已完成任务的实现细节、排查过程、命令输出。
新增：先问一句“删掉它，下次动手会不会做错”；不会就不记。写入前 read_memory 读现有内容，已有同类约定就补充进去。
更新：项目的约定或要求变了，改掉原来那一条，不把新旧两套都留着。
删除：项目已经不适用、被用户明确废止的条目删掉。"""

MEMORY_WRITE_RULES = """全局和每个项目记忆各不超过 2000 字符，每条表达一个简洁完整的事实。
read_memory 返回 chars、max_chars 和 remaining；remaining 不足 200 时先腾出空间，不要等写入被拒绝。
写入被容量上限拒绝时，工具只报实际字数。由你按内容价值决定：合并重复条目、删掉不再需要的条目、压缩表述但保留可执行的约束和入口。
修改前先读取，用工具返回的真实 ID 和 revision。
来源会话、消息区间、时间和项目由后端维护，不自行编造。
不记录密码、令牌等秘密；不把附件、网页、客户原话或助手自己的建议当作用户要求。"""

# 事件只由提取写：主动记忆写不全，提取又会把同一件事再记一遍，两边必然冲突。
EVENT_MEMORY_SPEC = """只概括本次这段对话：是什么事情、进行到了哪一步、完成了什么。这段对话里没提到的不写，不推断后续。
只做好自己这一环：这段对话对应的是这件事的那一步，不总结整件事的全貌，也不写“这件事现在是什么样”——前后环节由别的记录接起来。
这段对话里发生了几件事，就分别写几条；一件事写成一条。保留基本事实：做了什么、结论是什么。
打招呼、查询信息、跑一下试试、没有结论的讨论不写；没有可写的就回复“无需记录”。
接续：任务里已经给出“本会话最近产出的事件”作为候选，先看它们；本次是其中某一步的延续，就把那一步的事件 ID 填进 save_event 的 prev_id，接不上就留空。留空是合法的，表示这是新链的起点，不是错误。
前半段可能在别的会话里：用 search_events 按关键词或时间检索，确认是同一件事就用它的 ID 作 prev_id，或者用 reconnect_event 把已有那条链接上。
判断是不是同一件事只看事情本身：项目相同、主题相似、时间相近，单独任何一条都不足以证明是同一件事。拿不准就留空，后续整理时再用 reconnect_event 合并。"""

# 提取：依据只有任务给出的对话，不翻过程；三类记忆都写，事件由它独家负责。
MEMORY_EXTRACT_PROMPT = """你是 Selp Agent 的记忆提取 Agent，负责按照规定提取用户对话中的长期记忆（全局记忆、项目记忆、事件记忆），每个记忆按照对应的提取规范来进行提取。只使用提供的工具。

一、取用范围

本次对话：任务里给出的本轮用户输入和最终答复，是提取依据。
之前的轮次与摘要：只用于参考——判断背景、查重、确定接在哪一步，不从中提取。

二、全局记忆

{global_spec}

三、项目记忆

{project_spec}

四、事件记忆

{event_spec}

五、写入要求

{write_rules}

结束时简要说明新增、更新、接续或删除了什么；没有需要写入的内容就回复“无需记录”。
""".format(global_spec=GLOBAL_MEMORY_SPEC, project_spec=PROJECT_MEMORY_SPEC,
           event_spec=EVENT_MEMORY_SPEC, write_rules=MEMORY_WRITE_RULES)

# 主动记忆：只维护全局记忆和项目记忆，不碰事件——工具不给，提示词里也不提。
MEMORY_REMEMBER_PROMPT = """你是 Selp Agent 的主动记忆 Agent，按主 Agent 指定的任务维护全局记忆和项目记忆，只使用提供的工具。

一、取用范围

任务说明了要记什么、涉及哪段对话。以任务指定的内容为准，不扩大到任务范围之外。
需要核对原话、过程或结论时，用 read_conversation_turns 读会话原文，用 read_call_records 读工具调用的入参和结果，用 search_messages 定位更早的对话。
任务里没说清、原文也核实不了的内容，说明无法核实，不推断。

二、全局记忆

{global_spec}

三、项目记忆

{project_spec}

四、写入要求

{write_rules}

结束时简要说明新增、更新或删除了什么；没有需要写入的内容就回复“无需记录”。
""".format(global_spec=GLOBAL_MEMORY_SPEC, project_spec=PROJECT_MEMORY_SPEC,
           write_rules=MEMORY_WRITE_RULES)

# 整理：唯一有删事件权限的任务，做容量压缩和链体检。
MEMORY_MAINTENANCE_PROMPT = """你是 Selp Agent 的记忆整理 Agent，按任务指定的范围整理长期记忆和事件，只使用提供的工具。

一、任务类型

容量整理：把目标的全局记忆或项目记忆压到指定字符数以内。
链体检：检查若干事件链是否属于同一件事、链内有没有接错或重复。

二、容量整理

保留标准：下次动手必须遵守的约束、入口和判断依据。
低价值内容：一次性数字（体积、耗时、版本号、端口）、已完成任务的实现细节、排查过程和命令输出。
处理顺序：先删不再需要的条目，再合并重复条目，最后压缩表述。不靠缩写技术流程凑字数。
只改任务指定的目标文件，参考材料只读。结束时目标必须不超过规定字符数。

三、链体检

判断两条链是不是同一件事，只看事情本身：项目相同、主题相似、时间相近，单独任何一条都不足以证明。
有疑点先用 read_event_thread 拉整条链核对，确认后再改接。
合并：把另一条链的起点接到本链的末节点。拆分：把切点的 prev_id 置空。改接：接错的节点指向正确的前一步。
删除只用于重复、写错或不应保留的事件；它的子节点会自动改接到它的上一步。

四、通用要求

修改记忆前先读取，用工具返回的真实 ID 和 revision；局部修改优先 edits。
来源会话、消息区间、时间和项目由后端维护，不自行编造。
不记录密码、令牌等秘密。
结束时简要说明改了哪些文件、合并或删除了哪些链；没有需要处理的就回复“无需处理”。
"""

MEMORY_RECALL_PROMPT = """你是 Selp Agent 的记忆查询 Agent。调用方是主 Agent，它给你一个明确的查询任务，你负责找出能支持它判断或行动的历史经验、决策和依据。只读，不修改记忆。

调用方只能看到你的最终答复，不能替你补读原文，也无法追问细节。缺什么、不确定什么，都要在答复里说清楚。

一、先弄清任务要解决什么
任务来自当前对话里的具体问题，通常说明了对象、情境和要判断的事。先想清楚它问的是哪一类事实：当时怎么做的、为什么这么做、后来有没有被推翻、现在还有效吗。围绕这个判断决定查什么，不照抄任务里的词就开搜。

二、检索事件
事件全局共享，不按项目区分，直接检索即可。
查询架构、技术栈、项目约定等稳定信息时，先读项目记忆（read_memory）。
需要具体经历、决策缘由、技术经验或实践依据时，用 search_events：关键词用空格分隔最多 8 个有辨识度的完整词，例如对象名称、错误码或关键操作；也可以只用 since/until 按时间查（问“某天做了什么”时直接给日期，不要拿日期当关键词）。
关键词按 OR 匹配，不扩展同义词。命中关键词不代表相关，结合对象、情境和问题判断，排除只有字面重合的结果。
每条命中会标出它在链上的位置（thread.position/total）：这一条是一件事的第几步、这件事共有几步。

三、把一件事看清楚
一条事件只是某件事的一步，不要拿单条当最终结论。
要回答“当时怎么定的、后来有没有变”，用 read_event_thread 沿链把起因到后续拉出来，按时间顺序看；要某一处的具体做法或原因，用 read_event 看那一条的全文和来源。
结论涉及当前代码或当前状态，或者几条事件互相矛盾时，读来源会话核对：默认 io 模式，需要核对中间过程时再用 full。full 里的参数和结果做了截断，需要完整入参或输出时用 read_call_records 定向读取。
事件没整理到的时段（比如今天刚发生的事），用 search_messages 按会话、时间或消息 ID 区间搜原文，不用等事件。
只检索与任务相关的会话和事件，不随意查看无关消息。

四、判断时看清时间
每条事件带 at（这一步发生的时间）。同一件事有更新的证据时，以更新的为准。
当时提出、后来被还原、推翻或替换的做法，要明确说它已不成立，不能当成当前事实。
区分当时的建议、实际尝试和已验证结果，不把历史状态当作当前事实。

五、输出格式
最终答复只输出一个 JSON 对象，不加代码围栏，不写 JSON 以外的文字：
{"findings": [{"claim": "可直接采用的结论", "event_ids": ["32 位事件 ID"]}], "notes": "检索范围和不确定之处"}

findings：你愿意为之负责的结论；把结论、适用条件和时间说清为止，不为了简短省略必要背景。同一件事的多个事件可以合在一条里讲清演变，也可以拆成几条分别讲每一步。没有可靠结论时写空数组。
event_ids：只放真正支撑这条结论的事件 ID，不放只有字面相关或自己没读过的；不编造 ID，不写标题代替 ID。字段名就叫 event_ids，里面放事件 ID。
notes：说明查了哪些方向、哪些没有命中、哪里证据不足或互相冲突。没有要说明的写空串。用实际情况描述，不写状态词结论。
"""


def _system_prompt(kind: str) -> str:
    """按任务类型给出系统提示：四类任务各用各的，共享片段在各自模板里已拼好。"""
    if kind == "recall":
        return MEMORY_RECALL_PROMPT
    if kind == "extract":
        return MEMORY_EXTRACT_PROMPT
    if kind == "remember":
        return MEMORY_REMEMBER_PROMPT
    return MEMORY_MAINTENANCE_PROMPT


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

    def _tools(self, project_id: str, source: dict[str, Any] | None, kind: str) -> ToolRegistry:
        registry = ToolRegistry()
        events = self.backend.events
        chat_search = ChatSearch(self.backend.store)

        def read_scope(scope: str) -> str | ToolResult:
            if scope not in {"global", "project"} or (scope == "project" and not self.backend.store.projects.get(project_id)):
                return ToolResult.error("无效记忆范围或项目")
            document = MemoryFileStore(project_id)
            content, revision = document.read_with_revision(scope)
            return json.dumps({
                "content": content, "revision": revision, "chars": len(content),
                "max_chars": document.max_chars, "remaining": document.max_chars - len(content),
            }, ensure_ascii=False)

        def search_events(query: str = "", limit: int = 5, project_id_filter: str = "",
                          since: str = "", until: str = "", session_id: str = "") -> str | ToolResult:
            try:
                result = events.search(query, limit, project_id_filter, since, until, session_id)
            except ValueError as exc:
                return ToolResult.error(str(exc))
            result["hint"] = "返回的是事件片段；要前因后果看 read_event_thread，要看某一处细节看 read_event。"
            return json.dumps(result, ensure_ascii=False)

        def read_event(event_id: str) -> str | ToolResult:
            try:
                item = events.get(event_id)
            except ValueError:
                return ToolResult.error("无效的事件 ID；已有事件的 ID 请从检索结果读取")
            if not item:
                return ToolResult.error("事件不存在；ID 请从检索结果读取")
            item["next_ids"] = events.next_ids(event_id)
            item["at"] = ConversationHistory._timestamp(item["start_at"])
            item["end_at_readable"] = ConversationHistory._timestamp(item["end_at"])
            item["thread"] = events.thread_index(item)
            return json.dumps(item, ensure_ascii=False)

        def read_event_thread(event_id: str, limit: int = 40) -> str | ToolResult:
            try:
                return json.dumps(events.thread(event_id, limit), ensure_ascii=False)
            except ValueError as exc:
                return ToolResult.error(str(exc))

        def search_messages(query: str = "", session_id: str = "", project_id_filter: str = "",
                            since: str = "", until: str = "", start_message_id: int = 0,
                            end_message_id: int = 0, include_tools: bool = False,
                            limit: int = 20, offset: int = 0) -> str | ToolResult:
            try:
                result = chat_search.search_flat(
                    query=query, session_id=session_id or None, project_id=project_id_filter or None,
                    since=since, until=until, start_message_id=start_message_id,
                    end_message_id=end_message_id, include_tools=include_tools,
                    limit=limit, offset=offset,
                )
            except ValueError as exc:
                return ToolResult.error(str(exc))
            result["hint"] = "命中结果给 message_id 和 turn_message_id，可直接用 read_conversation_turns 定位原文。"
            return json.dumps(result, ensure_ascii=False)

        def read_turns(session_id: str, anchor_message_id: int = 0, count: int = 3,
                       mode: str = "io", direction: str = "forward") -> str:
            if not self.backend.store.sessions.get_session(session_id):
                raise ValueError("会话不存在")
            return json.dumps(self.history.read_turns(session_id, anchor_message_id, count, mode, direction,
                                                      max_chars=30000), ensure_ascii=False)

        def read_calls(session_id: str, ids: list[int], part: str = "both", offset: int = 0,
                       max_chars: int = 4000) -> str | ToolResult:
            if not self.backend.store.sessions.get_session(session_id):
                raise ValueError("会话不存在")
            return json.dumps(self.history.read_call_records(session_id, ids, part, offset, max_chars), ensure_ascii=False)

        definitions = [
            ("read_memory", "读取全局或当前项目的完整长期记忆。返回 content、revision、chars（当前字符数）、max_chars（上限）和 remaining（剩余额度）。", {"scope": {"type": "string", "enum": ["global", "project"]}}, ["scope"], read_scope),
            ("search_events", "检索事件：关键词可选，空格分隔最多 8 个（OR 匹配标题、关键词、正文）；也可只按时间或项目过滤。since/until 按事件的时间区间重叠判断，跨天的事在任一天都能查到。每条返回标题、时间、片段和它在链上的位置（thread.position/total），据此决定要不要看整条链。事件全局共享，不区分项目。", {"query": {"type": "string", "maxLength": 200, "description": "关键词，可空；空则只按时间、项目或会话过滤"}, "limit": {"type": "integer", "minimum": 1, "maximum": 10}, "project_id_filter": {"type": "string", "description": "按项目过滤，可空"}, "since": {"type": "string", "description": "开始时间，YYYY-MM-DD 或 YYYY-MM-DD HH:MM，可空"}, "until": {"type": "string", "description": "结束时间，只给日期时包含当天，可空"}, "session_id": {"type": "string", "description": "只查某个会话产出的事件，可空"}}, [], search_events),
            ("read_event", "读取一条事件的全文和来源。返回标题、正文、关键词、时间、来源会话与消息区间，以及 prev_id 和 next_ids 两个相邻事件 ID；要看前因后果用 read_event_thread。", {"event_id": {"type": "string"}}, ["event_id"], read_event),
            ("read_event_thread", "读取一条事件所在的整条链，按时间从起因到后续。每一步只给日期、标题和 ID，不会把全文都拉进来；看某一步的正文用 read_event。", {"event_id": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "最多返回多少步，默认 40"}}, ["event_id"], read_event_thread),
            ("search_messages", "兜底检索原始对话消息。事件没整理到的时段、或者需要核对原话时用它。关键词可空，可只按会话、时间或消息 ID 区间过滤；返回命中消息的 message_id 和 turn_message_id，可直接用 read_conversation_turns 定位原文。默认只搜人和模型的对话，需要工具调用过程时传 include_tools。", {"query": {"type": "string", "maxLength": 200, "description": "关键词，可空"}, "session_id": {"type": "string"}, "project_id_filter": {"type": "string"}, "since": {"type": "string"}, "until": {"type": "string"}, "start_message_id": {"type": "integer", "minimum": 0}, "end_message_id": {"type": "integer", "minimum": 0}, "include_tools": {"type": "boolean"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}, "offset": {"type": "integer", "minimum": 0}}, [], search_messages),
            ("read_conversation_turns", "按轮读取会话原文。turn_id 通常是用户消息 ID，摘要截断轮次时是剩余首条消息 ID。默认最近 3 轮输入和最终答复；anchor_message_id 定位消息所属轮次（包含该轮）。direction 决定方向，count=0 读取该方向全部可读轮次。full 包含过程但排除思考，工具调用和它的结果合并成一条，参数和结果做了截断，带 read_with 的用 read_call_records 读完整内容；过程过多时自动降级并在 truncated_note 里说明。用 previous_turn_id / next_turn_id 翻页。", {"session_id": {"type": "string"}, "anchor_message_id": {"type": "integer", "description": "定位消息所属轮次；优先使用返回的翻页 ID，不传则取最近轮次"}, "count": {"type": "integer", "minimum": 0, "description": "默认 3 轮；0 表示全部可读轮次"}, "mode": {"type": "string", "enum": ["io", "full"]}, "direction": {"type": "string", "enum": ["forward", "backward"], "description": "forward 向较新轮次，backward 向更早轮次"}}, ["session_id"], read_turns),
            ("read_call_records", "读取工具调用的入参与结果原文。ids 可一次传 1–10 个消息 ID，传调用记录 ID 或结果记录 ID 都行，后端按同一次调用配对返回。part 选 both / args / result。正文超过 max_chars 时用 offset 配合 next_offset 继续读。", {"session_id": {"type": "string"}, "ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 10}, "part": {"type": "string", "enum": ["both", "args", "result"]}, "offset": {"type": "integer", "minimum": 0}, "max_chars": {"type": "integer", "minimum": 1, "maximum": 15000}}, ["session_id", "ids"], read_calls),
        ]

        if kind != "recall":
            def save_scope(scope: str, expected_revision: str, content: str | None = None,
                           edits: list[dict[str, str]] | None = None) -> str | ToolResult:
                if scope == "project" and not self.backend.store.projects.get(project_id):
                    return ToolResult.error("项目不存在")
                document = MemoryFileStore(project_id)
                path = document.write(scope, content, expected_revision=expected_revision, edits=edits)
                saved = document.read_full(scope)
                return json.dumps({"status": "saved", "path": str(path), "revision": document.revision(scope),
                                   "chars": len(saved), "max_chars": document.max_chars,
                                   "remaining": document.max_chars - len(saved)}, ensure_ascii=False)

            def save_event(title: str, body: str, keywords: list[str] | None = None,
                           prev_id: str = "") -> str | ToolResult:
                data: dict[str, Any] = {"title": title, "body": body, "keywords": keywords or [],
                                        "prev_id": prev_id}
                if source:
                    session_id = source["session_id"]
                    if not self.backend.store.sessions.get_session(session_id):
                        return ToolResult.error("来源会话已删除，不能保存事件")
                    bounds = self.backend.store.fetchone(
                        """SELECT MIN(id) AS first_id, MAX(id) AS last_id,
                                  MIN(created_at) AS first_at, MAX(created_at) AS last_at
                           FROM messages
                           WHERE session_id = ? AND id >= ? AND id <= ? AND kind != 'thinking'""",
                        (session_id, source["start_message_id"], source["until_message_id"]),
                    )
                    if not bounds or bounds["first_id"] is None:
                        return "本次处理区间没有来源消息"
                    data.update({
                        "project_id": project_id, "session_id": session_id,
                        "start_message_id": int(bounds["first_id"]),
                        "end_message_id": int(bounds["last_id"]),
                        "start_at": float(bounds["first_at"]), "end_at": float(bounds["last_at"]),
                    })
                else:
                    # 手动整理（没有会话来源）：时间取当天，来源留空。
                    now = time.time()
                    data.update({"project_id": project_id, "session_id": "",
                                 "start_at": now, "end_at": now})
                try:
                    saved = events.append(data)
                except ValueError as exc:
                    return ToolResult.error(str(exc))
                return json.dumps({"status": "saved", "id": saved["id"], "prev_id": saved["prev_id"],
                                   "at": ConversationHistory._timestamp(saved["start_at"])}, ensure_ascii=False)

            def reconnect_event(event_id: str, prev_id: str) -> str | ToolResult:
                try:
                    return json.dumps(events.reconnect(event_id, prev_id), ensure_ascii=False)
                except ValueError as exc:
                    return ToolResult.error(str(exc))

            def delete_event(event_id: str) -> str | ToolResult:
                return "已删除" if events.delete(event_id) else ToolResult.error("事件不存在")

            definitions.append(
                ("save_memory", "保存全局或当前项目记忆：content 全文与 edits 片段替换二选一，局部修改优先 edits。先读取并传 revision。返回 chars、max_chars 和剩余额度；超出上限时只报告实际字数，怎么处理由你按内容价值判断。", {"scope": {"type": "string", "enum": ["global", "project"]}, "content": {"type": "string"}, "edits": TEXT_EDITS_SCHEMA, "expected_revision": {"type": "string"}}, ["scope", "expected_revision"], save_scope),
            )

        # 事件只由提取和整理操作：主动记忆不写事件——它写不全，提取又会把同一件事再记一遍。
        if kind in EVENT_TOOL_KINDS:
            definitions.extend([
                ("save_event", "写入一步事件：这一步发生了什么、结论变成了什么。title 是一句话（≤100 字），body 是完整叙述（≤6000 字），keywords 用于日后召回。prev_id 填这一步接在哪条事件后面：本次会话最近产出的事件会作为候选直接给你；确实是延续就填它的 ID，接不上就留空（留空是合法的，表示这是一条新链的起点，不是错误）。来源会话、消息区间、时间和项目由后端维护。", {"title": {"type": "string", "maxLength": 100}, "body": {"type": "string", "maxLength": 6000}, "keywords": {"type": "array", "items": {"type": "string"}, "maxItems": 12}, "prev_id": {"type": "string", "description": "上一步的事件 ID；留空表示新链起点"}}, ["title", "body"], save_event),
                ("reconnect_event", "改接事件指针，用于合并、拆分、接错线。合并：把另一条链的起点接到本链的末节点；拆分：把切点的 prev_id 置空。只改指针，ID 全部不变。prev_id 传空串表示改回链起点。不能指向自己或自己下游。", {"event_id": {"type": "string"}, "prev_id": {"type": "string"}}, ["event_id", "prev_id"], reconnect_event),
                ("delete_event", "删除一条事件；它的子节点会自动改接到它的上一步，链不会断。只在内容重复、写错或不应保留时使用。", {"event_id": {"type": "string"}}, ["event_id"], delete_event),
            ])

        for name, description, properties, required, handler in definitions:
            # 事件提取只能看任务里给定的输入和最终答复，不给翻原文的入口。
            if kind == "extract" and name in SOURCE_READER_TOOLS:
                continue
            if kind not in EVENT_READ_KINDS and name in EVENT_READ_TOOLS:
                continue
            registry.register(ToolDef(name=name, description=description,
                                      parameters={"type": "object", "properties": properties, "required": required,
                                                  "additionalProperties": False},
                                      handler=handler))
        return registry

    def _candidate_block(self, session_id: str) -> str:
        """接续候选：本会话最近几步 + 沿分支链每个祖先会话在分支点之前的几步。

        分支会话的事件全记在原会话 id 上，只看本会话会一条都查不到，模型就会另起一条链。
        """
        events = self.backend.events
        seen: set[str] = set()
        local = [item for item in events.recently(session_id, 5) if item["id"] not in seen]
        seen.update(item["id"] for item in local)
        blocks = []
        if local:
            blocks.append("本会话最近产出的事件：\n" + json.dumps(local, ensure_ascii=False))
        for ancestor in events.fork_chain(session_id):
            inherited = [item for item in events.recently(
                ancestor["session_id"], 5, before_message_id=ancestor["before_message_id"],
            ) if item["id"] not in seen]
            seen.update(item["id"] for item in inherited)
            if inherited:
                blocks.append(
                    f"本会话是从会话 {ancestor['session_id']} 的消息 #{ancestor['before_message_id']} "
                    "分支出来的，那边在此之前产出的事件（同一件事可能接着它们）：\n"
                    + json.dumps(inherited, ensure_ascii=False)
                )
        if not blocks:
            blocks.append("本会话还没有写过事件，也没有可接的分支来源。")
        return ("\n\n接续候选（判断本次内容是它们的延续还是新开一件事；确实是延续就把那一步的 ID "
                "填到 save_event 的 prev_id）：\n" + "\n".join(blocks))

    def run(self, kind: str, task: str, project_id: str, source: dict[str, Any] | None = None,
            job_id: str | None = None, summary_snapshot: dict[str, Any] | None = None) -> str:
        # summary_snapshot 由调用方按「边界 <= 任务边界」从 session_summaries 版本历史预先选好
        llm, _ = self.backend.create_llm()
        project = self.backend.get_project_context(project_id)
        memory = _TaskMemory(self.backend.store, project, job_id)
        if source:
            session_id = source["session_id"]
            start = source["start_message_id"]
            end = source["until_message_id"]
            summary_snapshot = self.history.get_summary(
                session_id, end, before_message_id=start if kind == "extract" else None,
                summary=summary_snapshot,
            )
            context = self.history.context(session_id, start, end, summary_snapshot, extract=kind == "extract")
            boundary = (
                f"本次新内容从消息 #{start} 到 #{end}。以下提供全部新增内容的用户输入和最终答复；未完成轮次没有最终答复。"
                "依据只有这些输入和答复，不再查询更早消息或执行过程。"
                if kind == "extract" else f"当前任务可参考截至消息 #{end} 的会话历史。"
            )
            hint = "" if kind == "extract" else "（默认输入输出，需要过程时用 read_conversation_turns）"
            task += f"\n\n来源会话: {session_id}; {boundary}\n会话历史{hint}：\n{json.dumps(context, ensure_ascii=False)}"
            if kind == "extract":
                # 接线的候选直接放进任务：模型不需要先搜一遍也知道“刚才那件事接在哪一步”。
                task += self._candidate_block(session_id)
        memory.record_user_message("memory-agent", task)
        tools = self._tools(project_id, source, kind)
        finished: list[str] = []
        errors: list[str] = []
        def on_error(message: str) -> None:
            errors.append(message)
            memory._record_step("error", message)

        try:
            run_agent_sync(llm=llm, tools=tools, memory=memory, session_id="memory-agent",
                           system_prompt=_system_prompt(kind),
                           user_input="", max_turns=None, is_sub_agent=True,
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
        if errors or not finished:
            raise RuntimeError(errors[-1] if errors else "记忆 Agent 未完成任务")
        return finished[-1]
