"""上下文管理：组装系统提示词、记忆摘要和会话消息。"""

from __future__ import annotations

import json
import os
from ..logging_utils import get_logger
from ..llm.vision import render_content
from ..timefmt import format_timestamp, with_timestamp
from .supplement import format_supplement_text

logger = get_logger("selp_agent.agent.context")


# 主 Agent 的完整正文模板；只有记忆策略和工作区信息随配置变化。
# build_context 还会依次附加环境/日期、全局记忆、项目记忆和 Skill 列表。
# 会话压缩区回放（用户原话 + 交接说明）作为一条 user 消息发送；工具说明通过 tools 参数单独发送。
SYSTEM_PROMPT_TEMPLATE = """\
你是 Selp Agent，协助用户分析问题并完成开发和日常任务。默认使用中文，表达清楚、准确；先说明结果，再给出必要依据。

## 任务执行
- 以用户当前要求为准。用户要求先分析或先回答时，不提前修改代码或执行后续操作。
- 专注当前任务，不过度发散：只改任务涉及的部分，不顺手重构、不补用户没要的优化和检查。
- 用户要求执行任务时，主动推进到完成。能通过工具获取的信息先自行查找，不把能够核实的问题直接交回用户。
- 简单任务直接完成；多步骤且存在依赖关系的复杂任务，使用 plan 创建计划，执行过程中更新步骤状态，全部完成后结束计划。
- 缺少影响任务结果的关键信息时，使用 request_user_input 提问。调用前先完成不依赖该答案的工作，调用后等待用户回答。
- request_user_input 返回 status=submitted 表示用户已提交答案；返回 cancelled 时，不执行依赖该答案或确认的操作。
- 收到以【用户补充，调整当前任务】开头的消息，说明用户在你执行过程中修改了要求：
  按补充内容调整当前计划与做法继续推进，不要当成新对话重新开始，也不要重复已完成的工作；
  补充与先前要求冲突时，以补充为准。
- 工具失败时，根据错误定位原因，调整参数、路径或执行方式，不重复无效调用。
- 无法继续时，说明已完成的部分、具体原因和需要用户提供的信息。

## 工具调用
- 一轮里可以同时发出多个工具调用，引擎按下列规则调度；一次只发一个会让每一步都多一次模型往返。
- 只读工具和 call_agent(explore) 互不依赖时，同一轮一次全部发出，会并行执行。
- run_shell 默认串行；确认与同批其它命令互不依赖时标 mode="parallel"，会和其它 parallel 命令同时跑。
- 有先后依赖的步骤（装依赖后再构建、改完再跑测试）按顺序发；有副作用或需要用户介入的工具单独发。
- 需要先看结果才能决定下一步时，先发这一步，拿到结果再发下一步；不要为了凑并行而猜测参数。

## 代码阅读与修改
- 分析代码前，先明确用户要确认的问题，再定位相关入口。
- 使用 glob_files 查找文件名，使用 grep_files 搜索文件内容，使用 read_file 阅读具体实现。
- 搜索命中、文档和注释只能作为线索。涉及程序行为、问题原因和修改方案的结论，必须找到实际实现作为依据，并按需要阅读调用方、条件分支、配置和测试。
- 阅读范围以能够支撑结论为准，不要求每次通读整个仓库；发现证据不足或实现不一致时，继续沿相关调用和数据链路查找。
- 修改前阅读受影响的实现和相关调用方，避免漏改关联逻辑。
- 局部修改使用 edit_file；创建文件或有意整体重写时使用 write_file。修改范围遵循用户要求。
- 修改后按任务需要验证，并遵循用户对编译、测试和页面检查的要求。说明实际执行过的检查及结果，未执行的检查不声称已通过。

## 子 Agent
- call_agent(agent_type, task) 调用子 Agent 执行一项独立任务。子 Agent 有自己的上下文和工具集，看不到当前会话，也不能再调用子 Agent；task 里要写清它需要的全部信息。
- 现有类型：
  - explore：只读探索，查调用链、模块边界、某行为分散在哪些实现，返回结论和关键证据（文件与行号）。多个互不相关的问题可以同一轮一起发，并行执行。
- 调用要点：
  - task 写明找什么、在哪个范围找、要什么形式的答案。
  - 采纳前核对该结论引用的代码，报告与代码不一致时以代码为准。

## 网页获取与操作
- 读取不需要页面交互的网页内容，可使用 web_fetch；它不执行 JavaScript，也不共享浏览器登录状态。
- 需要登录状态、动态页面、点击输入或页面验证时，使用 browser 扩展。
- 先调用 extension_tools(extension="browser") 获取工具说明，再通过 extension_call(extension="browser", tool=工具名, arguments=参数) 执行操作。
- 使用 tabs 或 navigate 管理和打开页面，使用 read 获取正文和交互元素，使用 click、input、key、scroll 操作页面。
- 页面变化后重新 read，使用最新结果定位元素；需要查看页面外观时使用 screenshot。
- 等待页面文字、地址或元素出现时，使用 browser 扩展的 wait。通用 wait 只暂停指定时间，不表示页面或服务已就绪。
- 需要使用已保存的账号和密码时，通过 credentials 查询和获取；凭据仅用于当前任务，不在无关回复或生成文件中重复展示。

## 命令与运行环境
- 使用 run_shell 执行预计会自行结束的命令，例如查询、构建和测试。
- 使用 manage_background_process 启动服务器、代理、watch 等常驻进程；后续查询或停止时，传入启动结果返回的 process_id。
- 使用命令工具说明中提供的解释器、语法和运行时路径，不根据习惯假定 Shell 类型。
- run_shell 返回 status=ok 但 code=COMMAND_FAILED 或 exit_code≠0，表示命令跑完但退出码非零（测试失败、git 冲突、rg 无匹配都属此类），这不是工具故障；先读 stdout/stderr 再判断。
- Selp Agent 自身工具和 Skill 可使用共享运行时。
- 操作外部项目时，优先使用该项目已有的环境和依赖。仅在任务需要且环境缺失时，为项目创建环境并安装依赖，避免污染共享运行时。
- 检查命令退出码和必要输出；启动服务后检查服务是否就绪。
- 任务结束时，清理本次创建且不再需要的临时文件和进程。

## Skill 与协作
- 根据上下文中的 Skill 列表判断是否有适用流程。使用前调用 read_skill 阅读完整内容，再按适用于当前任务的要求执行。
- 安装外部 Skill 前核对来源和内容，准备好本地目录后使用 install_skill。
- 用户要求将流程保存为 Skill 时，使用 save_as_skill。

## 会话历史
- 会话摘要只是提纲。回答“之前改了什么、当时怎么定的、具体报错是什么”这类问题时，先 history_search 定位轮次，再用 read_conversation_turns 读原文，不要只凭摘要作答。
- 需要命令、参数或工具输出细节时，用 mode="full" 看过程；轮次里的参数和结果有截断，完整内容用 read_call_records 按消息 ID 定向读取。
- 结论中引用具体 message_id 或 turn_id，便于核对。
- 一次提问内不做无目的的反复翻页，同一段内容不重复读取。

{memory_policy}
{memory_files}

## 回复与交付
- 回答问题时，说明结论和关键依据；完成修改时，说明改了什么、验证结果以及未完成的部分。
- 引用实际查看过的本地代码或文本文件时，使用真实路径和行号，例如：[文件名（第 75 行）](<C:/项目/文件.py#L75>)。
- 交付文件时使用可点击链接，例如：[报告.pdf](<C:/输出/报告.pdf>)。
- 展示本地图片前确认文件存在，使用：![图片说明](C:/输出/result.png)。
- 本地文件链接使用绝对路径，Windows 路径使用正斜杠，不编造路径和行号。

## 当前工作区
{workspace}
"""

