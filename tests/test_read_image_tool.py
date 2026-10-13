"""read_image sends image bytes to the model as a tool image part."""

import base64
import json
from types import SimpleNamespace

from selp_agent.agent.context import build_context
from selp_agent.agent.loop import run_agent_sync
from selp_agent.tools.base import ToolRegistry, ToolResult
from selp_agent.tools import file as file_tools
from selp_agent.tools.file import _read_image, register_file_tools


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/4uoAAAAASUVORK5CYII="
)


def test_read_image_reaches_model_as_tool_image(tmp_path, monkeypatch):
    monkeypatch.setattr(file_tools, "_APP_ROOT", tmp_path / "app")
    path = tmp_path / "sample.png"
    path.write_bytes(PNG)
    registry = ToolRegistry()
    register_file_tools(registry)

    class Memory:
        project_context = SimpleNamespace(root_path=str(tmp_path))
        store = SimpleNamespace(plans=None)

        def build_prompt_messages(self, **_kwargs):
            return [{"role": "user", "content": "查看图片"}]

        def format_large_tool_result(self, _session_id, _tool_call_id, result):
            return result

        def record_tool_call(self, *_args, **_kwargs):
            pass

        def record_tool_result(self, *_args, **_kwargs):
            pass

        def record_assistant_message(self, *_args, **_kwargs):
            pass

    class Model:
        model = "vision-model"
        max_tokens = 100
        calls = 0
        tool_content = None

        def chat(self, messages, tools):
            self.calls += 1
            if self.calls == 1:
                assert any(tool["function"]["name"] == "read_image" for tool in tools)
                yield {
                    "type": "finish",
                    "reason": "tool_calls",
                    "tool_calls": [{
                        "id": "image-call",
                        "type": "function",
                        "function": {"name": "read_image", "arguments": json.dumps({"path": str(path)})},
                    }],
                }
            else:
                self.tool_content = messages[-1]["content"]
                yield {"type": "text_delta", "text": "已看到图片"}
                yield {"type": "finish", "reason": "stop"}

    model = Model()
    finished = []
    run_agent_sync(model, registry, Memory(), "session", "", "查看图片", callbacks={"finished": finished.append})
    assert finished == ["已看到图片"]
    assert model.tool_content[0]["type"] == "text"
    assert model.tool_content[1]["type"] == "image_url"
    assert model.tool_content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert base64.b64decode(model.tool_content[1]["image_url"]["url"].split(",", 1)[1]) == PNG

    restored = build_context("系统", "", recent_messages=[
        {"kind": "tool_call", "tool_name": "read_image", "tool_call_id": "image-call", "tool_args": {"path": str(path)}},
        {"kind": "tool_result", "tool_name": "read_image", "tool_call_id": "image-call", "content": f"已读取图片：{path}"},
    ])
    assert restored[-1]["content"][1]["type"] == "image_url"


def test_read_image_rejects_app_files():
    result = _read_image(__file__)
    assert not isinstance(result, ToolResult)
    assert "不允许访问 selp-agent 项目目录" in result
