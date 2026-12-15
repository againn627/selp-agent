"""Turn-based conversation evidence for memory tasks."""

from __future__ import annotations

from bisect import bisect_right
import json
import re
from typing import Any

from ..agent.supplement import SUPPLEMENT_MARKER
from ..config import USER_DATA_DIR
from ..timefmt import format_timestamp


# 单次检索返回的条数上限，避免一次把整段历史拉进上下文
SEARCH_MAX_LIMIT = 20

# full 模式下工具调用和工具结果合成一条记录，参数和结果默认截断，
# 完整内容用 read_call_records 按消息 ID 定向读取。
FULL_ARGS_CHARS = 200
FULL_RESULT_CHARS = 200
# 预算不够时参数先降到这个长度、再退到 0；完整内容由 read_call_records 查
FULL_ARGS_MIN = 100
# full 渲染时工具结果只从库里取这么长，避免为了截断把几十 k 的正文整个读进内存
FULL_RESULT_HEAD = 1200
# 截断后的记录里标出完整内容的入口，模型只认这一个工具名
READ_CALL_TOOL = "read_call_records"
# 运行中补充的标记：补充也是用户输入，但带固定前缀让模型分得清哪句是中途追加的要求
SUPPLEMENT_PREFIX = SUPPLEMENT_MARKER
# read_call_records 单次分页默认长度与上限、单次批量返回的字符预算
READ_PAGE_DEFAULT = 4000
READ_PAGE_MAX = 15000
READ_BUDGET_CHARS = 20000
READ_BATCH_MAX = 10


def _clip(text: str, limit: int) -> tuple[str, bool]:
    """按字符数截断，返回（正文，是否被截断）。limit<=0 表示不返回正文。"""
    if limit <= 0:
        return "", bool(text)
    if len(text) <= limit:
        return text, False
    return text[:limit] + "…", True


def _keep_code(row, item: dict[str, Any]) -> None:
    """code=OK 是每条常态，不占字符；只有失败的 code 对模型有判断价值。"""
    code = row["code"]
    if code and code != "OK":
        item["code"] = code


