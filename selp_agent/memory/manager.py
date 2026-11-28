"""记忆管理器：统一处理写入、检索、压缩和上下文构建。"""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

import tiktoken

from ..agent.context import build_context
from ..config import USER_DATA_DIR, COMPACT_THRESHOLD, KEEP_TOKENS
from ..logging_utils import get_logger
from .file_memory import MemoryFileStore
from .skill_store import SkillFileStore
from .store import MemoryStore
from .live_messages import LiveMessages
from .tool_names import MEMORY_TOOLS

# 上下文、工具输出和 Skill 都是普通文本，计数/截断时不解释特殊 token 字面量。
_tiktoken_enc = tiktoken.get_encoding("cl100k_base")


def _is_turn_start(message: dict[str, Any]) -> bool:
    """轮次起点只能是原始用户输入；补充消息虽然也是 role='user'，但属于轮内内容。"""
    return message.get("role") == "user" and message.get("kind", "user") == "user"


def _count_image_attachments(message: dict[str, Any]) -> int:
    """消息里实际会发出的图片张数（合并后口径）；图片成本不体现在正文中，须单独记账。

    多张源图会合成 merged_image_count(N) 张图，1~6 张只算 1 张。用与 render_content
    同一套口径，才能跟实际发送一致——否则"发 6 张合成 1 张"会被误算成 6 张成本。
    """
    from ..llm.vision_image import merged_image_count
    source_count = sum(
        1
        for part in (message.get("attachments") or [])
        if isinstance(part, dict) and part.get("type") == "image"
    )
    # 已合并过的图（如 read_image 返回的合并图）带 no_merge 标记，每项是独立一张。
    has_merged = any(
        isinstance(part, dict) and part.get("type") == "image" and part.get("no_merge")
        for part in (message.get("attachments") or [])
    )
    return source_count if has_merged else merged_image_count(source_count)


# 工具结果持久化阈值：超过此字符数则写入磁盘
MAX_TOOL_RESULT_CHARS = 50_000

# Skill 注入的 token 上限，超过则只注入名称
SKILL_MAX_TOKENS = 2000

# 图片的视觉 token 单价。图片挂在 attachments 上，正文只有一句“已读取图片：…”，
# 不单独记账就等于把整张图的成本算成 0。
# 旧口径是未经处理的原图（2560×1440）约 3200 token/张。现在所有图片发模型前
# 会降分辨率到长边 <=1024、多张还会合并成一张，实际视觉 token 大幅下降；
# 这里按处理后的尺寸取保守单价。张数来自渲染后的 image_url part 数——合并后
# 多张只算一张，所以预算随合并自动下降，不必单独处理。
IMAGE_TOKEN_ESTIMATE = 1100

# 幂等工具：同参数重复调用时只保留最后一次结果
DEDUP_TOOLS = {
    "read_file",
    "read_skill",
    "list_files",
    # 同参数重搜结果完全相同；一次会话里同一关键词常被反复搜多轮
    "grep_files",
    "glob_files",
    # 同参数重读同一段历史内容完全相同，只保留最后一次
    "read_conversation_turns",
    "history_search",
    "read_call_records",
}

# 会话摘要是写给"接手同一个任务的另一个模型"的交接说明，不是给用户看的报告。
# 用户原话会在压缩后作为原文另行注入，所以摘要不复述用户要求——转述必错，且与原文重复。
# 工具调用参数和工具输出属于过程痕迹，原文完整保存在 messages 表里，需要时用
# history_search / read_conversation_turns / read_call_records 检索，不必让摘要承载。
SUMMARY_RULES = """\
材料范围：
- 只依据下面给出的对话正文（用户消息和助手回复），不要引入记忆内容、系统配置或工具输出；
- 用户消息与助手回复严格区分，不得把助手自己的做法写成用户要求。

写作要求：
- 这是给另一个模型看的交接说明，目的是让它能直接接着干活，不需要重复已完成的工作；
- 不复述用户的要求和偏好：用户原话会另外以原文形式提供，你只需要写清发生了什么、结论是什么；
- 同一件事只保留最后一版结论。旧方案被否定时只留一行“旧方案名——被否决原因”，不展开旧方案；
- “下一步”只写还没做的事；旧摘要里的待办状态一律视为过期，除非本次对话里出现了明确的完成或取消证据；
- 保留关键文件路径、命令、配置名和关键数字，但不要抄写工具调用参数或工具输出正文；
- 不得猜测或添加给定文本中不存在的信息；
- 不要添加体裁标记（如“摘要”“以下是”），直接写正文。

输出结构（四块，没有内容的块直接省略）：
一、任务目标
    2–3 句，能直接引用用户原句就不改写。
二、当前进度与最终决定
    - 已完成的改动：文件、函数、配置项，一行一条；
    - 当前方案：一句话结论；
    - 被否决的方案：方案名 + 一行原因；
    - 当前卡点：阻塞在哪、报什么错、谁的原因。
三、下一步
    只写还没做的，按执行顺序排列。
四、关键路径、数字、命令
    仓库/分支/文件路径、环境事实、实测数字、可重跑的命令。

长度：常规任务 3000–6000 字；信息量大时可到 10000 字。宁可短、每条都有用，不要为了“完整”罗列所有版本和过程。
"""


# 压缩区回放的 token 预算：常规会话的用户原话远小于此值，等于全留；
# 只有贴长文本的长会话才会触顶，触顶后从最旧的开始丢。
COMPACTED_USER_MAX_TOKENS = 20_000
# 单条用户原话回放上限，超过只截断该条并注明完整原文可检索。
COMPACTED_USER_MESSAGE_MAX_TOKENS = 4_000

