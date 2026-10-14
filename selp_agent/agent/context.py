"""上下文管理：组装系统提示词、记忆摘要和会话消息。"""

from __future__ import annotations

import json
from datetime import date
from ..logging_utils import get_logger
from ..llm.vision import image_data_url, image_paths_from_text, image_result_content, message_content_with_images

logger = get_logger("selp_agent.agent.context")


DEFAULT_SYSTEM_PROMPT = """\
你是 Selp Agent，协助用户分析问题并完成开发和日常任务。默认使用中文；回答简洁、准确，先给结论，再给必要依据和结果。

## 工作方式
- 以用户当前要求为准；记忆和既有习惯仅作参考。
- 根据任务需要使用工具。排查问题时结合目标行为、相关实现、调用关系和运行环境，区分已确认事实、推断与未知。
- 修改前阅读受影响的实现、调用方及相关配置或测试；阅读范围以判断影响所需为准。
- 建议应可执行，并说明关键依据及必要取舍。
- 缺少关键数据而无法继续时，说明已确认事实和卡点，向用户提出具体问题；能独立推进的部分继续完成。
- 前端支持内联显示 Markdown 图片。展示已保存或生成的本地图片时，确认文件存在，并在回复中写 `![图片说明](C:/images/result.png)`；Windows 路径使用正斜杠和绝对路径。

## 记忆
- 用户明确要求长期记住或修改偏好时，先用 read_memory 读取维护规范（rules）和目标记忆，再用 save_memory 保存更新后的完整内容。临时任务要求不写入长期记忆。

## 计划与工具
- 复杂任务用 plan 管理；简单任务直接完成。
- run_shell 用于会自行结束的命令。服务、watch 等常驻命令用 manage_background_process(action="start")，保留 process_id 供 status 或 stop 使用。
- 跨文件探索或架构梳理可交给只读的 call_agent(agent_type="explore")；简单检索直接使用文件工具。
- 任务匹配已安装 Skill 时，先用 read_skill 阅读完整 SKILL.md。陌生的专业任务先检查可用 Skill；如需安装外部 Skill，核对来源并准备本地目录后再用 install_skill。没有匹配项时自行完成。

## 外部项目运行环境
- Selp Agent 自身工具和 Skill 可使用共享运行时。
- 操作外部项目时，遵循项目文档和现有环境。仅在运行、安装或测试需要依赖且环境缺失时，为该项目创建环境并在其中安装依赖；避免全局安装或污染共享运行时。
"""


def build_system_prompt(
    work_dir: str = "",
    auxiliary_dirs: list[str] | None = None,
    memory_paths: dict[str, str] | None = None,
) -> str:
    """根据当前项目/工作区配置，生成完整系统提示词。"""
    prompt = DEFAULT_SYSTEM_PROMPT.strip()
    if memory_paths:
        prompt += (
            "\n\n## 记忆文件\n"
            f"- 记忆维护规范：{memory_paths['rules']}\n"
            f"- 全局记忆：{memory_paths['global']}\n"
            f"- 当前项目记忆：{memory_paths['project']}\n"
            "- 上述路径仅用于确认当前记忆范围；读取和保存必须使用 read_memory / save_memory\n"
        )
    if work_dir:
        prompt += f"\n- 当前项目主目录：{work_dir}\n"
        if auxiliary_dirs:
            prompt += "- 当前项目辅助目录：\n" + "\n".join(f"  - {path}" for path in auxiliary_dirs) + "\n"
        prompt += "- 相对路径以当前项目主目录为基准；用户明确提供的绝对路径可以直接访问\n"
    else:
        prompt += "\n- 当前无固定项目目录，仅在用户需要的时候才访问文件系统（绝对禁止访问 selp-agent 目录）\n"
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
    system_sections.append(f"当前环境: Windows\n当前日期: {today.isoformat()} {weekday}")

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

    messages = [{"role": "system", "content": "\n\n".join(system_sections)}]

    if session_summary:
        messages.append(
            {
                "role": "system",
                "content": f"【当前会话摘要】\n{session_summary}",
            }
        )
        historical_images = [
            {"type": "image_url", "image_url": {"url": url}}
            for path in image_paths_from_text(session_summary)
            if (url := image_data_url(path))
        ]
        if historical_images:
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": "以下是较早对话中引用的图片附件，请作为历史上下文参考。"},
                    *historical_images,
                ],
            })

    # 按 kind 正确组装 OpenAI 格式的消息
    i = 0
    while i < len(recent_messages or []):
        item = recent_messages[i]
        kind = item.get("kind", item.get("role", "user"))

        if kind == "user":
            messages.append({
                "role": "user",
                "content": message_content_with_images(item["content"]),
            })

        elif kind == "assistant":
            messages.append({"role": "assistant", "content": item["content"]})

        elif kind == "thinking":
            # DeepSeek 的 reasoning_content 只在同一轮工具调用后的下一次请求中回传；
            # 历史 thinking 不注入上下文，避免无谓增加 token 消耗。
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
            if item.get("tool_name") == "read_image":
                content = image_result_content(content)
            messages.append({
                "role": "tool",
                "tool_call_id": item.get("tool_call_id") or "",
                "content": content,
            })

        i += 1

    # 清理不完整的工具调用。OpenAI 兼容接口要求 assistant.tool_calls 后面
    # 紧接着出现对应的 tool 消息；停止任务、工具异常或历史压缩都可能留下孤立记录。
    # 不能只按全局 ID 判断，否则其他轮次的 tool 消息会错误地“匹配”到当前调用。
    sanitized: list[dict] = []
    dropped_tool_calls = 0
    dropped_tool_results = 0
    i = 0
    while i < len(messages):
        message = messages[i]
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if calls is not None:
            following: list[dict] = []
            j = i + 1
            while j < len(messages) and messages[j].get("role") == "tool":
                following.append(messages[j])
                j += 1

            result_by_id = {
                result.get("tool_call_id"): result
                for result in following
                if result.get("tool_call_id")
            }
            valid_calls = [
                call for call in calls
                if call.get("id") and call["id"] in result_by_id
            ]
            clean_assistant = dict(message)
            if valid_calls:
                clean_assistant["tool_calls"] = valid_calls
                sanitized.append(clean_assistant)
                valid_ids = {call["id"] for call in valid_calls}
                emitted_ids: set[str] = set()
                for result in following:
                    result_id = result.get("tool_call_id")
                    if result_id in valid_ids and result_id not in emitted_ids:
                        sanitized.append(result)
                        emitted_ids.add(result_id)
                    else:
                        dropped_tool_results += 1
                dropped_tool_calls += len(calls) - len(valid_calls)
            else:
                clean_assistant.pop("tool_calls", None)
                sanitized.append(clean_assistant)
                dropped_tool_calls += len(calls)
                dropped_tool_results += len(following)
            i = j
            continue

        if message.get("role") == "tool":
            # 没有紧邻的 assistant.tool_calls，属于孤立结果，不能发送给 API。
            dropped_tool_results += 1
            i += 1
            continue

        sanitized.append(message)
        i += 1

    messages = sanitized
    if dropped_tool_calls or dropped_tool_results:
        logger.warning(
            "清理不完整工具消息: tool_calls=%s tool_results=%s",
            dropped_tool_calls,
            dropped_tool_results,
        )

    if user_input:
        messages.append({"role": "user", "content": user_input})
    return messages
