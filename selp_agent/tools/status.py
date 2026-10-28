"""工具结果状态码：code 是唯一语义来源，status 只由 code 派生。"""

CODE_OK = "OK"
CODE_CANCELLED = "CANCELLED"
CODE_COMMAND_FAILED = "COMMAND_FAILED"
# 浏览器扩展的可恢复状态：工具本身没坏，模型已被告知下一步怎么处理。
CODE_USER_HANDOFF = "USER_HANDOFF"
CODE_BROWSER_BUSY = "BROWSER_BUSY"
CODE_RESULT_UNKNOWN = "RESULT_UNKNOWN"

STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"

# 工具本身正常执行，只是业务上没拿到成功结果：属于业务结果，不是工具故障。
BUSINESS_RESULT_CODES = frozenset({
    CODE_COMMAND_FAILED,
    CODE_USER_HANDOFF,
    CODE_BROWSER_BUSY,
    CODE_RESULT_UNKNOWN,
})


def derive_status(code: str) -> str:
    """把 code 折算成界面和模型都只认的三种状态之一。"""
    if code == CODE_OK or code in BUSINESS_RESULT_CODES:
        return STATUS_OK
    if code == CODE_CANCELLED:
        return STATUS_CANCELLED
    return STATUS_ERROR
