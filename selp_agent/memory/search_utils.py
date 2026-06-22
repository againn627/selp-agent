"""记忆检索共用工具。"""

from __future__ import annotations


def score_haystack(query: str, haystack: str, tokens: list[str], title: str = "") -> int:
    text = (haystack or "").lower()
    title_text = (title or "").lower()
    query_text = (query or "").lower()
    score = 0
    if query_text and query_text in text:
        score += 10
    for token in tokens:
        if token in text:
            score += 3
            if token in title_text:
                score += 2
    return score