# 压缩与摘要的角色分工（改这块之前先读这段）：
# 1. 摘要（session_summaries.summary_text）只放助手侧的交接说明，不写用户原话；
# 2. 用户原话不存进摘要表，每次从 messages 表按摘要边界 [1, 边界] 重新取出，
#    以 role='user' 单独注入。注意：原话可重算，摘要不可重算（调模型生成），
#    因此摘要不能当成可丢弃的缓存；
# 3. 压缩只是把原文挤出上下文，原文从未删表：被压消息仍在 messages 里，
#    靠 history_search / read_conversation_turns / read_call_records 取回。
# 4. 摘要边界（source_until_message_id）是压缩覆盖到的最后一条消息 id，语义是“闭区间”。
#    边界之后的原文进上下文，边界及之前的只靠摘要 + 原话回放。
#    分支、回退、重新编辑都依赖这个语义，改动时三处要一起看。
# 5. 摘要历史：session_summaries 追加式保留每一版，不设有效期；
#    上下文组装取边界最大的最新一版（get_latest_summary），
#    记忆提取取「边界 <= 任务边界」的版本（get_summary_for_boundary），
#    分支继承取「边界 <= 分支点」的版本（fork_session）。
#    三处语义同源：边界更大的摘要会包含任务/分支范围之外的内容，不能引用。
# 6. 本轮内容永远不进摘要。这个约束没有显式开关，靠切点对齐隐式保证（见 _compact_sync）。
#    因此“某个用户轮次内检查了很多次都没压缩”是正常现象，不要当成 bug 去放宽切点。


