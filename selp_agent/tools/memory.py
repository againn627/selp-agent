"""长期记忆工具：主动保存、查询记忆。"""

from __future__ import annotations

from .base import ToolDef, ToolRegistry


MEMORY_TYPES_DESC = (
    "user_profile（用户画像：身份、背景、长期目标）\n"
    "preference（表达偏好：风格、格式、交互节奏）\n"
    "interaction_feedback（行为准则：该做什么、不该做什么）\n"
    "scene_context（场景上下文：当前事项、约束、外部资源）"
)


def register_memory_tools(registry: ToolRegistry, memory_manager) -> None:
    def manage_memory(
        operations: list[dict[str, Any]],
    ) -> str:
        if not isinstance(operations, list) or not operations:
            return "operations 必须是包含至少一条操作的数组"

        results = []
        session_id = getattr(memory_manager, "current_session_id", None)

        def _advance_scan_pointer():
            if session_id:
                last_msg_id = memory_manager.store.sessions.get_last_message_id(session_id)
                if last_msg_id:
                    memory_manager.store.sessions.update_memory_scanned_until(session_id, last_msg_id)

        for idx, op in enumerate(operations):
            action = op.get("action")
            if action not in ("add", "update", "delete"):
                results.append(f"[{idx}] 非法 action：{action}，可选值：add / update / delete")
                continue

            memory_type = op.get("memory_type")
            memory_id = op.get("memory_id")
            title = op.get("title", "")
            content = op.get("content", "")
            tags = op.get("tags") or []
            importance = op.get("importance", 70)

            if action in ("add", "update"):
                if memory_type not in (
                    "user_profile",
                    "preference",
                    "interaction_feedback",
                    "scene_context",
                ):
                    results.append(f"[{idx}] 非法 memory_type：{memory_type}")
                    continue
                if not tags:
                    results.append(f"[{idx}] tags 不能为空，请至少提供 1 个标签")
                    continue

            if action == "add":
                if not title or not content:
                    results.append(f"[{idx}] add 操作时 title 和 content 不能为空")
                    continue
                rid = memory_manager.store.long_term.add_memory(
                    memory_type=memory_type,
                    title=title.strip(),
                    content=content.strip(),
                    tags=tags,
                    importance=importance,
                )
                results.append(f"[{idx}] 长期记忆已保存（ID={rid}）")
                _advance_scan_pointer()
                continue

            if action == "update":
                if memory_id is None:
                    results.append(f"[{idx}] update 操作必须提供 memory_id")
                    continue
                memory_manager.store.long_term.update_memory(
                    memory_id=memory_id,
                    title=title or None,
                    content=content or None,
                    tags=tags or None,
                    importance=importance if importance != 70 else None,
                )
                results.append(f"[{idx}] 长期记忆已更新（ID={memory_id}）")
                _advance_scan_pointer()
                continue

            if action == "delete":
                if memory_id is None:
                    results.append(f"[{idx}] delete 操作必须提供 memory_id")
                    continue
                memory_manager.store.long_term.update_memory(
                    memory_id=memory_id,
                    title=None,
                    content=None,
                    tags=None,
                    importance=None,
                )
                memory_manager.store.long_term.db.execute(
                    "DELETE FROM long_term_memories WHERE id = ?",
                    (memory_id,),
                )
                results.append(f"[{idx}] 长期记忆已删除（ID={memory_id}）")
                _advance_scan_pointer()
                continue

        return "\n".join(results)

    def read_scene_memory(
        query: str = "",
        limit: int = 15,
    ) -> str:
        rows = memory_manager.store.long_term.find_scene_context(
            query=query,
            tokens=query.split() if query else [],
            limit=limit,
        )
        if not rows:
            return "暂无场景上下文记忆"
        lines = []
        for row in rows:
            updated = ""
            if row["updated_at"]:
                from datetime import datetime
                updated = datetime.fromtimestamp(row["updated_at"]).strftime("%m-%d")
            lines.append(
                f"[{row['id']}] [{row['memory_type']}] {row['title']} "
                f"(重要性={row['importance']} 更新={updated})\n  {row['content'][:120]}"
            )
        return "\n\n".join(lines)

    registry.register(
        ToolDef(
            name="manage_memory",
            description=(
                "批量管理用户的长期记忆。支持一次执行多条新增、更新、删除操作。\n"
                f"类型说明：\n{MEMORY_TYPES_DESC}\n\n"
                "规则：\n"
                "- add/update 时 memory_type 必填，tags 至少提供1个\n"
                "- interaction_feedback 类必须包含：规则、Why（原因）、适用场景\n"
                "- scene_context 只存当前进行中的事项，不要存已完成的一次性任务\n"
                "- 不要存敏感信息（密码、密钥等）"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "operations": {
                        "type": "array",
                        "description": "操作列表，每条是一个操作对象",
                        "items": {
                            "type": "object",
                            "properties": {
                                "action": {
                                    "type": "string",
                                    "description": "操作类型",
                                    "enum": ["add", "update", "delete"],
                                },
                                "memory_type": {
                                    "type": "string",
                                    "description": "记忆类型（add/update 必填）",
                                    "enum": ["user_profile", "preference", "interaction_feedback", "scene_context"],
                                },
                                "memory_id": {
                                    "type": "integer",
                                    "description": "记忆 ID（update/delete 必填）",
                                },
                                "title": {
                                    "type": "string",
                                    "description": "一句话概括",
                                },
                                "content": {
                                    "type": "string",
                                    "description": "详细内容",
                                },
                                "tags": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "标签（add/update 必填，至少1个）",
                                },
                                "importance": {
                                    "type": "integer",
                                    "description": "重要性 0-100，用户明确要求的设为70+",
                                },
                            },
                            "required": ["action"],
                        },
                    },
                },
                "required": ["operations"],
            },
            handler=manage_memory,
        )
    )

    registry.register(
        ToolDef(
            name="read_scene_memory",
            description="读取场景上下文（scene_context）类型的长期记忆。",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "可选，按关键词筛选",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回条数上限",
                        "default": 15,
                    },
                },
                "required": [],
            },
            handler=read_scene_memory,
        )
    )