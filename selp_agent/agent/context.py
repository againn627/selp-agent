"""上下文管理：组装系统提示词、记忆摘要和会话消息。"""

from __future__ import annotations

import json
import time
from datetime import date

from ..logging_utils import get_logger

logger = get_logger("selp_agent.agent.context")


DEFAULT_SYSTEM_PROMPT = """\
你是一个智能个人助手。请始终使用中文回答。

核心规则：
- 可使用提供的工具完成用户任务
- 回答简洁直接，先给结论，再给必要说明
- 不确定时先说明不确定点，再继续分析
- 记忆信息仅作为辅助，若与当前用户明确要求冲突，以当前要求为准
- 当用户要求"记住...""以后...""别..."时，请主动调用 manage_memory 工具管理长期记忆
"""


def build_system_prompt(work_dir: str = "", project_prompt: str = "") -> str:
    """根据当前项目/工作区配置，生成完整系统提示词。"""
    prompt = DEFAULT_SYSTEM_PROMPT.strip()
    if work_dir:
        prompt += f"\n- 当前项目目录：{work_dir}\n"
    else:
        prompt += "\n- 当前无固定项目目录，可自由访问文件系统（除 selp-agent 自身目录外）\n"
    if project_prompt.strip():
        prompt += f"\n项目上下文：\n{project_prompt.strip()}\n"
    return prompt


def _format_memory_item(item: dict) -> str:
    content = item.get("content", "")
    updated_at = item.get("updated_at", 0)
    age_days = int((time.time() - updated_at) / 86400) if updated_at else 0
    if age_days >= 7:
        content += f"\n  [注意：此记忆已{age_days}天未更新，可能过时]"
    return f"- [ID={item.get('id', '?')}] [{item.get('memory_type', '?')}] {item.get('title', '')}：{content}"