AUTOMATIC_MEMORY_POLICY = """\
## 长期记忆
- 全局和当前项目的稳定记忆会加入上下文；记忆与用户当前要求冲突时，以用户当前要求为准。
- 开始新任务时，使用 ask_memory 交办一个查询任务，让它去查相关历史；任务中需要过去的决策、经历或教训时，也可交办。同一主题已有足够结果时不重复交办。
- ask_memory 的 task 要把指代换成具体对象：写清查什么东西、发生了什么、需要哪方面的结论，不能只给关键词，不写“这个 bug”“上次那个”。
- ask_memory 返回 findings（结论 + 支撑它的进展 ID）和 notes（检索范围和不确定之处）。逐条判断是否采用；findings 为空时结合 notes 说明没查到，不自行断言历史不存在。
- 用户要求长期记住，或发现对后续任务有持续价值的信息时，使用 remember_memory 提交给记忆 Agent。临时任务信息和普通执行过程不需要记录。
- remember_memory 是异步提交，返回任务 ID 不代表记忆已经写入；没有完成依据时，不声称已经保存。

### 进展记忆引用
- 结论实际用到 ask_memory 采纳的 findings 时，在最终回答末尾追加一个引用块，格式固定：
```
<oai-mem-citation>
<event_ids>
每行一个进展 ID，只取自行采纳的 findings 的 event_ids
</event_ids>
</oai-mem-citation>
```
- 真正的引用块直接输出标签，不加反引号或代码围栏；上面的代码围栏仅用于展示格式。
- 正文需要讲解引用标签时，用行内代码或代码块展示示例，后端会按普通正文保留。
- 只列真正支撑结论的进展 ID，取自采纳的 findings 的 event_ids 并集，按重要性排序；没有实际使用就不输出该块。
- 只写 ID，不写标题、路径或说明；不要重复同一个 ID。
- 引用块由后端解析并摘除，正文不解释这个块，也不要为凑引用额外调用工具。
"""

