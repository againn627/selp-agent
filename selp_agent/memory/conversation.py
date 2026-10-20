"""Turn-based conversation evidence for memory tasks."""

from __future__ import annotations

from bisect import bisect_right
import json
from typing import Any

from ..config import USER_DATA_DIR


LARGE_RESULT_CHARS = 4000


class ConversationHistory:
    def __init__(self, store) -> None:
        self.store = store

    def _result_path(self, session_id: str, tool_call_id: str):
        if not tool_call_id:
            return None
        root = (USER_DATA_DIR / "tool_results").resolve()
        path = (root / session_id / f"{tool_call_id}.txt").resolve()
        return path if path.is_relative_to(root / session_id) and path.is_relative_to(root) else None

    def turns(self, session_id: str, until_message_id: int | None = None) -> list[dict[str, Any]]:
        """Find whole turns without loading tool bodies or reasoning into memory."""
        rows = self.store.fetchall(
            """SELECT id, role, kind, created_at FROM messages
               WHERE session_id = ? AND kind != 'thinking' ORDER BY id""", (session_id,),
        )
        runs = self.store.fetchall(
            "SELECT status, started_at, finished_at FROM runs WHERE session_id = ? ORDER BY started_at",
            (session_id,),
        )
        run_starts = [run["started_at"] for run in runs]
        groups: list[list] = []
        for row in rows:
            if row["role"] == "user" and row["kind"] == "user":
                groups.append([])
            if groups:
                groups[-1].append(row)
        turns = []
        for group in groups:
            visible = [row for row in group if until_message_id is None or row["id"] <= until_message_id]
            if not visible:
                continue
            user, last = visible[0], visible[-1]
            terminal = last["kind"] == "assistant" and last["id"] == group[-1]["id"]
            status = "completed" if terminal else "incomplete"
            run_index = bisect_right(run_starts, user["created_at"]) - 1
            if run_index >= 0:
                run = runs[run_index]
                if run["finished_at"] is None or run["finished_at"] >= user["created_at"]:
                    status = run["status"]
            if len(visible) != len(group):
                status = "partial"
            turns.append({
                "turn_id": user["id"], "start_message_id": user["id"],
                "end_message_id": last["id"], "message_count": len(visible), "status": status,
                "final_message_id": last["id"] if terminal and status == "completed" else None,
            })
        return turns

    def render(self, session_id: str, turn: dict[str, Any], mode: str = "io") -> dict[str, Any]:
        if mode not in {"io", "full"}:
            raise ValueError("mode 必须是 io 或 full")
        if mode == "io":
            ids = [turn["turn_id"], turn["final_message_id"] or turn["turn_id"]]
            condition, params = "id IN (?, ?)", tuple(ids)
        else:
            condition = "id >= ? AND id <= ? AND kind != 'thinking'"
            params = (turn["start_message_id"], turn["end_message_id"])
        rows = self.store.fetchall(
            """SELECT id, role, kind, created_at, payload_json, tool_name, tool_call_id, tool_args_json,
                      LENGTH(content) AS total_chars,
                      CASE WHEN kind = 'tool_result' AND LENGTH(content) > ? THEN '' ELSE content END AS content
               FROM messages WHERE session_id = ? AND """ + condition + " ORDER BY id",
            (LARGE_RESULT_CHARS, session_id, *params),
        )
        messages = []
        for row in rows:
            item = {key: row[key] for key in ("id", "role", "kind", "created_at", "content")}
            item["payload"] = json.loads(row["payload_json"])
            if row["kind"] == "tool_call":
                item.update(tool_name=row["tool_name"], arguments=json.loads(row["tool_args_json"] or "{}"))
            elif row["kind"] == "tool_result":
                path = self._result_path(session_id, row["tool_call_id"] or "")
                external = path is not None and path.is_file()
                archived = str(row["content"] or "").startswith("工具结果超过 50000 字符")
                item["tool_name"] = row["tool_name"]
                if external or archived or (row["total_chars"] or 0) > LARGE_RESULT_CHARS:
                    item.pop("content")
                    item.update(body_omitted=True, result_message_id=row["id"],
                                stored_chars=row["total_chars"],
                                read_with="read_tool_result(session_id, message_id, offset, max_chars)")
                    if archived and not external:
                        item["original_unavailable"] = True
            messages.append(item)
        return {**turn, "mode": mode, "messages": messages}

    def read_turns(self, session_id: str, anchor_message_id: int = 0, count: int = 3,
                   mode: str = "io", direction: str = "forward",
                   until_message_id: int | None = None) -> dict[str, Any]:
        if count < 0 or direction not in {"forward", "backward"}:
            raise ValueError("count 必须非负；direction 必须是 forward 或 backward")
        if mode not in {"io", "full"}:
            raise ValueError("mode 必须是 io 或 full")
        turns = self.turns(session_id, until_message_id)
        if not anchor_message_id:
            selected = turns[-count:] if count else turns
        else:
            anchor = self.store.fetchone(
                "SELECT id FROM messages WHERE session_id = ? AND id = ?", (session_id, anchor_message_id),
            )
            if not anchor or (until_message_id is not None and anchor_message_id > until_message_id):
                raise ValueError("anchor_message_id 必须是该会话可读取范围内的消息 ID")
            position = bisect_right([turn["turn_id"] for turn in turns], anchor_message_id) - 1
            if position < 0:
                raise ValueError("该消息没有对应的用户轮次")
            if direction == "forward":
                selected = turns[position:position + count] if count else turns[position:]
            else:
                selected = turns[max(0, position - count + 1):position + 1] if count else turns[:position + 1]
        first = turns.index(selected[0]) if selected else 0
        last = turns.index(selected[-1]) if selected else -1
        return {
            "session_id": session_id,
            "turns": [self.render(session_id, turn, mode) for turn in selected],
            "previous_turn_id": turns[first - 1]["turn_id"] if selected and first > 0 else None,
            "next_turn_id": turns[last + 1]["turn_id"] if selected and last + 1 < len(turns) else None,
        }

    def context(self, session_id: str, start: int, end: int, summary: dict | None = None,
                extract: bool = True) -> dict[str, Any]:
        turns = self.turns(session_id, end)
        summary_end = int((summary or {}).get("source_until_message_id", 0))
        if not summary or summary_end >= (start if extract else end + 1):
            summary, summary_end = None, 0
        if not extract:
            start = summary_end + 1
        current = [turn for turn in turns if turn["end_message_id"] >= start]
        first = current[0]["turn_id"] if current else start
        prior = [turn for turn in turns if turn["end_message_id"] < first]
        selected, size, use_summary = [], 0, False
        for turn in reversed(prior):
            if summary and turn["end_message_id"] <= summary_end:
                use_summary = True
                break
            if selected and size + turn["message_count"] > 50:
                break
            selected.append(turn)
            size += turn["message_count"]
            if size >= 50:
                break
        return {
            "background_summary": summary if use_summary or (summary and not extract) else None,
            "earlier_turns": [self.render(session_id, turn) for turn in reversed(selected)],
            "new_turns" if extract else "turns": [self.render(session_id, turn) for turn in current],
        }

    def read_tool_result(self, session_id: str, message_id: int, offset: int = 0,
                         max_chars: int = 4000) -> dict[str, Any]:
        row = self.store.fetchone(
            "SELECT kind, content, tool_name, tool_call_id FROM messages WHERE session_id = ? AND id = ?",
            (session_id, message_id),
        )
        if not row or row["kind"] != "tool_result":
            raise ValueError("message_id 必须是该会话的工具结果消息 ID")
        content = str(row["content"] or "")
        path = self._result_path(session_id, row["tool_call_id"] or "")
        if path is not None and path.is_file():
            content = path.read_text(encoding="utf-8")
        elif content.startswith("工具结果超过 50000 字符"):
            raise ValueError("完整工具结果文件已不存在，无法读取原文")
        start, size = max(0, offset), min(max(max_chars, 1), 15000)
        stop = min(len(content), start + size)
        return {"message_id": message_id, "tool_name": row["tool_name"], "total_chars": len(content),
                "offset": start, "content": content[start:stop],
                "next_offset": stop if stop < len(content) else None}