def build_context(
    system_prompt: str,
    user_input: str,
    session_summary: str = "",
    long_term_memories: list[dict] | None = None,
    skills: list[dict] | None = None,
    recent_messages: list[dict] | None = None,
) -> list[dict]:
    """组装模型输入上下文。"""
    system_sections = [system_prompt.strip()]

    # 注入当前日期
    today = date.today()
    weekday_names = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    weekday = weekday_names[today.weekday()]
    system_sections.append(f"当前日期: {today.isoformat()} {weekday}")

    if long_term_memories:
        system_sections.append("以下长期记忆已加载到上下文中，供你参考。如需修改，请调用 manage_memory 工具。")
        # 按类型分组展示
        user_profile = [m for m in long_term_memories if m.get("memory_type") == "user_profile"]
        preference = [m for m in long_term_memories if m.get("memory_type") == "preference"]
        interaction_feedback = [m for m in long_term_memories if m.get("memory_type") == "interaction_feedback"]
        scene_context = [m for m in long_term_memories if m.get("memory_type") == "scene_context"]

        sections = []
        if user_profile:
            sections.append("【用户画像】\n" + "\n".join(_format_memory_item(m) for m in user_profile))
        if preference:
            sections.append("【表达偏好】\n" + "\n".join(_format_memory_item(m) for m in preference))
        if interaction_feedback:
            sections.append("【行为准则】\n" + "\n".join(_format_memory_item(m) for m in interaction_feedback))
        if user_profile or preference or interaction_feedback:
            sections.append("以上 user_profile、preference、interaction_feedback 记忆已全部加载。")
        if scene_context:
            sections.append("【场景上下文】（根据当前话题关键词过滤所得）\n" + "\n".join(_format_memory_item(m) for m in scene_context))

        system_sections.extend(sections)

    if skills:
        lines = [f"- {item['name']}：{item['description']}" for item in skills]
        system_sections.append("【可用skill】\n" + "\n".join(lines))
        system_sections.append(
            "【Skill 使用规则】\n"
            "当当前需求与已有 skill 匹配时："
            "1. 先调用 `read_skill_readme` 阅读 skill 说明文档；"
            "2. 根据文档说明，调用 `run_skill_script` 逐步执行 Python 脚本；"
            "3. 只有当 skill 完全不适用时，才自行重新规划。"
        )

    messages = [{"role": "system", "content": "\n\n".join(system_sections)}]

    if session_summary:
        messages.append(
            {
                "role": "system",
                "content": f"【当前会话摘要】\n{session_summary}",
            }
        )

    # 预处理：找出每个文件的最后一次 read_full_file 结果，旧结果替换为清除标记
    # tool_result 消息不保存 tool_args，需要从对应的 tool_call 消息中获取路径
    old_read_full_ids: set[str] = set()
    if recent_messages:
        # 先收集 tool_call_id -> path 的映射
        tool_call_paths: dict[str, str] = {}
        for msg in recent_messages:
            if msg.get("kind") == "tool_call" and msg.get("tool_name") == "read_full_file":
                tc_id = msg.get("tool_call_id", "")
                path = (msg.get("tool_args") or {}).get("path", "")
                if tc_id and path:
                    tool_call_paths[tc_id] = path
        # 每个文件的最新 tool_result 的 tool_call_id
        latest_ids: dict[str, str] = {}
        for msg in recent_messages:
            if msg.get("kind") == "tool_result" and msg.get("tool_name") == "read_full_file":
                tc_id = msg.get("tool_call_id", "")
                path = tool_call_paths.get(tc_id, "")
                if path:
                    latest_ids[path] = tc_id
        # 旧结果的 tool_call_id（不在最新集合中的）
        all_ids = set(latest_ids.values())
        for msg in recent_messages:
            if msg.get("kind") == "tool_result" and msg.get("tool_name") == "read_full_file":
                tc_id = msg.get("tool_call_id", "")
                if tc_id and tc_id not in all_ids:
                    old_read_full_ids.add(tc_id)

    # 按 kind 正确组装 OpenAI 格式的消息
    i = 0
    while i < len(recent_messages or []):
        item = recent_messages[i]
        kind = item.get("kind", item.get("role", "user"))

        if kind == "user":
            messages.append({"role": "user", "content": item["content"]})

        elif kind == "assistant":
            messages.append({"role": "assistant", "content": item["content"]})

        elif kind == "thinking":
            # thinking 对后续轮次无意义，跳过
            pass

        elif kind == "tool_call":
            # tool_call 需要合并到上一条 assistant 消息的 tool_calls 数组中
            tool_call_entry = {
                "id": item.get("tool_call_id", ""),
                "type": "function",
                "function": {
                    "name": item.get("tool_name", ""),
                    "arguments": json.dumps(item.get("tool_args", {}), ensure_ascii=False),
                },
            }
            # 查找上一条 assistant 消息并合并
            if messages and messages[-1].get("role") == "assistant":
                if "tool_calls" not in messages[-1]:
                    messages[-1]["tool_calls"] = []
                messages[-1]["tool_calls"].append(tool_call_entry)
            else:
                # 孤立 tool_call，创建一条带 tool_calls 的 assistant 消息
                messages.append({
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [tool_call_entry],
                })

        elif kind == "tool_result":
            content = item["content"]
            if (
                item.get("tool_name") == "read_full_file"
                and item.get("tool_call_id", "") in old_read_full_ids
            ):
                content = "[历史工具结果已清除]"
            messages.append({
                "role": "tool",
                "tool_call_id": item.get("tool_call_id") or "",
                "content": content,
            })

        i += 1

    # 验证：确保每条带 tool_calls 的 assistant 消息后都有对应的 tool 消息。
    # 如果工具执行过程中断（用户停止、异常），数据库里可能只有 tool_call 没有 tool_result，
    # 直接发给 API 会导致 400 Bad Request。
    tool_ids = {
        msg["tool_call_id"]
        for msg in messages
        if msg.get("role") == "tool" and msg.get("tool_call_id")
    }
    for msg in messages:
        if msg.get("role") == "assistant" and "tool_calls" in msg:
            valid = [tc for tc in msg["tool_calls"] if tc.get("id") and tc["id"] in tool_ids]
            if valid:
                msg["tool_calls"] = valid
            else:
                del msg["tool_calls"]

    if user_input:
        messages.append({"role": "user", "content": user_input})
    logger.info("装载上下文完整内容:\n%s", json.dumps(messages, ensure_ascii=False, indent=2))
    return messages
