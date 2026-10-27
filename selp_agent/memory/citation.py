"""事件记忆引用标记的流式过滤与统一解析。

主 Agent 在最终回答末尾追加结构化引用块，列出实际采用的事件 ID：

    <oai-mem-citation>
    <event_ids>
    32 位事件 ID，每行一个
    </event_ids>
    </oai-mem-citation>

提示词要求写在最后，但这里不依赖位置：标记可出现在任意位置，可出现多次。
块内没有合法事件 ID 的标记按普通文本原样保留，不吞正文；写了事件 ID 但未闭合的
标记在文本结束时丢弃。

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


class MemoryCitationStream:
    """增量过滤隐藏引用标记，同时记录每个标记的内容。

    ``push`` 返回可以立刻展示的文本；可能构成标记开头的一小段会被扣住，
    等后续分片到达再决定。``flush`` 在文本结束时调用，收尾未闭合的标记。
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._inside = False
        self._active_content = ""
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
        """结束当前块。块内没有合法事件 ID 时按普通文本还原，避免误吞正文。"""
        content = self._active_content
        self._inside = False
        self._active_content = ""
        if _ids_from_block(content):
            self.blocks.append(content)
        elif closed:
            out.append(CITATION_OPEN + content + CITATION_CLOSE)

    def _drain(self, final: bool) -> str:
        out: list[str] = []
        while True:
            if self._inside:
                index = self._buffer.find(CITATION_CLOSE)
                if index < 0:
                    self._active_content += self._buffer
                    self._buffer = ""
                    if not final:
                        break
                    # EOF 仍未闭合：有合法 ID 就当引用块收下，否则丢弃这段未完成的标记。
                    self._close_active(out, closed=False)
                    break
                self._active_content += self._buffer[:index]
                self._buffer = self._buffer[index + len(CITATION_CLOSE):]
                self._close_active(out)
                continue

            index = self._buffer.find(CITATION_OPEN)
            if index >= 0:
                out.append(self._buffer[:index])
                self._buffer = self._buffer[index + len(CITATION_OPEN):]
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
        return "".join(out)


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
    """按出现顺序收集块内的 32 位事件 ID 并去重。"""
    ids: list[str] = []
    for content in blocks:
        for event_id in _ids_from_block(content):
            if event_id not in ids:
                ids.append(event_id)
    return ids


def strip_memory_citations(text: str) -> tuple[str, list[str]]:
    """移除引用标记，返回 (可见文本, 引用的事件 ID 列表)。

    可见文本与 ID 出自同一次扫描，保证"被摘掉的标记"和"被记数的 ID"一致。
    """
    stream = MemoryCitationStream()
    visible = stream.push(text) + stream.flush()
    if stream.blocks:
        visible = visible.rstrip()
    return visible, citation_ids(stream.blocks)


def existing_event_ids(events, event_ids: list[str]) -> list[str]:
    """只保留真实存在于事件记忆库中的 ID，按引用顺序去重。

    用查库代替"从自然语言里猜 32 位十六进制串"，项目 ID、被排除的事件 ID
    不会混进来，真实引用也不会因为不在某个集合里被丢弃。
    """
    if events is None:
        return []
    checker = getattr(events, "existing_ids", None)
    if not callable(checker):
        return []
    return checker(event_ids)
