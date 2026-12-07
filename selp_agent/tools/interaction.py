"""General waiting, forms and credential tools."""
import json
import time

from .base import ToolDef, ToolResult
from .status import CODE_CANCELLED, CODE_OK


def register_interaction_tools(registry, backend):
    def wait(seconds: float, reason: str = "", context=None):
        if not 0 <= seconds <= 180:
            raise ValueError("单次等待必须在 0 到 180 秒之间")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if (context or {}).get("cancelled", {}).get("value"):
                return ToolResult("等待已取消", code=CODE_CANCELLED)
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        return ToolResult(f"已等待 {seconds:g} 秒。请检查目标状态。")

    registry.register(ToolDef("wait", "等待指定秒数（最多180秒，即3分钟），可取消。等待结束不表示目标条件成功。",
        {"type": "object", "properties": {"seconds": {"type": "number", "minimum": 0, "maximum": 180}, "reason": {"type": "string"}}, "required": ["seconds"], "additionalProperties": False}, wait))

    def request_user_input(title, fields, message="", context=None):
        result = backend.interactions.request(context, title, fields, message)
        return ToolResult(json.dumps(result, ensure_ascii=False), code=CODE_CANCELLED if result["status"] == "cancelled" else CODE_OK)

    registry.register(ToolDef("request_user_input", (
        "显示表单并阻塞等待用户提交/取消（期间不执行其他工具）。"
        "弹窗底部自带“补充说明”框，fields 不要重复加同类字段。"
        "返回 status(submitted/cancelled)、values(字段值)、note(用户补充，可能为空)；取消时 values 为空，note 当作正式输入处理。"
        "select 须给 options，fields=[] 请求确认，密码字段值会返回。"
        "所有字段均非必填，用户可留空或直接取消；会一直等待用户提交或取消，不会超时，只有任务被停止时才中断。"
    ),
        {"type": "object", "properties": {"title": {"type": "string", "maxLength": 160}, "message": {"type": "string"}, "fields": {"type": "array", "maxItems": 20, "items": {"type": "object", "properties": {"name": {"type": "string", "minLength": 1}, "label": {"type": "string"}, "type": {"enum": ["text", "textarea", "number", "select", "multiselect", "boolean", "password"]}, "required": {"type": "boolean"}, "options": {"type": "array", "items": {"type": "string"}}}, "required": ["name", "label", "type"], "additionalProperties": False}}}, "required": ["title", "fields"], "additionalProperties": False}, request_user_input))

    def run_credentials(action, credential_id="", name="", password="", username="", url="", notes="", context=None):
        try:
            return backend.credentials.execute(action=action, credential_id=credential_id, name=name,
                                              password=password, username=username, url=url, notes=notes)
        except ValueError as exc:
            return ToolResult.error(f"密码操作失败: {exc}", "INVALID_ARGUMENT")

    registry.register(ToolDef("credentials", (
        "管理用户保存的密码：list 列出名称与账号（含 id），get 获取密码原文，save 保存，delete 删除。"
        "get/delete 可用 credential_id，也可用 name（名称需唯一匹配）；只给 name 时按名称查找，未命中会返回现有记录列表。"
        "用户允许模型使用这些密码；密码仅用于当前任务，不要在无关回复或生成文件中重复展示。"
    ),
        {"type": "object", "properties": {"action": {"enum": ["list", "get", "save", "delete"]}, **{key: {"type": "string"} for key in ["credential_id", "name", "password", "username", "url", "notes"]}}, "required": ["action"], "additionalProperties": False}, run_credentials))
