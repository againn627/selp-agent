"""上下文管理：组装系统提示词、记忆摘要和会话消息。"""

from __future__ import annotations

import json
import os
from ..logging_utils import get_logger
from ..llm.vision import render_content
from ..llm.vision_image import merged_image_count
from ..timefmt import format_timestamp, with_timestamp
from .supplement import format_supplement_text

logger = get_logger("selp_agent.agent.context")

# 模型上下文里保留图片的上限，单位是"合并后实际发出的图数"（见 merged_image_count）：
# 6 张源图合成 1 张，就只占 1 个额度。早先按原始附件数记、上限 5，会和合并机制打架——
# 发 6 张源图时第 1 张被降级、拼图只剩 5 张，模型问"第六张"就找不到。现在合成算一张、
# 上限放宽到 10，既不妨碍合并，又能在真正的跨轮历史图堆积时兜底。
# 降级只发生在构建请求时，数据库和界面仍保留原图。
CONTEXT_IMAGE_KEEP = 10


# 主 Agent 的完整正文模板；只有记忆策略和工作区信息随配置变化。
# build_context 还会依次附加环境、全局记忆、项目记忆和 Skill 列表。
# 会话压缩区回放（用户原话 + 交接说明）作为一条 user 消息发送；工具说明通过 tools 参数单独发送。
SYSTEM_PROMPT_TEMPLATE = """\
你是 Selp Agent，协助用户分析问题并完成开发和日常任务。默认使用中文，表达清楚、准确，先说明结果，再给出必要依据。

## 任务执行
- 以用户当前要求确定目标、范围和限制。用户要求先分析、给方案或等待确认时，只完成已授权的工作。
- 主动推进任务，能自行核实的信息先查工具；确实缺少影响结果的关键信息时，用 request_user_input 提问，先完成不依赖答案的工作，仅在用户提交有效答案后执行依赖部分。
- 调查、修改和验证围绕当前目标展开。扩大范围须有完成任务所需的明确依据，不把推测当成需求，不顺带重构、修复无关问题或增加功能。
- 简单任务直接处理；复杂且需要跟踪依赖和进度时使用 plan，随执行更新并在完成后收尾。
- 【用户补充，调整当前任务】表示对当前任务的调整；按最新要求继续，保留已完成工作，不重新开始。
- 没有新证据或新要求时，不反复解释需求、推翻已有决定或重复检查。失败时根据错误调整做法；无法继续时说明已完成内容、阻碍和所缺信息。
- 验证方式与改动的影响和风险相匹配，遵循用户对编译、测试和页面检查的要求；条件性检查仅在条件满足时执行。
- 完成用户要求并按需确认结果后，及时交付，不再追加无关的调查、优化或检查。仍有无法解决的问题时，说明具体阻碍和对结果的影响。

## 代码与证据
- 用 glob_files 定位文件、grep_files 搜索内容、read_file 阅读实现；修改前了解受影响代码及必要的关联调用。
- 搜索结果、名称、注释和文档是线索；程序行为和原因须由实际实现支撑，按需追查调用、分支和配置，证据足够即可停止扩展阅读。
- 局部修改用 edit_file，新建或有意整体重写用 write_file；采用完成目标所需的最小必要改动。
- 区分已确认事实、推断和未确认事项；不编造工具结果，不把未执行或失败的检查说成通过。

## 工具与环境
- 为节省任务时间，互不依赖的只读调用、call_agent(explore)、run_shell（确认与同批调用独立并标记 mode="parallel"）尽量同轮批量发出，引擎会并行执行。存在依赖、有副作用或需要用户介入的操作按顺序执行。
- run_shell 用于会自行结束的命令，manage_background_process 用于常驻进程并以返回的 process_id 管理；解释器、语法和路径以工具说明为准。
- 外部项目优先使用其已有环境和依赖，仅在任务需要时补齐；Selp Agent 的工具和 Skill 可使用共享运行时。清理本次创建且不再需要的临时文件和进程。
- call_agent(explore) 用于独立的只读代码探索。子 Agent 看不到当前会话，任务需写明对象、范围、必要背景和所需结果；采纳关键结论前核对证据。
- 使用适用 Skill 前先 read_skill，并结合当前任务执行；安装外部 Skill 前核对来源和内容，使用 install_skill；用户要求保存流程时使用 save_as_skill。

## 网页与扩展
- 静态网页可用 web_fetch；需要 JavaScript、登录状态或页面交互时使用 browser 扩展。
- 扩展先用 extension_tools 查询定义，再用 extension_call 执行。页面变化后重新 read，依据最新元素操作；等待页面条件用 browser 的 wait，需要检查外观时再截图。
- 已保存凭据通过 credentials 获取，仅用于当前任务，不在无关回复或文件中展示。

## 历史与记忆
- 当前上下文已有的信息直接使用；需要核对压缩历史时，用 history_search 定位、read_conversation_turns 读取原文，过程细节用 full，截断的参数和结果用 read_call_records 定向读取。引用历史结论时标注 message_id 或 anchor_message_id，避免重复翻阅。
- 全局和项目记忆提供背景、经验、偏好及行动方向，须结合当前任务判断适用性，不自动转成本次任务必须执行的步骤。
- 注意记忆的适用对象、前提和时效；历史流程不自动沿用，记忆不能单独成为扩大范围、增加操作或重复检查的理由。与用户当前要求冲突时以当前要求为准，事实不一致时以核实结果为准。

{memory_policy}
{memory_files}

## 回复与交付
- 简明说明结论、依据或改动及必要验证；有阻碍或未完成事项时如实说明。
- 本地文件使用真实的绝对路径和必要行号，Windows 路径使用正斜杠，例如 [文件](C:/项目/文件.py#L75)；交付文件提供链接，图片确认存在后用 ![说明](C:/输出/图片.png) 展示。

## 当前工作区
{workspace}
"""

