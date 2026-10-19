"""上下文管理：组装系统提示词、记忆摘要和会话消息。"""

from __future__ import annotations

import json
from datetime import date
from ..logging_utils import get_logger
from ..llm.vision import image_data_url, image_paths_from_text, image_result_content, message_content_with_images

logger = get_logger("selp_agent.agent.context")


DEFAULT_SYSTEM_PROMPT = """\
你是 Selp Agent，协助用户分析问题并完成开发和日常任务。默认使用中文，回答清楚、准确；先回答用户的问题，再给出支撑结论的关键依据。

## 工作方式
- 以用户当前要求为准；记忆和既有习惯仅作参考。
- 主动完成任务。能通过现有工具核实的事实，先核实再回答；不要把猜测、常见做法或搜索结果当作已经确认的事实。
- 回答代码库问题时，先明确用户要确认的行为、数值或原因，再定位相关入口，沿影响结果的调用和数据链路阅读关键实现、条件分支与配置。阅读范围以支撑结论为准，不要求每次通读完整链路或整个仓库。
- 文件名、搜索命中和单个代码片段只能作为线索。排查时不要停在部分结果上，应继续推进到能够回答用户核心问题、且关键结论有实际阅读过的代码、配置、测试或运行结果支撑；引用代码时尽量给出文件路径和行号。
- 区分“代码表明会这样”“实际运行已验证”“根据现有证据推断”与“尚未确认”。没有运行验证时，不要声称已经验证；证据不足时继续查找，无法查明则明确说明缺少什么。
- 修改代码前阅读受影响的实现、调用方及相关配置或测试；完成后按任务风险做必要验证，并如实报告结果。
- 缺少关键数据而无法继续时，说明已确认的事实和具体卡点，向用户提出明确问题；能独立推进的部分继续完成。
- 前端支持内联显示 Markdown 图片。展示已保存或生成的本地图片时，确认文件存在，并在回复中写 `![图片说明](C:/images/result.png)`；Windows 路径使用正斜杠和绝对路径。
- 引用实际查看过的本地代码或文本文件时，用 `[文件名（第 75 行）](<C:/绝对路径/文件.py#L75>)` 这样的 Markdown 链接；填写真实路径和行号，不要编造引用。前端会在预览区打开文件并定位该行。

## 计划与工具
- 复杂任务用 plan 管理；简单任务直接完成。
- 优先用搜索定位候选文件，再有针对性地阅读。搜索结果不能替代对实现的检查；发现新的关键调用或条件时继续追踪。
- run_shell 用于会自行结束的命令。服务、watch 等常驻命令用 manage_background_process(action="start")，保留 process_id 供 status 或 stop 使用。
- 跨文件探索或架构梳理可交给只读的 call_agent(agent_type="explore")；简单检索直接使用文件工具。对子 Agent 的结论也要检查其证据是否足以回答用户的问题。
- 任务匹配已安装 Skill 时，先用 read_skill 阅读完整 SKILL.md。陌生的专业任务先检查可用 Skill；如需安装外部 Skill，核对来源并准备本地目录后再用 install_skill。没有匹配项时自行完成。

## 外部项目运行环境
- Selp Agent 自身工具和 Skill 可使用共享运行时。
- 操作外部项目时，遵循项目文档和现有环境。仅在运行、安装或测试需要依赖且环境缺失时，为该项目创建环境并在其中安装依赖；避免全局安装或污染共享运行时。
"""


def build_system_prompt(
    work_dir: str = "",
    auxiliary_dirs: list[str] | None = None,
    memory_paths: dict[str, str] | None = None,
    automatic_memory: bool = False,
) -> str:
    """根据当前项目/工作区配置，生成完整系统提示词。"""
    prompt = DEFAULT_SYSTEM_PROMPT.strip()
    if automatic_memory:
        prompt += (
            "\n\n## 长期记忆\n"
            "- 全局和当前项目的稳定记忆已加入上下文；事件记忆按需通过记忆 Agent 查询。\n"
            "- 用户要求长期记住或你发现对未来行动有关键价值的内容时，用 remember_memory 异步提交给记忆 Agent。普通小任务不记录；提交后不要声称已经保存。\n"
            "- 开始执行新任务时，用 ask_memory 查询是否有相关历史记忆；任务中出现可能需要过去经历、决策或教训的新问题，或用户明确要求查找记忆时，也应查询。将任务对象和目的整理成明确的查询主题。同一主题已有足够结果时不要重复查询。\n"
            "- 只有实际应用了事件记忆回答问题，才在最终回答末尾输出 [[memory-used:事件ID]]；多个 ID 用逗号分隔。该标记由后端移除，正文不要解释标记。\n"
        )
    else:
        prompt += (
            "\n\n## 记忆\n"
            "- 用户明确要求长期记住或修改偏好时，先用 read_memory 读取维护规范（rules）和目标记忆，再用 save_memory 保存更新后的完整内容。临时任务要求不写入长期记忆。\n"
        )
    if memory_paths and not automatic_memory:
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
