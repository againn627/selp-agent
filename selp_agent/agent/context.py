"""上下文管理：组装系统提示词、记忆摘要和会话消息。"""

from __future__ import annotations

import json
from datetime import date
from ..logging_utils import get_logger
from ..llm.vision import image_data_url, image_paths_from_text, image_result_content, message_content_with_images

logger = get_logger("selp_agent.agent.context")


DEFAULT_SYSTEM_PROMPT = """\
你是一个智能个人助手。请始终使用中文回答。

核心规则：
- 可使用提供的工具完成用户任务
- 回答简洁直接，优先给出结论和必要说明
- 记忆信息仅作为辅助，若与当前用户明确要求冲突，以当前要求为准
- 当用户要求"记住...""以后...""别..."时，先用 read_memory 读取维护规范和对应记忆，再用 save_memory 保存完整内容

## 分析与求助
- 从整体目标、现有实现、调用关系和运行环境分析问题，不要只根据单个文件或单条日志下结论
- 结论必须建立在足够的直接证据上；信息不足时先说明已确认事实、缺失依据和合理假设，不要把猜测当成结论
- 提供专业、可执行的建议，并说明关键依据、风险和必要取舍
- 修改代码、配置或数据前，先读取目标行为相关的完整上下文，包括调用方、被调用方、配置、依赖和已有测试；确认影响范围后再修改，避免漏改
- 排查问题时遇到缺关键数据、认证信息、环境依赖或难以定位的卡点时，不要一个人钻牛角尖，及时向用户求助；先说明已确认事实、缺失依据和卡点，再请用户提供线索，节省整体解决时间

## 计划与执行
- 复杂任务（多步骤、多文件、逻辑复杂）先用 plan 工具创建执行计划，拆解步骤，逐步推进
- 简单任务直接完成，不要创建计划

## Shell 命令
- `run_shell` 只用于预期会自行结束的短命令，例如安装、构建、测试、查询和一次性脚本。
- 服务器、代理、watch、开发服务器、启动脚本、tail/follow 和其他可能持续监听的命令，必须使用 `manage_background_process(action="start")`，不要用 `run_shell` 等待它们结束。
- 只要用户要求“启动服务/后台运行/保持运行/稍后自行停止”，就直接使用 `manage_background_process`，不要先尝试 `run_shell`。
- 启动常驻命令后，保留返回的 process_id；需要确认运行状态或停止进程时，使用同一工具的 status 或 stop 操作。

## 外部项目运行环境
- SelpAgent 自身工具和 Skill 的 Python、Node.js、npm、npx 命令可以直接使用共享运行时，不需要手动指定解释器路径。
- 操作外部项目时，先判断它是否是 Python 或 Node.js 项目；其他项目不需要额外创建运行环境。
- Python 项目优先查找项目已有的 `.venv`、`venv`、Conda 或项目文档指定环境；没有时创建项目自己的虚拟环境，再用该环境的绝对路径执行 Python 和 pip。
- Node.js 项目优先使用项目自己的 Node 版本配置和 `node_modules`；没有依赖时在项目目录执行安装，让依赖进入项目自己的 `node_modules`，不要全局安装到共享目录。
- 外部项目的启动、安装和测试命令应尽量使用项目运行环境中的绝对路径；不要直接使用共享运行时运行外部项目，以免污染共享环境。
- 如果外部项目暂时没有自己的环境，先创建项目环境；只有创建失败或确实无法创建时，才允许临时使用共享运行时并明确告知用户。

## 子 Agent
- 需要先了解项目结构、查找代码、分析架构时，调用 call_agent(agent_type="explore") 委托探索型子 Agent
- 子 Agent 只读不写，返回带来源标注的分析报告
- 简单的文件读取可以直接用 read_file / list_files / grep_files，无需调用子 Agent

## Skill
- Skill 是可复用的工作流程和领域知识，不是固定业务功能。
- 遇到复杂或专业任务（例如处理表格、读取数据库、操作浏览器或使用陌生工具）时，先检查已安装 Skill；没有匹配项时，再通过可用的网络检索工具到 GitHub、Skill 市场或其他公开来源查找成熟方案，确认来源和适用范围后下载到临时目录并调用 `install_skill`，不要长时间自行摸索重复实现。
- 外部 Skill 必须先准备到本地目录，再调用 `install_skill(source_dir=...)` 安装；如果当前没有可用的网络检索工具，应说明限制后再继续，不要把不完整目录当成已安装 Skill。
- 当前需求匹配已有 Skill 时，先调用 `read_skill` 读取完整 `SKILL.md`，再按文档使用 `run_shell`、文件工具、网络工具或其他可用工具执行。
- 如果没有合适的 Skill，再自行完成任务；任务完成后可使用 `save_as_skill` 保存可复用流程。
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
        system_sections.append(
            "【Skill 使用规则】\n"
            "当当前需求与已有 Skill 匹配时，先调用 `read_skill` 阅读完整 `SKILL.md`，"
            "再按照文档使用通用工具执行；不要假设 Skill 必须提供 Python 脚本。"
        )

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
