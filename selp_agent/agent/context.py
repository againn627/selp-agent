"""上下文管理：组装系统提示词、记忆摘要和会话消息。"""

from __future__ import annotations

import json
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
- 当用户要求"记住...""以后...""别..."时，请直接修改对应的记忆文件
- 维护记忆文件前，请遵守 ~/.selp-agent/memory/rules.md 中的规范

## 计划与执行
- 复杂任务（多步骤、多文件、逻辑复杂）先用 plan 工具创建执行计划，拆解步骤，逐步推进
- 简单任务直接完成，不要创建计划
- 完成步骤后用 plan(action=update) 更新状态，全部完成后用 plan(action=finish) 结束

## 子 Agent
- 需要先了解项目结构、查找代码、分析架构时，调用 call_agent(agent_type="explore") 委托探索型子 Agent
- 子 Agent 只读不写，返回带来源标注的分析报告
- 简单的文件读取可以直接用 read_file / list_files / grep_files，无需调用子 Agent
"""


def build_system_prompt(work_dir: str = "", project_prompt: str = "") -> str:
    """根据当前项目/工作区配置，生成完整系统提示词。"""
    prompt = DEFAULT_SYSTEM_PROMPT.strip()
    if work_dir:
        prompt += f"\n- 当前项目目录：{work_dir}\n"
    else:
        prompt += "\n- 当前无固定项目目录，仅在用户需要的时候才访问文件系统（绝对禁止访问 selp-agent 目录）\n"
    if project_prompt.strip():
        prompt += f"\n项目上下文：\n{project_prompt.strip()}\n"
    return prompt


def build_context(
    system_prompt: str,
    user_input: str,
    session_summary: str = "",
    global_memory: str = "",
    project_memory: str = "",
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

    if global_memory.strip():
        system_sections.append(f"【全局记忆】\n{global_memory.strip()}")

    if project_memory.strip():
        system_sections.append(f"【项目记忆】（项目记忆优先于全局记忆）\n{project_memory.strip()}")

    if skills:
        lines = [
            f"- {item['name']}：{item['description']}" if item.get('description') else f"- {item['name']}"
            for item in skills
        ]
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
            messages.append({
                "role": "tool",
                "tool_call_id": item.get("tool_call_id") or "",
                "content": item["content"],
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