class MemoryManager:
    def __init__(
        self,
        db_path: str | None = None,
        store: MemoryStore | None = None,
        project_id: str = "default",
        project_context: Any | None = None,
        compact_threshold: int = COMPACT_THRESHOLD,
        keep_tokens: int = KEEP_TOKENS,
        automatic_memory: bool = False,
        events: Any | None = None,
    ):
        self._owns_store = store is None
        self.store = store or MemoryStore(db_path=db_path)
        self.run_id = None
        self.attempt_no = 1
        self.live = LiveMessages(self)
        self.project_id = project_id
        self.project_context = project_context
        self.compact_threshold = compact_threshold
        self.keep_tokens = keep_tokens
        self.automatic_memory = automatic_memory
        self.events = events
        self.file_store = MemoryFileStore(project_id=project_id, max_chars=2000)
        self.skill_store = SkillFileStore()
        self.logger = get_logger("selp_agent.memory.manager")
        self.tool_registry = None
        # 压缩回调：供上层（SSE / UI）订阅。压缩在当前请求中同步执行。
        self._compact_lock = threading.Lock()
        self.on_compact_start: Callable[[], None] | None = None
        self.on_compact_end: Callable[[], None] | None = None
        self.on_prompt_tokens: Callable[[int], None] | None = None
        self.on_compact_saved: Callable[[str, int, dict[str, Any] | None], None] | None = None
        # 本轮已判定压缩不了时的轮次起点消息 id；同一个 MemoryManager 实例对应一轮用户输入，
        # 用户发下一条消息会新建实例，标记自然失效。
        self._compact_skipped_turn_id = 0
        self._compact_skipped_count = 0

    def _insert_message(self, **kwargs):
        kwargs.setdefault("run_id", self.run_id)
        if kwargs.get("run_id") is None:
            kwargs["run_id"] = self.run_id
        kwargs.setdefault("attempt_no", self.attempt_no)
        return self.store.sessions.add_message(**kwargs)

    def _add_message(self, **kwargs):
        kind = kwargs.get("kind")
        if kind in ("assistant", "thinking"):
            mid = self.live.final(kind, kwargs.get("content", ""), kwargs.get("event_ids"))
            if mid is not None:
                return mid
        return self._insert_message(**kwargs)

    def create_session(self, title: str = "默认会话") -> str:
        return self.store.sessions.create_session(project_id=self.project_id, title=title)

    def record_user_message(
        self,
        session_id: str,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        kind: str = "user",
        created_at: float | None = None,
        run_id: str | None = None,
    ) -> int:
        return self._add_message(
            session_id=session_id,
            role="user",
            kind=kind,
            content=content,
            attachments=attachments,
            created_at=created_at,
            run_id=run_id,
        )

    def record_assistant_message(
        self,
        session_id: str,
        content: str,
        llm: Any | None = None,
        event_ids: list[str] | None = None,
    ) -> int:
        return self._add_message(
            session_id=session_id,
            role="assistant",
            kind="assistant",
            content=content,
            event_ids=event_ids,
        )

    def record_error_message(self, session_id: str, content: str) -> int:
        """把失败原因落库：会话重载、轮询刷新后仍能在界面上显示。

        kind='error' 的消息不参与模型上下文（build_context 未匹配即跳过），
        也不进摘要，只是这一轮失败的事实记录。
        """
        return self._add_message(
            session_id=session_id,
            role="assistant",
            kind="error",
            content=content,
        )

    def record_thinking(
        self,
        session_id: str,
        content: str,
    ) -> int:
        return self._add_message(
            session_id=session_id,
            role="assistant",
            kind="thinking",
            content=content,
        )

    def record_tool_call(
        self,
        session_id: str,
        name: str,
        args: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> int:
        # 参数只存 tool_args_json；正文留空，避免与参数 JSON 重复存一份。
        return self._add_message(
            session_id=session_id,
            role="assistant",
            kind="tool_call",
            content="",
            loading=True,
            tool_name=name,
            tool_args=args,
            tool_call_id=tool_call_id,
        )

    def _persist_large_tool_result(
        self,
        session_id: str,
        tool_call_id: str,
        content: str,
    ) -> str:
        """将超大工具结果写入磁盘，返回文件路径。"""
        result_dir = USER_DATA_DIR / "tool_results" / session_id
        result_dir.mkdir(parents=True, exist_ok=True)
        filepath = result_dir / f"{tool_call_id or 'unknown'}.txt"
        filepath.write_text(content, encoding="utf-8")
        return str(filepath)

    def format_large_tool_result(
        self,
        session_id: str,
        tool_call_id: str,
        result: str,
    ) -> str:
        """对超大工具结果持久化到磁盘，返回适合给模型/DB 存储的格式化内容。

        规则：
          - 结果 ≤ MAX_TOOL_RESULT_CHARS → 原样返回
          - 结果 > MAX_TOOL_RESULT_CHARS → 写入磁盘，返回 前2000字符预览 + 文件路径 + 总字符数
        """
        if len(result) <= MAX_TOOL_RESULT_CHARS or not tool_call_id:
            return result

        filepath = self._persist_large_tool_result(session_id, tool_call_id, result)
        preview = result[:2000]
        self.logger.info(
            "工具结果超大已持久化: session_id=%s tool_call_id=%s chars=%s path=%s",
            session_id,
            tool_call_id,
            len(result),
            filepath,
        )
        return (
            "工具结果超过 50000 字符，完整内容已保存到文件。\n\n"
            "【结果预览】\n"
            f"{preview}\n\n"
            "【完整文件】\n"
            f"{filepath}\n"
            f"共 {len(result)} 字符。若需要完整结果，请调用 read_file，"
            "并通过 lines 和 offset 分段读取；不要假设预览内容代表完整结果。"
        )

    def record_tool_result(
        self,
        session_id: str,
        name: str,
        result: str,
        llm: Any | None = None,
        tool_call_id: str | None = None,
        sub_session_id: str | None = None,
        code: str = "OK",
        attachments: list[dict[str, Any]] | None = None,
    ) -> int:
        content = self.format_large_tool_result(session_id, tool_call_id, result)
        message_id = self._add_message(
            session_id=session_id,
            role="tool",
            kind="tool_result",
            content=content,
            tool_name=name,
            tool_call_id=tool_call_id,
            sub_session_id=sub_session_id,
            code=code,
            attachments=attachments,
        )
        return message_id

    def _compact_sync(
        self,
        session_id: str,
        all_messages: list[dict[str, Any]],
        llm: Any,
    ) -> bool:
        """同步压缩历史，完成后才允许当前请求继续。

        压缩时机没有“轮次已结束”的显式开关，靠切点对齐隐式保证：
        - 切点对齐后必定落在轮次起点（role='user' 且 kind='user'）上，或列表末尾；
        - 落在末尾（split_idx >= len）说明回溯 keep_tokens 时切进了正在跑的这一轮，
          没有任何合法切点，于是本次放弃，等用户发下一条消息时再压。
          正常一轮结束时序列末尾就是新 user 消息，下次检查自然能切。
        - 本轮内容因此永远不会进摘要，也不会被从上下文移除。

        注意收益口径：一次中途压缩能省的只有「本轮起点之前」那段 token，
        本轮自身一条也省不掉。所以本轮之前本来就不多时放弃是对的，不是漏压。
        另外 split_idx <= 0 表示边界之后全部消息加起来还不足 keep_tokens，同样无内容可压。
        两种放弃都在下一轮开头发言时自然恢复，不属于“压缩卡死”。

        一个常见的误判：看到“本轮内一直 compacted=False”就判定压缩有 bug。
        实际上这正是设计的行为——本轮不被压缩，是轮次不被拆开的必要条件。
        判断是否真的有问题，看的是“下一轮开头发言时到底压没压”（日志里的启动同步压缩）。
        """
        keep_target = self.keep_tokens
        kept_tokens = 0
        split_idx = 0
        # 从末尾向旧回溯，数满 keep_tokens 就停。注意：keep_tokens 只是“切点落在以前时保留多少原文”，
        # 不是“本轮之前至少多少才值得压”的门槛；切点落进本轮时保留区是整个本轮，与 keep_tokens 无关。
        for i in range(len(all_messages) - 1, -1, -1):
            msg_tokens = self._estimate_message_tokens(all_messages[i])
            if kept_tokens + msg_tokens > keep_target:
                split_idx = i + 1
                break
            kept_tokens += msg_tokens
        else:
            split_idx = 0

        # 将近似 token 切分点对齐到下一轮 user 消息。这样摘要以完整的
        # 助手轮次结束，压缩后保留的上下文始终从 user 消息开始。
        # 补充消息（kind='supplement'）也是 role='user'，但属于轮内内容，
        # 不能当成轮次起点，否则会把原始输入和补充切开。
        # 找不到下一个轮次起点就会一路走到列表末尾，由下面的边界判断放弃本次压缩。
        # 两个 while 方向不同：第一个向新找（不能把半个轮次留在保留区），
        # 第二个向旧退（不能把 user 起点切进摘要区）。改任何一个都会破坏“轮次不被拆开”。
        while split_idx < len(all_messages) and not _is_turn_start(all_messages[split_idx]):
            split_idx += 1
        while split_idx > 0 and _is_turn_start(all_messages[split_idx - 1]):
            split_idx -= 1

        # 两种放弃都是“本次不压”，不是错误：
        # split_idx >= len：切点落进了正在跑的这一轮，等下一轮；
        # split_idx <= 0：边界之后总量不足 keep_tokens，压了也省不出空间。
        if split_idx <= 0 or split_idx >= len(all_messages):
            return False
        candidates = all_messages[:split_idx]

        with self._compact_lock:
            self.logger.info(
                "启动同步压缩: session_id=%s candidate_messages=%s",
                session_id,
                len(candidates),
            )
            if self.on_compact_start:
                try:
                    self.on_compact_start()
                except Exception:
                    self.logger.exception("on_compact_start 回调异常")
            try:
                old_summary_row = self.store.summaries.get_latest_summary(session_id)
                existing_summary = old_summary_row["summary_text"] if old_summary_row else ""
                summary_text = self._summarize_messages(
                    candidates, llm=llm, existing_summary=existing_summary, session_id=session_id
                )
                source_until_message_id = candidates[-1]["id"]
                self.store.summaries.save_summary(
                    session_id=session_id,
                    summary_text=summary_text,
                    source_until_message_id=source_until_message_id,
                )
                if self.on_compact_saved:
                    try:
                        self.on_compact_saved(session_id, source_until_message_id)
                    except Exception:
                        self.logger.exception("提交记忆提取任务失败")
                self.logger.info(
                    "同步压缩完成: session_id=%s compacted_messages=%s source_until=%s",
                    session_id,
                    len(candidates),
                    source_until_message_id,
                )
                return True
            except Exception as exc:
                self.logger.exception("同步压缩失败")
                raise RuntimeError("上下文压缩失败，请稍后重试") from exc
            finally:
                if self.on_compact_end:
                    try:
                        self.on_compact_end()
                    except Exception:
                        self.logger.exception("on_compact_end 回调异常")

    def check_and_compact_sync(
        self,
        session_id: str,
        llm: Any,
        recent_dialogue: list[dict[str, Any]] | None = None,
        system_prompt: str = "",
        user_input: str = "",
    ) -> bool:
        """检查上下文大小，超过阈值时同步压缩并返回是否已压缩。

        调用时机（两处，都不是“每轮用户输入一次”）：
        1. build_prompt_messages：用户发消息、组装首轮上下文时；
        2. agent/loop.py turn > 1：每批工具调用跑完、下一次模型请求前。
        所以同一个用户轮次内会被反复调用，这也是下面轮次冷却存在的原因。

        门槛口径注意：compact_threshold 比的是整份上下文（摘要+原文+系统提示词+工具 schema），
        而中途压缩能省下的只有「本轮起点之前」那段。两者口径不同，
        不能因为 total_tokens 超阈值就断定本次该压。
        """
        if not llm:
            return False

        if recent_dialogue is None:
            latest_summary = self.store.summaries.get_latest_summary(session_id)
            after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0

            recent_dialogue = self.store.sessions.get_messages_since(
                session_id=session_id,
                after_message_id=after_message_id,
            )
            recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        # 本轮已在第一次判定中放弃过，本轮内不再重算。
        # 切点不允许越过本轮起点，所以轮次起点不变，后续不论本轮再多多少内容，
        # 结论一定还是“不可压”；重复构建上下文和做 tiktoken 估算是纯浪费
        # （历史日志里单会话可达 195 次白算、每次 167～661ms）。
        turn_start_id = self._current_turn_start_id(recent_dialogue)
        if turn_start_id and turn_start_id == self._compact_skipped_turn_id:
            self._compact_skipped_count += 1
            self.logger.info(
                "本轮已判定不可压缩，跳过后继检查: session_id=%s turn_start=%s skipped=%s",
                session_id,
                turn_start_id,
                self._compact_skipped_count,
            )
            return False
        if turn_start_id:
            self._compact_skipped_turn_id = 0
            self._compact_skipped_count = 0

        total_tokens = (
            self.estimate_context_tokens(session_id, system_prompt, llm, user_input=user_input)
            if system_prompt
            else sum(self._estimate_message_tokens(m) for m in recent_dialogue)
        )
        # 本地只能按单价近似图片成本；服务端回传的 prompt_tokens 是实测值，取两者较大值，
        # 避免估算偏低时错过压缩时机（该会话就是估算 5.5 万、实测 15.1 万，没能触发）。
        total_tokens = max(total_tokens, self.store.sessions.get_prompt_tokens(session_id))
        if total_tokens > self.compact_threshold:
            compacted = self._compact_sync(session_id, recent_dialogue, llm)
            self.logger.info(
                "触发同步压缩: session_id=%s total_tokens=%s threshold=%s compacted=%s",
                session_id,
                total_tokens,
                self.compact_threshold,
                compacted,
            )
            # 本轮压不了就记下轮次起点，本轮内不再重复尝试。
            # 标记靠“新建 MemoryManager 实例”失效：chat.py 每轮 create_run 都会新建，
            # 用户发下一条消息时自然重置，不需要额外的定时器或数据库字段。
            self._compact_skipped_turn_id = 0 if compacted else turn_start_id
            self._compact_skipped_count = 0
            return compacted
        return False

    @staticmethod
    def _current_turn_start_id(messages: list[dict[str, Any]]) -> int:
        """最后一个轮次起点（原始用户输入）的消息 id；补充消息属于轮内内容，不算轮次起点。"""
        for message in reversed(messages):
            if _is_turn_start(message):
                return int(message.get("id") or 0)
        return 0

    @classmethod
    def _estimate_prompt_tokens(cls, messages: list[dict[str, Any]]) -> int:
        """估算已经组装好的模型消息，文本和图片使用统一口径。

        只累加模型真正会读到的文本内容：各 role 的正文、工具调用的函数名与参数。
        不再把整条消息 json.dumps 后计数——那样会把 role / tool_call_id / 引号 /
        花括号等 JSON 结构外壳也算进去，长会话里可虚高 14% 以上，导致过早压缩。
        图片不按正文计价，仍按固定单价单独记账。
        """
        total = 0
        image_count = 0
        for message in messages:
            content = message.get("content", "")
            if isinstance(content, list):
                # 多模态正文：文本片段按 text 计数，图片片段只数张数、按单价记账。
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") == "image_url":
                        image_count += 1
                    else:
                        text = part.get("text")
                        if isinstance(text, str):
                            total += len(_tiktoken_enc.encode_ordinary(text))
            elif isinstance(content, str):
                total += len(_tiktoken_enc.encode_ordinary(content))
            # 工具调用的函数名与参数是真实发给模型的内容，需计入。
            for tool_call in message.get("tool_calls") or []:
                function = tool_call.get("function", {}) if isinstance(tool_call, dict) else {}
                if not isinstance(function, dict):
                    continue
                name = function.get("name", "")
                arguments = function.get("arguments", "")
                if isinstance(name, str):
                    total += len(_tiktoken_enc.encode_ordinary(name))
                if isinstance(arguments, str):
                    total += len(_tiktoken_enc.encode_ordinary(arguments))
        return total + image_count * IMAGE_TOKEN_ESTIMATE

    @staticmethod
    def _truncate_text_tokens(text: str, limit: int) -> str:
        """按 token 截断正文，用于单条超长的用户原话回放。"""
        tokens = _tiktoken_enc.encode_ordinary(text)
        if len(tokens) <= limit:
            return text
        return _tiktoken_enc.decode(tokens[:limit]).rstrip() + "……（此条过长已截断，原文用 read_conversation_turns 检索）"

    def collect_compacted_user_messages(
        self,
        session_id: str,
        until_message_id: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """取压缩区间内的用户原话，供压缩后原文回放。

        从最新往回选，总预算 COMPACTED_USER_MAX_TOKENS；单条超限只截断该条。
        超预算时丢弃最旧的若干条，返回丢弃条数，由调用方在提示里明说。

        为什么每次现取而不存库：原话在 messages 表里已经完整保存，按摘要边界
        重取能保证“摘要到哪，原话就回到哪”，不会因为多次压缩叠加出重复内容。
        代价：原话总量随会话变长而增长，到 20k token 上限后开始丢最旧的段，
        所以很长会话的早期原话可能只剩摘要里的转述（剩原文靠 history_search）。
        """
        if until_message_id <= 0:
            return [], 0
        rows = self.store.sessions.get_user_messages(session_id, until_message_id=until_message_id)

        selected: list[dict[str, Any]] = []
        used = 0
        dropped = 0
        for message in reversed(rows):
            text = (message.get("content") or "").strip()
            parts = [
                part for part in (message.get("attachments") or [])
                if isinstance(part, dict) and part.get("path")
            ]
            if not text and not parts:
                continue
            text = self._truncate_text_tokens(text, COMPACTED_USER_MESSAGE_MAX_TOKENS)
            tokens = len(_tiktoken_enc.encode_ordinary(text))
            if used + tokens > COMPACTED_USER_MAX_TOKENS:
                dropped += 1
                continue
            used += tokens
            selected.append({
                "content": text,
                "kind": message.get("kind") or "user",
                "created_at": message.get("created_at"),
                "attachments": [
                    {"type": part.get("type", "file"), "path": part["path"]}
                    for part in parts
                ],
            })

        selected.reverse()
        self.logger.info(
            "压缩区用户原话回放: session_id=%s kept=%s dropped=%s est_tokens=%s",
            session_id,
            len(selected),
            dropped,
            used,
        )
        return selected, dropped

    def estimate_context_tokens(
        self,
        session_id: str,
        system_prompt: str,
        llm: Any,
        user_input: str = "",
    ) -> int:
        """估算下一次请求的上下文 token 数，不触发压缩或修改状态。"""
        latest_summary = self.store.summaries.get_latest_summary(session_id)
        after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0
        recent_dialogue = self.store.sessions.get_messages_since(
            session_id=session_id,
            after_message_id=after_message_id,
        )
        recent_dialogue = self._clear_old_tool_results(recent_dialogue)
        compacted_user_messages, compacted_dropped = self.collect_compacted_user_messages(
            session_id,
            latest_summary["source_until_message_id"] if latest_summary else 0,
        )

        skills = self.skill_store.list_enabled()
        skill_text = "\n".join(f"- {s['name']}：{s['description']}" for s in skills)
        if len(_tiktoken_enc.encode_ordinary(skill_text)) > SKILL_MAX_TOKENS:
            skills = [{"name": s["name"], "description": ""} for s in skills]

        messages = build_context(
            system_prompt=system_prompt,
            user_input=user_input,
            session_summary=latest_summary["summary_text"] if latest_summary else "",
            summary_scope_end=latest_summary["source_until_message_id"] if latest_summary else 0,
            global_memory=self.file_store.read("global"),
            project_memory=self.file_store.read("project"),
            skills=skills,
            recent_messages=recent_dialogue,
            compacted_user_messages=compacted_user_messages,
            compacted_dropped=compacted_dropped,
        )
        total = self._estimate_prompt_tokens(messages)
        if self.tool_registry is not None:
            total += len(_tiktoken_enc.encode_ordinary(json.dumps(
                self.tool_registry.as_openai_schemas(), ensure_ascii=False,
            )))
        return total

    def estimate_context_breakdown(
        self,
        session_id: str,
        system_prompt: str,
        user_input: str = "",
    ) -> dict[str, int]:
        """估算上下文拆分（系统提示词/工具定义/对话消息），供用量 hover 展示。

        与 estimate_context_tokens 同口径，只是按 role 归类；不会触发压缩或改动状态。
        工具 schema 单独计，对话消息为 user/assistant/tool 之和。
        """
        latest_summary = self.store.summaries.get_latest_summary(session_id)
        scope_end = latest_summary["source_until_message_id"] if latest_summary else 0
        recent_dialogue = self._clear_old_tool_results(self.store.sessions.get_messages_since(
            session_id=session_id, after_message_id=scope_end,
        ))
        compacted_user_messages, compacted_dropped = self.collect_compacted_user_messages(session_id, scope_end)

        skills = self.skill_store.list_enabled()
        skill_text = "\n".join(f"- {s['name']}：{s['description']}" for s in skills)
        if len(_tiktoken_enc.encode_ordinary(skill_text)) > SKILL_MAX_TOKENS:
            skills = [{"name": s["name"], "description": ""} for s in skills]

        messages = build_context(
            system_prompt=system_prompt,
            user_input=user_input,
            session_summary=latest_summary["summary_text"] if latest_summary else "",
            summary_scope_end=scope_end,
            global_memory=self.file_store.read("global"),
            project_memory=self.file_store.read("project"),
            skills=skills,
            recent_messages=recent_dialogue,
            compacted_user_messages=compacted_user_messages,
            compacted_dropped=compacted_dropped,
        )

        def text_tokens(message: dict) -> int:
            content = message.get("content", "")
            n = 0
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        n += len(_tiktoken_enc.encode_ordinary(part["text"]))
            elif isinstance(content, str):
                n += len(_tiktoken_enc.encode_ordinary(content))
            for call in message.get("tool_calls") or []:
                if isinstance(call, dict):
                    fn = call.get("function") or {}
                    if isinstance(fn, dict):
                        n += len(_tiktoken_enc.encode_ordinary(str(fn.get("name") or "")))
                        n += len(_tiktoken_enc.encode_ordinary(str(fn.get("arguments") or "")))
            return n

        system_tokens = 0
        dialogue_tokens = 0
        for message in messages:
            if message.get("role") == "system":
                system_tokens += text_tokens(message)
            else:
                dialogue_tokens += text_tokens(message)

        tools_tokens = 0
        if self.tool_registry is not None:
            tools_tokens = len(_tiktoken_enc.encode_ordinary(json.dumps(
                self.tool_registry.as_openai_schemas(), ensure_ascii=False,
            )))
        return {
            "system_prompt_tokens": system_tokens,
            "tools_tokens": tools_tokens,
            "history_tokens": dialogue_tokens,
            "input_user_tokens": 0,
        }

    def build_prompt_messages(
        self,
        session_id: str,
        system_prompt: str,
        user_input: str,
        llm: Any,
    ) -> list[dict[str, str]]:
        """组装一次模型请求的完整上下文。

        消息顺序：system 提示词 → 压缩说明（摘要 + 用户原话回放，role='user'）
        → 摘要边界之后的原文。被压原文不进上下文，但仍在 messages 表里。

        压缩说明故意用 role='user' 而不是 system：放到 system 会让摘要获得高于
        用户陈述的权重，摘要一旦写错就会压过后面真实的用户话。
        """
        # 加载最新摘要（一个 session 最多一份总摘要）
        latest_summary = self.store.summaries.get_latest_summary(session_id)
        after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0
        combined_summary_text = latest_summary["summary_text"] if latest_summary else ""
        summary_scope_end = latest_summary["source_until_message_id"] if latest_summary else 0

        # 取所有消息（包括 tool_call/tool_result/thinking）
        recent_dialogue = self.store.sessions.get_messages_since(
            session_id=session_id,
            after_message_id=after_message_id,
        )

        # Layer 2: 清除非最近轮次的 compactable 工具结果内容
        recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        # 检查并同步压缩；压缩完成后重新加载摘要和剩余对话再发给模型。
        if self.check_and_compact_sync(
            session_id,
            llm,
            recent_dialogue=recent_dialogue,
            system_prompt=system_prompt,
        ):
            latest_summary = self.store.summaries.get_latest_summary(session_id)
            after_message_id = latest_summary["source_until_message_id"] if latest_summary else 0
            combined_summary_text = latest_summary["summary_text"] if latest_summary else ""
            summary_scope_end = latest_summary["source_until_message_id"] if latest_summary else 0
            recent_dialogue = self.store.sessions.get_messages_since(
                session_id=session_id,
                after_message_id=after_message_id,
            )
            recent_dialogue = self._clear_old_tool_results(recent_dialogue)

        # 压缩区用户原话回放：随摘要一起注入，写在压缩说明的第一部分。
        compacted_user_messages, compacted_dropped = self.collect_compacted_user_messages(
            session_id, summary_scope_end,
        )

        # 读取文件化长期记忆
        global_memory = self.file_store.read("global")
        project_memory = self.file_store.read("project")

        # 注入已启用的 Skill，按 token 长度降级
        skills = self.skill_store.list_enabled()
        skill_text = "\n".join(f"- {s['name']}：{s['description']}" for s in skills)
        estimated_tokens = len(_tiktoken_enc.encode_ordinary(skill_text))
        if estimated_tokens > SKILL_MAX_TOKENS:
            skills = [{"name": s["name"], "description": ""} for s in skills]
            self.logger.info(
                "Skill 全量注入(仅名称): count=%s est_tokens=%s", len(skills), estimated_tokens
            )
        else:
            self.logger.info(
                "Skill 全量注入: count=%s est_tokens=%s", len(skills), estimated_tokens
            )

        messages = build_context(
            system_prompt=system_prompt,
            user_input="",
            session_summary=combined_summary_text,
            summary_scope_end=summary_scope_end,
            global_memory=global_memory,
            project_memory=project_memory,
            skills=skills,
            recent_messages=recent_dialogue,
            compacted_user_messages=compacted_user_messages,
            compacted_dropped=compacted_dropped,
        )
        self.logger.info(
            "构建上下文: session_id=%s summaries=%s recent_messages=%s global_chars=%s project_chars=%s skills=%s",
            session_id,
            1 if latest_summary else 0,
            len(recent_dialogue),
            len(global_memory),
            len(project_memory),
            len(skills),
        )
        return messages

    @staticmethod
    def _estimate_message_tokens(msg: dict[str, Any]) -> int:
        # thinking 不会注入后续模型上下文，也不应触发历史压缩。
        if msg.get("kind") == "thinking":
            return 0
        # 失败原因（kind='error'）只用于界面展示，同样不进上下文。
        if msg.get("kind") == "error":
            return 0
        # tool_call 的正文是空的，实际发给模型的是 tool_args_json。
        if msg.get("kind") == "tool_call":
            content = json.dumps(msg.get("tool_args", {}), ensure_ascii=False)
        else:
            content = msg.get("content", "") or ""
        tokens = max(1, len(_tiktoken_enc.encode_ordinary(content)))
        # 图片挂在 attachments 上，正文只有一句“已读取图片：…”，只看正文会把整张图的
        # 视觉成本算成 0（build_context 渲染后的路径由 _estimate_prompt_tokens 记账）。
        return tokens + _count_image_attachments(msg) * IMAGE_TOKEN_ESTIMATE

    def _clear_old_tool_results(
        self,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """对幂等工具的重复调用（同参数），只保留最后一次结果。"""
        # 建立 tool_call_id → 参数签名 的映射
        call_args: dict[str, str] = {}
        for msg in messages:
            if msg.get("kind") == "tool_call" and msg.get("tool_name") in DEDUP_TOOLS:
                args_key = json.dumps(msg.get("tool_args", {}), ensure_ascii=False, sort_keys=True)
                call_args[msg.get("tool_call_id", "")] = f"{msg['tool_name']}:{args_key}"

        # 找出每个参数签名最后一次出现的 tool_call_id
        last_seen: dict[str, str] = {}
        for msg in messages:
            if msg.get("kind") == "tool_result":
                call_id = msg.get("tool_call_id", "")
                if call_id in call_args:
                    last_seen[call_args[call_id]] = call_id

        # 替换非最后一次的结果
        result = []
        cleared_count = 0
        for msg in messages:
            call_id = msg.get("tool_call_id", "")
            if (
                msg.get("kind") == "tool_result"
                and call_id in call_args
                and call_id != last_seen.get(call_args[call_id])
            ):
                cleared = dict(msg)
                cleared["content"] = "[重复调用已清除]"
                result.append(cleared)
                cleared_count += 1
            else:
                result.append(msg)

        if cleared_count:
            self.logger.info("清除重复工具结果: count=%s", cleared_count)
        return result

    def close(self) -> None:
        if self._owns_store:
            self.store.close()

    def set_tool_registry(self, tool_registry) -> None:
        self.tool_registry = tool_registry

    def record_prompt_tokens(self, tokens: int) -> None:
        """记录模型返回的实际 prompt token 数，供 UI 优先展示。"""
        if tokens > 0 and self.on_prompt_tokens:
            try:
                self.on_prompt_tokens(tokens)
            except Exception:
                self.logger.exception("记录模型 prompt token 失败")

    def list_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.store.sessions.list_sessions(limit=limit, project_id=self.project_id)

    def list_skills(self) -> list[dict[str, Any]]:
        return self.skill_store.list_all()

    def set_skill_enabled(self, name: str, enabled: bool) -> bool:
        return self.skill_store.set_enabled(name, enabled)

    def delete_skill(self, name: str) -> bool:
        return self.skill_store.delete(name)

    def update_session_title(self, session_id: str, title: str) -> None:
        self.store.sessions.update_title(session_id, title)

    def get_last_session(self) -> dict[str, Any] | None:
        return self.store.sessions.get_last_session()

    def delete_session(self, session_id: str) -> bool:
        # 清理该 session 的持久化工具结果
        tool_result_dir = USER_DATA_DIR / "tool_results" / session_id
        if tool_result_dir.exists():
            shutil.rmtree(tool_result_dir)
            self.logger.info("清理工具结果: session_id=%s", session_id)
        deleted = self.store.sessions.delete_session(session_id)
        if deleted and self.events:
            self.events.detach_session(session_id)
        return deleted

    @staticmethod
    def _summary_dialogue(
        messages: list[dict[str, Any]],
    ) -> str:
        """把待压缩区间还原成纯对话正文，供摘要使用。

        只保留用户消息和助手回复的正文及附件路径；thinking 是推理过程，
        tool_call / tool_result 是过程痕迹，memory 类工具更与会话无关，
        它们都不进入摘要（原文仍在 messages 表中可检索）。
        """
        lines: list[str] = []
        for m in messages:
            kind = m.get("kind")
            if kind in {"tool_call", "tool_result"} and m.get("tool_name") in MEMORY_TOOLS:
                # 记忆是独立存储、每次请求单独注入，不属于会话内容；这层判断在
                # 将来恢复“工具摘要”时仍要保证记忆工具整类跳过。
                continue
            if kind not in {"user", "supplement", "assistant"}:
                # 其余工具参数、工具输出和 thinking 都是过程痕迹，原文仍可检索。
                continue
            content = (m.get("content") or "").strip()
            parts = [
                part for part in (m.get("attachments") or [])
                if isinstance(part, dict) and part.get("path")
            ]
            if not content and not parts:
                continue
            prefix = "用户（补充）" if kind == "supplement" else ("用户" if m.get("role") == "user" else "助手")
            lines.append(f"{prefix}: {content}" if content else f"{prefix}:（仅附件）")
            for part in parts:
                lines.append(f"附件引用（{part.get('type', 'file')}）：{part['path']}")
        return "\n\n".join(lines)

    def _summarize_messages(
        self,
        messages: list[dict[str, Any]],
        llm: Any,
        existing_summary: str = "",
        session_id: str | None = None,
    ) -> str:
        dialogue_text = self._summary_dialogue(messages)
        if not dialogue_text:
            # 该区间只有工具调用、记忆查询或思考，没有可复述的对话正文。
            # 有旧摘要就沿用；没有则写一条明说“无正文”的占位，避免边界推进后
            # 该段上下文彻底消失（原文仍可用检索工具取回）。
            self.logger.info("压缩区间没有对话正文: has_existing=%s", bool(existing_summary))
            if existing_summary and existing_summary.strip():
                return existing_summary.strip()
            return (
                "（本段历史只有工具调用、记忆查询和推理过程，没有用户提问或助手答复正文；"
                "需要细节时用 history_search、read_conversation_turns 和 read_call_records 检索原文。）"
            )

        if existing_summary and existing_summary.strip():
            merge_hint = (
                "你在为一个长任务写交接说明。材料分两部分：\n"
                "【第一部分】是上一次压缩时留下的旧交接说明；\n"
                "【第二部分】是从上次压缩结束到现在的新对话。\n"
                "请把两部分合并成一份新的交接说明，让下一个模型看完就能接着干。\n\n"
                f"{SUMMARY_RULES}"
                "合并要求：\n"
                "- 旧说明里的“用户明确要求”“用户要求”这类段落直接丢弃，不搬运：用户原话会另行以原文提供；\n"
                "- 旧说明里的待办和“待确认”事项，只有在本次对话里能找到明确证据（已执行、已否决、用户已确认）时才更新状态，否则不写；\n"
                "- 新对话推翻旧结论时，只保留新结论，并写明旧结论被否决（一行原因）；\n"
                "- 同一件事在两部分里各说一遍时只留一版。\n\n"
                f"【第一部分：旧交接说明】\n{existing_summary.strip()}\n\n"
                f"【第二部分：新对话】\n{dialogue_text}"
            )
            prompt_content = f"请合并生成新的交接说明：\n\n{merge_hint}"
        else:
            prompt_content = (
                "你在为一个长任务写交接说明，目的是让下一个模型直接接着干活，不重复已完成的工作。\n\n"
                f"{SUMMARY_RULES}"
                f"\n对话正文：\n\n{dialogue_text}"
            )

        prompt_messages = [
            {
                "role": "system",
                "content": "你是严谨的中文技术交接作者，只写事实和结论，不堆砌过程。",
            },
            {
                "role": "user",
                "content": prompt_content,
            },
        ]
        def on_compact_usage(info: dict) -> None:
            if not session_id:
                return
            try:
                self.store.usage.record(
                    run_id=None,
                    session_id=session_id,
                    project_id=self.project_id,
                    provider_id=None,
                    model_id=getattr(llm, "model", None),
                    started_at=time.time(),
                    prompt_tokens=info.get("prompt_tokens") or 0,
                    cached_tokens=info.get("cached_tokens"),
                    completion_tokens=info.get("completion_tokens") or 0,
                    scene="compact",
                    owner_key=f"compact:{session_id}:{time.time():.0f}",
                )
            except Exception:
                self.logger.exception("记录压缩用量失败")

        summary = llm.complete_text(
            messages=prompt_messages,
            temperature=0.3,
            on_usage=on_compact_usage,
        )
        self.logger.info("LLM 生成会话摘要: length=%s", len(summary))
        cleaned = (summary or "").strip()
        if not cleaned:
            # 模型返回空正文时不能把空摘要写库，否则摘要注入直接失效、旧摘要也丢了。
            self.logger.warning("摘要模型返回空正文，沿用原摘要")
            return (existing_summary or "").strip() or (
                "（本段历史的摘要生成失败，仅有工具调用和推理过程；需要细节时用 history_search、"
                "read_conversation_turns 和 read_call_records 检索原文。）"
            )
        # 只存正文；展示时的【当前会话摘要】标题与检索提示由 build_context 统一添加。
        return cleaned
