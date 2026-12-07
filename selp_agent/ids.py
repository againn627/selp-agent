"""应用自有 ID：96 位随机数，16 个 URL / 文件名安全字符。"""
import secrets


def new_id() -> str:
    return secrets.token_urlsafe(12)
