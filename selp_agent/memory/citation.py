"""进展记忆引用标记的流式过滤与统一解析。

主 Agent 在最终回答末尾追加结构化引用块，列出实际采用的进展 ID：

    <oai-mem-citation>
    <event_ids>
    32 位进展 ID，每行一个（字段名沿用 event_ids，语义是进展 ID）
    </event_ids>
    </oai-mem-citation>

提示词要求写在最后，但这里不依赖位置：标记可出现在任意位置，可出现多次。
Markdown 行内代码和围栏代码中的标记按示例原样显示，不作为引用。
块内没有合法进展 ID 的标记（包括未闭合的标记）按普通文本原样保留，不吞正文；
含合法进展 ID 的引用块隐藏并记录 ID。

清理可见文本和提取引用 ID 使用同一份解析结果（``MemoryCitationStream``），
避免"删除用一套正则、计数用另一套"造成的错位。
"""

from __future__ import annotations

import re

CITATION_OPEN = "<oai-mem-citation>"
CITATION_CLOSE = "</oai-mem-citation>"

_EVENT_IDS_BLOCK = re.compile(r"<event_ids>(.*?)</event_ids>", re.S)
_HEX32 = re.compile(r"[0-9a-f]{32}")
_IDS_SEPARATORS = re.compile(r"[\s,，;；]+")


def _inside_markdown_code(text: str) -> bool:
    """判断文本末尾是否在代码中；只在发现引用开头时扫描，支持跨流分片。"""
    fence = ""
    span_size = 0
    for line in text.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) +
                            "{" + str(len(fence)) + r",}[ \t]*", line):
                fence = ""
            continue
        opening = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if not span_size and opening:
            marker, info = opening.groups()
            if marker[0] == "~" or "`" not in info:
                fence = marker
                continue
        if not line.strip():
            span_size = 0
        for match in re.finditer(r"`+", line):
            if not span_size:
                # 代码外反斜杠可以转义反引号；代码内反斜杠按字面解释。
                before = line[:match.start()]
                if (len(before) - len(before.rstrip("\\"))) % 2:
                    continue
                span_size = len(match.group())
            elif len(match.group()) == span_size:
                span_size = 0
    return bool(fence or span_size)


class MemoryCitationStream:
    """增量过滤隐藏引用标记，同时记录每个标记的内容。

    ``push`` 返回可以立刻展示的文本；可能构成标记开头的一小段会被扣住，
    等后续分片到达再决定。``flush`` 在文本结束时调用，收尾未闭合的标记。
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._inside = False
        self._active_content = ""
        self._visible_text = ""
        self.blocks: list[str] = []

    def _pending_prefix_len(self) -> int:
        for size in range(len(CITATION_OPEN) - 1, 0, -1):
            if self._buffer.endswith(CITATION_OPEN[:size]):
                return size
        return 0

    def push(self, chunk: str) -> str:
        self._buffer += chunk
        return self._drain(final=False)

    def flush(self) -> str:
        return self._drain(final=True)

    def _close_active(self, out: list[str], closed: bool = True) -> None:
        """结束当前块。块内没有合法进展 ID 时按普通文本还原，避免误吞正文。"""
        content = self._active_content
        self._inside = False
        self._active_content = ""
        if _ids_from_block(content):
            self.blocks.append(content)
        else:
            out.append(CITATION_OPEN + content + (CITATION_CLOSE if closed else ""))

    def _drain(self, final: bool) -> str:
        out: list[str] = []
        while True:
            if self._inside:
                self._active_content += self._buffer
                self._buffer = ""
                index = self._active_content.find(CITATION_CLOSE)
                nested = self._active_content.find(CITATION_OPEN)
                if nested >= 0 and (index < 0 or nested < index):
                    prefix = self._active_content[:nested]
                    if not _ids_from_block(prefix):
                        # 先前只是未闭合的格式说明，不能连后面的真正引用一起吞掉。
                        out.append(CITATION_OPEN + prefix)
                        self._buffer = self._active_content[nested:]
                        self._active_content = ""
                        self._inside = False
                        continue
                if index < 0:
                    if not final:
                        break
                    # EOF 未闭合且没有合法 ID 时还原正文，不能把格式说明吞掉。
                    self._close_active(out, closed=False)
                    break
                self._buffer = self._active_content[index + len(CITATION_CLOSE):]
                self._active_content = self._active_content[:index]
                self._close_active(out)
                continue

            index = self._buffer.find(CITATION_OPEN)
            if index >= 0:
                out.append(self._buffer[:index])
                self._buffer = self._buffer[index + len(CITATION_OPEN):]
                if _inside_markdown_code(self._visible_text + "".join(out) + CITATION_OPEN):
                    out.append(CITATION_OPEN)
                    continue
                self._inside = True
                self._active_content = ""
                continue

            if final:
                out.append(self._buffer)
                self._buffer = ""
                break

            hold = self._pending_prefix_len()
            if hold:
                out.append(self._buffer[:-hold])
                self._buffer = self._buffer[-hold:]
            else:
                out.append(self._buffer)
                self._buffer = ""
            break
        visible = "".join(out)
        self._visible_text += visible
        return visible


def _ids_from_block(content: str) -> list[str]:
    match = _EVENT_IDS_BLOCK.search(content)
    # 模型若套用别的分节格式（如 citation_entries / rollout_ids），退回到整块扫描。
    raw = _IDS_SEPARATORS.split(match.group(1)) if match else _HEX32.findall(content.lower())
    ids: list[str] = []
    for item in raw:
        candidate = str(item).strip().lower()
        if _HEX32.fullmatch(candidate) and candidate not in ids:
            ids.append(candidate)
    return ids


def citation_ids(blocks: list[str]) -> list[str]:
    """按出现顺序收集块内的 32 位进展 ID 并去重。"""
    ids: list[str] = []
    for content in blocks:
        for event_id in _ids_from_block(content):
            if event_id not in ids:
                ids.append(event_id)
    return ids


def strip_memory_citations(text: str) -> tuple[str, list[str]]:
    """移除引用标记，返回 (可见文本, 引用的进展 ID 列表)。

    可见文本与 ID 出自同一次扫描，保证"被摘掉的标记"和"被记数的 ID"一致。
    """
    stream = MemoryCitationStream()
    visible = stream.push(text) + stream.flush()
    if stream.blocks:
        visible = visible.rstrip()
    return visible, citation_ids(stream.blocks)


def existing_event_ids(events, event_ids: list[str]) -> list[str]:
    """只保留真实存在于进展记忆库中的 ID，按引用顺序去重。

    用查库代替"从自然语言里猜 32 位十六进制串"，项目 ID、不存在的进展 ID
    不会混进来，真实引用也不会因为不在某个集合里被丢弃。
    """
    if events is None:
        return []
    checker = getattr(events, "existing_ids", None)
    if not callable(checker):
        return []
    return checker(event_ids)