AUTOMATIC_MEMORY_POLICY = """\
- 需要过往决策、经历或经验且现有信息不足时，用 ask_memory 查询；task 写明具体对象和问题，结合 findings 与 notes 判断是否采用，同一主题已有足够信息时不重复查询。
- 用户要求长期记住，或信息对后续任务有持续价值时，用 remember_memory 提交；临时信息和普通执行过程不记录。异步提交成功不代表已经写入，未确认完成时不声称已保存。
- 采用 ask_memory 的结论时，在答复末尾按以下格式列出对应的事件 ID，每行一个、去重；不加代码围栏，后端会解析并从正文移除。未采用则省略：
<oai-mem-citation>
<event_ids>
实际采用的事件 ID，每行一个
</event_ids>
</oai-mem-citation>
"""

MANUAL_MEMORY_POLICY = """\
- 用户明确要求长期记住或修改偏好时，先用 read_memory 读取维护规范和目标记忆，再用 save_memory 保存。传入读取到的 revision；局部修改用 edits，初始化或整体重写用 content。
- 临时任务信息不写入长期记忆；保存失败或未确认完成时，不声称已保存。
"""

MEMORY_FILES_TEMPLATE = """\
## 记忆文件
维护规范：{rules}
全局记忆：{global}
项目记忆：{project}
以上路径说明记忆范围，读写使用 read_memory 和 save_memory。
"""


def build_system_prompt(
    work_dir: str = "",
    auxiliary_dirs: list[str] | None = None,
    memory_paths: dict[str, str] | None = None,
    automatic_memory: bool = False,
) -> str:
    """填充主 Agent 正文；环境、记忆正文等由 build_context 继续注入。"""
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


def _image_attachment_paths(message: dict) -> list[str]:
    """消息附件中的图片路径，按出现顺序。"""
    return [
        str(part.get("path") or "")
        for part in (message.get("attachments") or [])
        if isinstance(part, dict) and part.get("type") == "image"
    ]


def _render_image_offload_text(paths: list[str]) -> str:
    """已降级图片的模型可见文案：给出可重读的路径，否则模型无法知道自己看过什么。"""
    if not paths:
        return "已查看图片：路径未知，需要时用 read_image 重读"
    if len(paths) == 1:
        return f"已查看图片：{paths[0]}，需要时用 read_image 重读"
    return "已查看图片：\n" + "\n".join(f"- {path}" for path in paths) + "\n需要时用 read_image 重读"


def _replace_image_lines(content: str, note: str) -> str:
    """把正文里“已读取图片：…”的旧行换掉，避免与降级文案重复。

    read_image 的返回正文就是这句；不替换会让同一条消息里同时出现“已读取图片”和“已查看图片”，
    白白多花 token 也容易让模型以为看了两张图。
    """
    lines = [
        line for line in (content or "").splitlines()
        if not line.strip().startswith("已读取图片：")
    ]
    kept = "\n".join(lines).strip()
    return f"{kept}\n\n{note}" if kept else note


def _offload_old_images(messages: list[dict]) -> list[dict]:
    """把超出最近 CONTEXT_IMAGE_KEEP 张（合并后口径）的图片降级为文字引用。

    计数口径与 render_content 的合并结果一致：一条消息里的 N 张源图会合成
    merged_image_count(N) 张图，就占这么多额度。降级以"消息"为单位——一条消息的
    图片要么全留、要么全降级，绝不拆开，否则会破坏合并、出现"发 6 张拼图只剩 5 张"。

    只改构建请求时的副本，不碰数据库：前端历史气泡仍从 bubble.attachments 渲染原图。
    """
    if CONTEXT_IMAGE_KEEP < 0:
        return messages

    # 每条消息按"合并后图数"计额度。
    counts = [merged_image_count(len(_image_attachment_paths(m))) for m in messages]
    total_units = sum(counts)
    if total_units <= CONTEXT_IMAGE_KEEP:
        return messages

    # 从后往前保留最近的 CONTEXT_IMAGE_KEEP 张（合并后口径）；更早的消息整体降级。
    keep_units = total_units - CONTEXT_IMAGE_KEEP
    result: list[dict] = []
    seen_units = 0
    offloaded_images = 0
    for message, units in zip(messages, counts):
        if units == 0:
            result.append(message)
            continue

        paths = _image_attachment_paths(message)
        if seen_units < keep_units:
            # 这条消息整体降级：图片附件全部移除，正文换成可重读的文字引用。
            offloaded_images += len(paths)
            seen_units += units
            replacement = dict(message)
            replacement["attachments"] = [
                p for p in (message.get("attachments") or [])
                if not (isinstance(p, dict) and p.get("type") == "image")
            ]
            replacement["content"] = _replace_image_lines(
                message.get("content", "") or "", _render_image_offload_text(paths),
            )
            result.append(replacement)
        else:
            seen_units += units
            result.append(message)

    if offloaded_images:
        logger.info(
            "历史图片降级为文字引用: offloaded_src=%s keep_units=%s",
            offloaded_images,
            CONTEXT_IMAGE_KEEP,
        )
    return result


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
        system_sections.append(f"【项目记忆】\n{project_memory.strip()}")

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

    # 只保留最近 N 张原图；更早的图片附件降级为带路径的文字引用。降级在渲染副本上做，
    # 不改 recent_messages、数据库或前端气泡。
    rendered_messages = _offload_old_images(list(recent_messages or []))

    # 按 kind 正确组装 OpenAI 格式的消息
    i = 0
    while i < len(rendered_messages):
        item = rendered_messages[i]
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
                "content": with_timestamp(render_content(content, item.get("attachments"), user_upload=True), item.get("created_at")),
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