class ConversationHistory:
    def __init__(self, store) -> None:
        self.store = store

    def _result_path(self, session_id: str, tool_call_id: str):
        if not tool_call_id:
            return None
        root = (USER_DATA_DIR / "tool_results").resolve()
        path = (root / session_id / f"{tool_call_id}.txt").resolve()
        return path if path.is_relative_to(root / session_id) and path.is_relative_to(root) else None

    def get_summary(self, session_id: str, until_message_id: int | None = None,
                    before_message_id: int | None = None, summary: dict | None = None) -> dict | None:
        """Use only a summary that cannot conceal this task's unextracted messages."""
        if summary is None:
            summary = (self.store.compactions.get_summary_for_boundary(session_id, until_message_id)
                       if until_message_id is not None else self.store.compactions.get_latest_summary(session_id))
        boundary = int((summary or {}).get("source_until_message_id", 0))
        if not summary or not summary.get("summary_text") or boundary <= 0:
            return None
        if until_message_id is not None and max(boundary, summary["anchor_message_id"]) > until_message_id:
            return None
        if before_message_id is not None and boundary >= before_message_id:
            return None
        return dict(summary)

    def turns(self, session_id: str, until_message_id: int | None = None,
              after_message_id: int = 0) -> list[dict[str, Any]]:
        """Find whole turns without loading tool bodies or reasoning into memory."""
        rows = self.store.fetchall(
            """SELECT id, role, kind, created_at, run_id FROM messages
               WHERE session_id = ? AND kind != 'thinking' ORDER BY id""", (session_id,),
        )
        runs = self.store.fetchall(
            "SELECT id, status, started_at, finished_at FROM runs WHERE session_id = ? ORDER BY started_at",
            (session_id,),
        )
        run_map = {run["id"]: run for run in runs}
        groups_by_run: dict[str, list] = {}
        for row in rows:
            groups_by_run.setdefault(row["run_id"], []).append(row)
        groups = list(groups_by_run.values())
        turns = []
        for group in groups:
            visible = [row for row in group if row["id"] > after_message_id
                       and (until_message_id is None or row["id"] <= until_message_id)]
            if not visible:
                continue
            user, last = group[0], visible[-1]
            # kind='error' 是失败原因，不是助手答复：它不参与“是否已答复”的判断，
            # 但要跟着这一轮一起读出来，否则历史里只剩“那轮失败了”。
            failed = last["kind"] == "error"
            answered = [row for row in visible if row["kind"] != "error"]
            last_answer = answered[-1] if answered else last
            terminal = last_answer["kind"] == "assistant" and last_answer["id"] == group[-1]["id"]
            status = "completed" if terminal else "incomplete"
            run = run_map.get(user["run_id"])
            if run:
                status = run["status"]
            if last["id"] != group[-1]["id"]:
                status = "partial"
            turns.append({
                "run_id": user["run_id"], "anchor_message_id": visible[0]["id"], "start_message_id": visible[0]["id"],
                "end_message_id": last["id"], "message_count": len(visible), "status": status,
                "final_message_id": last_answer["id"] if terminal and status == "completed" else None,
                "error_message_id": last["id"] if failed else None,
                **({"truncated_start": True} if visible[0]["id"] != user["id"] else {}),
            })
        return turns

    def turn_ending_at(self, session_id: str, message_id: int) -> dict[str, Any] | None:
        """找结束于 message_id 的那一轮，用来判断这批边界是否卡在未完成的轮次上。"""
        turns = self.turns(session_id, message_id)
        for turn in reversed(turns):
            if int(turn["end_message_id"]) <= message_id:
                return turn
        return None

    def _turn_rows(self, session_id: str, turn: dict[str, Any], mode: str):
        """取一轮要渲染的消息：io 只取用户输入和首尾答复，full 取整轮过程。"""
        if mode == "io":
            condition = "id >= ? AND id <= ? AND (kind IN ('user', 'supplement') OR id IN (?, ?))"
            # 补充也是用户输入：io 要把这一轮里所有 kind='supplement' 都带上，
            # 否则“比如军事新闻”这类中途追加的要求会丢，模型的结论看起来就像凭空变的。
            params = (turn["start_message_id"], turn["end_message_id"],
                      turn.get("final_message_id") or 0, turn.get("error_message_id") or 0)
        else:
            condition = "id >= ? AND id <= ? AND kind != 'thinking'"
            params = (turn["start_message_id"], turn["end_message_id"])
        return self.store.fetchall(
            """SELECT id, role, kind, created_at, code, attachments, tool_name, tool_call_id, tool_args_json,
                      LENGTH(content) AS total_chars,
                      CASE WHEN kind = 'tool_result' THEN SUBSTR(content, 1, ?) ELSE content END AS content
               FROM messages WHERE session_id = ? AND """ + condition + " ORDER BY id",
            (FULL_RESULT_HEAD, session_id, *params),
        )

    def render(self, session_id: str, turn: dict[str, Any], mode: str = "io",
               args_chars: int = FULL_ARGS_CHARS,
               result_chars: int = FULL_RESULT_CHARS,
               rows: list | None = None) -> dict[str, Any]:
        if mode not in {"io", "full"}:
            raise ValueError("mode 必须是 io 或 full")
        if rows is None:
            rows = self._turn_rows(session_id, turn, mode)
        if mode == "io":
            return {**turn, "mode": mode, "messages": [self._io_message(row) for row in rows]}
        # full：工具调用与结果合成一条证据，时刻放到轮次上，省掉每条消息重复的时间戳。
        rendered = {**turn, "mode": mode,
                    "messages": self._full_messages(session_id, rows, args_chars, result_chars)}
        if rows:
            rendered["at"] = self._timestamp(rows[0]["created_at"])
        return rendered

    def _io_message(self, row) -> dict[str, Any]:
        """一轮的用户输入与首尾答复；空字段不占位。"""
        content = row["content"]
        if row["kind"] == "supplement":
            # 固定前缀让模型一眼看出这是执行中途追加的要求，不是新一轮提问。
            content = f"{SUPPLEMENT_PREFIX}{(content or '').strip()}"
        item = {"id": row["id"], "role": row["role"], "kind": row["kind"],
                "created_at": self._timestamp(row["created_at"]), "content": content}
        _keep_code(row, item)
        attachments = json.loads(row["attachments"] or "[]")
        if attachments:
            item["attachments"] = attachments
        return item

    def _full_messages(self, session_id: str, rows, args_chars: int,
                       result_chars: int) -> list[dict[str, Any]]:
        """把一轮过程压成证据列表：同一次工具调用与它的结果合并为一条。

        参数和结果默认截断，被截断或另存文件的记录带 read_with，模型据此用
        read_call_records 读取完整内容，不需要在轮次里再翻一遍原文。
        """
        messages: list[dict[str, Any]] = []
        index: dict[str, dict[str, Any]] = {}
        for row in rows:
            kind = row["kind"]
            if kind == "tool_call":
                arguments = row["tool_args_json"] or "{}"
                item = {"id": row["id"], "kind": "tool", "tool_name": row["tool_name"] or ""}
                shown, truncated = _clip(arguments, args_chars)
                if shown:
                    item["arguments"] = shown
                if truncated:
                    item["arguments_chars"] = len(arguments)
                    item["read_with"] = READ_CALL_TOOL
                messages.append(item)
                if row["tool_call_id"]:
                    index[row["tool_call_id"]] = item
                continue
            if kind == "tool_result":
                call_id = row["tool_call_id"] or ""
                item = index.get(call_id)
                if item is None:
                    # 调用记录被摘要切在轮外时只剩结果，单独成条仍可读取。
                    item = {"id": row["id"], "kind": "tool", "tool_name": row["tool_name"] or ""}
                    messages.append(item)
                    if call_id:
                        index[call_id] = item
                item["result_id"] = row["id"]
                self._attach_result(session_id, row, item, result_chars)
                continue
            item = {"id": row["id"], "role": row["role"], "content": row["content"] or ""}
            if row["kind"] == "supplement":
                # full 同样标出补充：这一句是中途追加的要求，不是新一轮提问。
                item["content"] = f"{SUPPLEMENT_PREFIX}{item['content'].strip()}"
            attachments = json.loads(row["attachments"] or "[]")
            if attachments:
                item["attachments"] = attachments
            _keep_code(row, item)
            messages.append(item)
        return messages

    def _attach_result(self, session_id: str, row, item: dict[str, Any], result_chars: int) -> None:
        """把工具结果并进调用记录；正文超长或另存文件时给出可读的开头 + 完整读取入口。"""
        body = str(row["content"] or "")
        total = int(row["total_chars"] or 0)
        path = self._result_path(session_id, row["tool_call_id"] or "")
        external = path is not None and path.is_file()
        archived = body.startswith("工具结果超过 50000 字符")
        shown, truncated = _clip(body, result_chars)
        if result_chars > 0:
            item["result"] = shown
        # total 比取回来的正文长，说明库里还有更多内容，给读取入口。
        if truncated or archived or total > len(body):
            item["result_chars"] = total or None
            item["read_with"] = READ_CALL_TOOL
        if archived and not external:
            item["original_unavailable"] = True

    def read_turns(self, session_id: str, anchor_message_id: int = 0, count: int = 3,
                   mode: str = "io", direction: str = "forward",
                   until_message_id: int | None = None, summary: dict | None = None,
                   max_chars: int | None = None) -> dict[str, Any]:
        """按轮读取原文；full 超出字符预算时逐级降级，不报错让调用方重试。"""
        if count < 0 or direction not in {"forward", "backward"}:
            raise ValueError("count 必须非负；direction 必须是 forward 或 backward")
        if mode not in {"io", "full"}:
            raise ValueError("mode 必须是 io 或 full")
        summary_end = int((summary or {}).get("source_until_message_id", 0))
        if until_message_id is not None and max(summary_end, int((summary or {}).get("anchor_message_id", 0))) > until_message_id:
            raise ValueError("摘要晚于本次任务边界")
        turns = self.turns(session_id, until_message_id, after_message_id=summary_end)
        summary_only = False
        if not anchor_message_id:
            selected = turns[-count:] if count else turns
        else:
            anchor = self.store.fetchone(
                "SELECT id FROM messages WHERE session_id = ? AND id = ?", (session_id, anchor_message_id),
            )
            if not anchor or (until_message_id is not None and anchor_message_id > until_message_id):
                raise ValueError("anchor_message_id 必须是该会话可读取范围内的消息 ID")
            if summary and anchor_message_id <= summary_end:
                selected, summary_only = [], True
            else:
                position = bisect_right([turn["anchor_message_id"] for turn in turns], anchor_message_id) - 1
                if position < 0:
                    raise ValueError("该消息没有对应的用户轮次")
                if direction == "forward":
                    selected = turns[position:position + count] if count else turns[position:]
                else:
                    selected = turns[max(0, position - count + 1):position + 1] if count else turns[:position + 1]
        first = turns.index(selected[0]) if selected else 0
        last = turns.index(selected[-1]) if selected else -1
        result = {
            "session_id": session_id,
            "previous_message_id": turns[first - 1]["anchor_message_id"] if selected and first > 0 else None,
            "next_message_id": turns[0]["anchor_message_id"] if summary_only and turns else (
                turns[last + 1]["anchor_message_id"] if selected and last + 1 < len(turns) else None),
            "background_summary": summary if first == 0 else None,
            "summary_boundary_message_id": summary_end or None,
            "history_start_reached": first == 0,
        }
        # full 的预算从宽到严：先截参数和结果，再只留参数，参数再缩短，最后退到纯索引；
        # io 只有一轮的首尾正文，不做降级。
        if mode == "io":
            return {**result, "turns": [self.render(session_id, turn, "io") for turn in selected]}
        loaded = [(turn, self._turn_rows(session_id, turn, mode)) for turn in selected]
        budgets = [(FULL_ARGS_CHARS, FULL_RESULT_CHARS), (FULL_ARGS_CHARS, 0), (FULL_ARGS_MIN, 0), (0, 0)]
        for args_chars, result_chars in budgets:
            payload = {**result, "turns": [
                self.render(session_id, turn, mode, args_chars, result_chars, rows)
                for turn, rows in loaded
            ]}
            size = len(json.dumps(payload, ensure_ascii=False))
            if max_chars is None or size <= max_chars:
                return payload
        # 装不下时只给轮次坐标和工具调用计数，不再逐条列空记录，避免硬报错把路堵死。
        payload = {**result, "turns": [self._turn_index(turn, rows) for turn, rows in loaded]}
        payload["truncated_note"] = (
            "这些轮次的过程记录过多，只返回了轮次坐标和工具调用次数；需要具体过程时"
            f"缩小 count，或按消息 ID 用 {READ_CALL_TOOL} 定向读取。"
        )
        return payload

    def _turn_index(self, turn: dict[str, Any], rows) -> dict[str, Any]:
        """只给轮次坐标和按工具名聚合的调用次数，不给正文。"""
        counts: dict[str, int] = {}
        for row in rows:
            if row["kind"] == "tool_call":
                name = row["tool_name"] or "未知工具"
                counts[name] = counts.get(name, 0) + 1
        return {"anchor_message_id": turn["anchor_message_id"],
                "messages": f"#{turn['start_message_id']}–#{turn['end_message_id']}",
                "at": self._timestamp(rows[0]["created_at"]) if rows else "",
                "tools": counts}

    def context(self, session_id: str, start: int, end: int, summary: dict | None = None,
                extract: bool = True) -> dict[str, Any]:
        summary_end = int((summary or {}).get("source_until_message_id", 0))
        if not summary or summary_end >= (start if extract else end + 1):
            summary, summary_end = None, 0
        turns = self.turns(session_id, end, after_message_id=summary_end)
        if not extract:
            start = summary_end + 1
        current = [turn for turn in turns if turn["end_message_id"] >= start]
        first = current[0]["anchor_message_id"] if current else start
        prior = [turn for turn in turns if turn["end_message_id"] < first]
        selected, size = [], 0
        for turn in reversed(prior):
            if selected and size + turn["message_count"] > 50:
                break
            selected.append(turn)
            size += turn["message_count"]
            if size >= 50:
                break
        return {
            "background_summary": summary if len(selected) == len(prior) else None,
            "earlier_turns": [self.render(session_id, turn) for turn in reversed(selected)],
            "new_turns" if extract else "turns": [self.render(session_id, turn) for turn in current],
            "previous_message_id": prior[-len(selected) - 1]["anchor_message_id"] if len(selected) < len(prior) else None,
            "summary_boundary_message_id": summary_end or None,
            "history_start_reached": len(selected) == len(prior),
        }

    def read_call_records(self, session_id: str, ids: list[int], part: str = "both",
                          offset: int = 0, max_chars: int = READ_PAGE_DEFAULT) -> dict[str, Any]:
        """读取工具调用的入参和结果，支持一次读多条。

        ids 给调用记录 ID 或结果记录 ID 都可以：后端按 tool_call_id 把两半配成
        一条记录返回。part 选 both / args / result；offset 和 max_chars 控制
        单条正文的分页，结果另存文件时直接读文件。
        """
        wanted = list(dict.fromkeys(int(item) for item in ids or [] if int(item) > 0))
        if not wanted:
            raise ValueError("ids 至少要有一个消息 ID")
        if len(wanted) > READ_BATCH_MAX:
            raise ValueError(f"一次最多读取 {READ_BATCH_MAX} 条调用记录")
        if part not in {"both", "args", "result"}:
            raise ValueError("part 必须是 both、args 或 result")
        placeholders = ", ".join("?" * len(wanted))
        rows = self.store.fetchall(
            f"""SELECT id, kind, content, tool_name, tool_call_id, tool_args_json
                FROM messages WHERE session_id = ? AND id IN ({placeholders})""",
            (session_id, *wanted),
        )
        found = {int(row["id"]): row for row in rows}
        missing = [item for item in wanted if item not in found]
        if missing:
            raise ValueError(f"这些消息不属于本会话：{missing}")
        # 同一 tool_call_id 的调用与结果两半一起取回，模型给哪一个 ID 都能读到。
        call_ids = [row["tool_call_id"] for row in rows if row["tool_call_id"]]
        paired: dict[str, list] = {}
        if call_ids:
            marks = ", ".join("?" * len(call_ids))
            for row in self.store.fetchall(
                f"""SELECT id, kind, content, tool_name, tool_call_id, tool_args_json
                    FROM messages WHERE session_id = ? AND tool_call_id IN ({marks})
                    ORDER BY id""",
                (session_id, *call_ids),
            ):
                paired.setdefault(row["tool_call_id"], []).append(row)
        page = min(max(int(max_chars), 1), READ_PAGE_MAX,
                   max(READ_BUDGET_CHARS // len(wanted), 1))
        start = max(int(offset), 0)
        records = []
        for message_id in wanted:
            row = found[message_id]
            group = paired.get(row["tool_call_id"] or "", [row])
            call = next((item for item in group if item["kind"] == "tool_call"), None)
            result = next((item for item in group if item["kind"] == "tool_result"), None)
            if call is None and result is None:
                raise ValueError(f"消息 #{message_id} 不是工具调用或工具结果")
            record: dict[str, Any] = {
                "id": int(call["id"]) if call else None,
                "result_id": int(result["id"]) if result else None,
                "tool_name": (call or result)["tool_name"] or "",
            }
            if part in {"both", "args"}:
                if call is None:
                    record["arguments_note"] = "这次调用的入参记录已不在会话里"
                else:
                    arguments = str(call["tool_args_json"] or "{}")
                    record["arguments"], record["arguments_chars"], record["args_next_offset"] = \
                        self._paginate(arguments, start, page)
            if part in {"both", "result"}:
                if result is None:
                    record["result_note"] = "这次调用没有保存工具结果"
                else:
                    body, note = self._call_result_body(session_id, result)
                    if note:
                        record["result_note"] = note
                    else:
                        record["result"], record["result_chars"], record["next_offset"] = \
                            self._paginate(body, start, page)
            records.append(record)
        return {"records": records}

    def _call_result_body(self, session_id: str, row) -> tuple[str, str]:
        """工具结果原文：另存到文件时读文件，文件丢了返回说明而不是假装读到。"""
        content = str(row["content"] or "")
        path = self._result_path(session_id, row["tool_call_id"] or "")
        if path is not None and path.is_file():
            return path.read_text(encoding="utf-8"), ""
        if content.startswith("工具结果超过 50000 字符"):
            return "", "完整工具结果文件已不存在，只能看到预览"
        return content, ""

    @staticmethod
    def _paginate(text: str, start: int, page: int) -> tuple[str, int, int | None]:
        begin = min(start, len(text))
        end = min(len(text), begin + page)
        return text[begin:end], len(text), end if end < len(text) else None

    # ------------------------------------------------------------------
    # 历史检索：只在最新摘要覆盖的区间内定位用户输入和最终答复
    # ------------------------------------------------------------------

    @staticmethod
    def _search_terms(query: str) -> list[str]:
        """按空格、逗号、分号切分，小写去重并保留首次出现的顺序（即关键词优先级）。"""
        terms = list(dict.fromkeys(
            term.lower() for term in re.split(r"[\s,，;；]+", query.strip()) if term
        ))
        if not terms or len(terms) > 8:
            raise ValueError("请输入 1–8 个关键词，用空格分隔")
        return terms

    def _turn_ids(self, session_id: str, scope_end: int) -> list[int]:
        """轮次起点：补充不单独开头，它的归属应与所在轮次一致。"""
        rows = self.store.fetchall(
            """SELECT id FROM messages
               WHERE session_id = ? AND role = 'user' AND kind = 'user' AND id <= ?
               ORDER BY id""",
            (session_id, scope_end),
        )
        return [int(row["id"]) for row in rows]

    def _messages_by_id(self, session_id: str, message_ids: list[int]) -> dict[int, Any]:
        if not message_ids:
            return {}
        placeholders = ",".join("?" for _ in message_ids)
        rows = self.store.fetchall(
            f"""SELECT id, role, kind, content, created_at FROM messages
                WHERE session_id = ? AND id IN ({placeholders})""",
            (session_id, *message_ids),
        )
        return {int(row["id"]): row for row in rows}

    @staticmethod
    def _snippet(content: str, terms: list[str]) -> str:
        """截取首个命中词前 150 字和后 150 字。"""
        lowered = content.lower()
        positions = [lowered.find(term) for term in terms]
        found = [position for position in positions if position >= 0]
        if not found:
            return content[:300]
        start = max(0, min(found) - 150)
        end = start + 300
        text = content[start:end]
        return ("…" if start > 0 else "") + text + ("…" if end < len(content) else "")

    @staticmethod
    def _timestamp(value: Any) -> str:
        """把 REAL 时间戳转成可读的本地时间，避免模型看到浮点数；已格式化值原样返回。"""
        if isinstance(value, str):
            return value
        return format_timestamp(value)

    def _history_index(self, session_id: str, scope_end: int, limit: int, offset: int) -> dict[str, Any]:
        """无关键词时返回已压缩区间的用户轮次索引，最近的在前。"""
        turns = [turn for turn in self.store.sessions.get_user_turns(session_id) if turn["id"] <= scope_end]
        turns.reverse()
        return {
            "scope": f"消息 #1–#{scope_end}",
            "total": len(turns),
            "results": [
                {"anchor_message_id": turn["id"], "preview": turn["content"][:80]}
                for turn in turns[offset:offset + limit]
            ],
            "next_offset": offset + limit if offset + limit < len(turns) else None,
        }

    def search(self, session_id: str, query: str = "", limit: int = 8, offset: int = 0) -> dict[str, Any]:
        """在最新摘要覆盖的区间 [1, scope_end] 内检索用户输入与最终答复。

        只搜人话：工具调用和工具结果的机械输出精度低，需要的细节走 read_turns(mode="full")。
        多个关键词为 OR 匹配，按输入顺序递减加权，命中首个关键词的结果排在前面。
        """
        summary = self.store.compactions.get_latest_summary(session_id)
        scope_end = int((summary or {}).get("source_until_message_id", 0))
        if scope_end <= 0:
            return {"message": "本会话尚未压缩，全部消息仍在上下文中，无需检索历史原文"}
        limit = min(max(int(limit), 1), SEARCH_MAX_LIMIT)
        offset = max(int(offset), 0)
        if not query.strip():
            return self._history_index(session_id, scope_end, limit, offset)

        terms = self._search_terms(query)
        weights = [(term, len(terms) - index) for index, term in enumerate(terms)]
        score_expr = " + ".join(
            f"CASE WHEN instr(lower(content), ?) > 0 THEN {weight} ELSE 0 END" for _, weight in weights
        )
        count_expr = " + ".join(
            "CASE WHEN instr(lower(content), ?) > 0 THEN 1 ELSE 0 END" for _ in weights
        )
        params = tuple([term for term, _ in weights] * 2 + [session_id, scope_end])
        ranked = self.store.fetchall(
            f"""SELECT id, score, matched_count FROM (
                    SELECT id, ({score_expr}) AS score, ({count_expr}) AS matched_count
                    FROM messages
                    WHERE session_id = ? AND kind IN ('user', 'supplement', 'assistant') AND id <= ?
                ) WHERE score > 0
                ORDER BY score DESC, matched_count DESC, id DESC""",
            params,
        )

        turn_ids = self._turn_ids(session_id, scope_end)
        kept: list[tuple[int, int]] = []
        per_turn: dict[int, int] = {}
        for row in ranked:
            position = bisect_right(turn_ids, int(row["id"]))
            turn_id = turn_ids[position - 1] if position else 0
            # 同一轮最多 2 条，避免一个工具调用密集的轮次占满全部名额
            if not turn_id or per_turn.get(turn_id, 0) >= 2:
                continue
            per_turn[turn_id] = per_turn.get(turn_id, 0) + 1
            kept.append((turn_id, int(row["id"])))

        page = kept[offset:offset + limit]
        contents = self._messages_by_id(session_id, [message_id for _, message_id in page])
        results = []
        for turn_id, message_id in page:
            row = contents.get(message_id)
            if row is None:
                continue
            snippet = self._snippet(str(row["content"] or ""), [term for term, _ in weights])
            if row["kind"] == "supplement":
                snippet = f"{SUPPLEMENT_PREFIX}{snippet}"
            results.append({"anchor_message_id": turn_id, "message_id": message_id,
                            "role": row["role"], "kind": row["kind"],
                            "created_at": self._timestamp(row["created_at"]),
                            "snippet": snippet})

        result = {
            "scope": f"消息 #1–#{scope_end}",
            "total": len(kept),
            "results": results,
            "next_offset": offset + limit if offset + limit < len(kept) else None,
        }
        if not kept:
            result["message"] = f"已检索消息 #1–#{scope_end}，未命中"
        return result