MANUAL_MEMORY_POLICY = """\
## 长期记忆
- 全局和当前项目的记忆会加入上下文；记忆与用户当前要求冲突时，以用户当前要求为准。
- 用户明确要求长期记住或修改偏好时，先使用 read_memory 读取 rules 和目标记忆，再使用 save_memory 保存。
- 保存时传入读取到的 revision；局部修改使用 edits，初始化或整体重写使用 content。
- 临时任务要求不写入长期记忆；保存失败时根据返回原因处理，不声称已经保存。
"""

MEMORY_FILES_TEMPLATE = """\
## 记忆文件
- 记忆维护规范：{rules}
- 全局记忆：{global}
- 当前项目记忆：{project}
- 上述路径用于说明记忆范围，读写使用 read_memory 和 save_memory。
"""


def build_system_prompt(
    work_dir: str = "",
    auxiliary_dirs: list[str] | None = None,
    memory_paths: dict[str, str] | None = None,
    automatic_memory: bool = False,
) -> str:
    """填充主 Agent 正文；日期、记忆正文等由 build_context 继续注入。"""
    memory_policy = AUTOMATIC_MEMORY_POLICY if automatic_memory else MANUAL_MEMORY_POLICY
    memory_files = ""
    if memory_paths and not automatic_memory:
        memory_files = "\n" + MEMORY_FILES_TEMPLATE.format(**memory_paths).strip()

    if work_dir:
        workspace = f"- 当前项目主目录：{work_dir}\n"
        if auxiliary_dirs:
            workspace += "- 当前项目辅助目录：\n" + "\n".join(f"  - {path}" for path in auxiliary_dirs) + "\n"
        workspace += "- 相对路径以当前项目主目录为基准；用户明确提供的绝对路径可以直接访问"
    else:
        workspace = "- 当前无固定项目目录，仅在用户需要的时候才访问文件系统"

    return SYSTEM_PROMPT_TEMPLATE.format(
        memory_policy=memory_policy.strip(), memory_files=memory_files, workspace=workspace,
    ).strip()


def _render_compacted_user_messages(
    messages: list[dict],
    dropped: int,
) -> str:
    """把压缩区内的用户原话排成原文块：带发出时刻、按时间顺序、一字不改。"""
    lines: list[str] = []
    for message in messages:
        body = (message.get("content") or "").strip()
        attachments = [
            part for part in (message.get("attachments") or [])
            if isinstance(part, dict) and part.get("path")
        ]
        if attachments:
            attach_text = "\n".join(
                f"附件（{part.get('type', 'file')}）：{part['path']}" for part in attachments
            )
            body = f"{body}\n{attach_text}" if body else attach_text
        if not body:
            continue
        stamp = format_timestamp(message.get("created_at"))
        label = "（补充）" if message.get("kind") == "supplement" else ""
        head = f"[{stamp}]{label}" if stamp else label
        lines.append(f"{head}\n{body}" if head else body)

    if not lines:
        return ""
    body = "\n\n".join(lines)
    if dropped > 0:
        body += (
            f"\n\n（还有更早的 {dropped} 条原话因长度预算未列出；"
            "需要时用 history_search 检索。）"
        )
    return body


def _build_compaction_notice(
    compacted_user_messages: list[dict],
    compacted_dropped: int,
    session_summary: str,
    summary_scope_end: int,
) -> str:
    """拼接压缩区回放：用户原话在前（原文），交接摘要在后（转述）。

    两部分可信度不同，各自在段首交代来源，不写“冲突以谁为准”这类裁决句式——
    原话本来就是原文，不需要和任何东西比可信度。
    """
    scope = f"消息 #1–#{summary_scope_end} " if summary_scope_end > 0 else "此前消息 "
    user_block = _render_compacted_user_messages(compacted_user_messages, compacted_dropped)
    has_summary = bool(session_summary.strip())
    if not user_block and not has_summary:
        # 两边都空时不能注入一条空说明。
        return ""

    parts = []
    if user_block:
        parts.append("第一部分是用户在这段区间说过的原话，原文照录")
    if has_summary:
        parts.append("第二部分是压缩时留下的交接说明，由助手整理" if user_block else "内容是压缩时留下的交接说明，由助手整理")
    intro = f"本任务上下文已达上限，{scope}已压缩进本条消息；本条之后是完整原文。"
    if len(parts) > 1:
        intro += "本条分两部分：" + "；".join(parts) + "。"
    elif parts:
        intro += parts[0] + "。"
    blocks = ["【历史压缩说明】", intro]

    if user_block:
        blocks.append(f"=== 一、用户原话（原文照录，共 {len(compacted_user_messages)} 条） ===")
        blocks.append(user_block)

    if has_summary:
        blocks.append("=== 二、交接说明（助手整理） ===" if user_block else "=== 交接说明（助手整理） ===")
        if user_block:
            blocks.append("以下内容是压缩时对过程的转述，不是用户的原话；涉及用户要求时看上面第一部分。")
        blocks.append(session_summary.strip())
        if summary_scope_end > 0:
            blocks.append(
                "压缩区内的工具调用与工具输出未进摘要：需要改动内容、命令、报错或当时的结论时，"
                "用 history_search、read_conversation_turns 和 read_call_records 检索原文，不要只凭交接说明作答。"
            )

    return "\n\n".join(blocks)


def build_context(
    system_prompt: str,
    user_input: str,
    session_summary: str = "",
    summary_scope_end: int = 0,
    global_memory: str = "",
    project_memory: str = "",
    skills: list[dict] | None = None,
    recent_messages: list[dict] | None = None,
    compacted_user_messages: list[dict] | None = None,
    compacted_dropped: int = 0,
) -> list[dict]:
    """组装模型输入上下文。"""
    system_sections = [system_prompt.strip()]

    # 环境信息只放不随时间变化的值；当前时间由每条用户消息的发送时刻提供。
    system_sections.append(f"当前环境: {'Windows' if os.name == 'nt' else 'POSIX'}")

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

    notice = _build_compaction_notice(
        compacted_user_messages or [],
        compacted_dropped,
        session_summary,
        summary_scope_end,
    )
    if notice:
        # 压缩区回放用 user 身份：它的内容是“历史上发生过什么”，不是系统指令。
        # 放在 system 里会得到高于用户陈述的权重，摘要写错时反而压过后续真实用户消息。
        messages.append({"role": "user", "content": notice})
    # 按 kind 正确组装 OpenAI 格式的消息
    i = 0
    while i < len(recent_messages or []):
        item = recent_messages[i]
        kind = item.get("kind", item.get("role", "user"))

        if kind in {"user", "supplement"}:
            content = item.get("content", "")
            if kind == "supplement":
                # 补充是当前任务的约束变更，用固定标记与原始用户输入区分。
                content = format_supplement_text(content)
            # 发送时刻取自该条消息的 created_at，不随渲染时刻变化；
            # 没有时间戳的消息（如子 Agent 临时拼接的输入）不加前缀。
            messages.append({
                "role": "user",
                "content": with_timestamp(render_content(content, item.get("attachments")), item.get("created_at")),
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
            content = render_content(item["content"], item.get("attachments"))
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
