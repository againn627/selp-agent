"""FastAPI 后端入口 + BackendApp 全局单例。"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from .agent.context import build_system_prompt
from .config import (
    COMMON_PROJECT_DIR,
    delete_project,
    get_active_model,
    get_current_project_hash,
    get_models,
    get_project_dir,
    get_work_dir_str,
    list_projects,
    load_config_dict,
    load_project_config,
    save_config_dict,
    save_models,
    set_active_model,
    _hash_path,
)
from .llm.client import LLMClient
from .logging_utils import get_logger, setup_logging
from .memory import MemoryManager
from .tools.base import ToolRegistry
from .tools.agent import register_agent_tools
from .tools.file import register_file_tools
from .tools.memory import register_memory_tools
from .tools.plan import register_plan_tools
from .tools.search import register_search_tools
from .tools.shell import register_shell_tools
from .tools.skill import register_skill_tools
from .tools.web import register_web_tools


class BackendApp:
    """全局单例：持有 tools / memory / llm / 当前会话与项目状态。"""

    def __init__(self) -> None:
        self.logger = get_logger("selp_agent.server")
        self.tools: ToolRegistry
        self.memory: MemoryManager
        self.llm: LLMClient | None = None
        self.model_name: str = ""
        self.session_id: str = ""
        self.agent_config: dict[str, Any] = {}
        self.memory_config: dict[str, Any] = {}
        # 当前正在运行的 agent（按 session_id 索引），支持取消
        self._active_runners: dict[str, Any] = {}
        self._runners_lock = __import__("threading").Lock()

    # ------------------------------------------------------------------
    # 初始化
    # ------------------------------------------------------------------

    def init(self) -> None:
        """迁移 App.__init__ 的装配逻辑，无 Qt 依赖。"""
        config = load_config_dict()
        self.agent_config = config.get("agent") or {}
        self.memory_config = config.get("memory") or {}

        self.tools = ToolRegistry()
        hash_id = get_current_project_hash()
        register_file_tools(self.tools)
        register_search_tools(self.tools)
        register_shell_tools(self.tools)
        register_web_tools(self.tools)

        self._init_memory(hash_id)
        self._init_llm()

        # 注册 plan + agent 工具（需要 memory / llm 引用）
        register_plan_tools(self.tools)
        register_agent_tools(self.tools)

        # 恢复或创建默认会话
        last = self.memory.get_last_session()
        if last:
            self.session_id = last["id"]
        else:
            self.session_id = self.memory.create_session("默认会话")
        self.memory.current_session_id = self.session_id

        # 启动时异步压缩检查
        if self.llm:
            self.memory.check_and_compact_async(self.session_id, self.llm)

    def _init_memory(self, hash_id: str) -> None:
        """按项目 hash 初始化 MemoryManager（含 tool 注册）。"""
        if hash_id:
            db_path = str(get_project_dir(hash_id) / "memory.db")
        else:
            db_path = self.memory_config.get("db_path", str(COMMON_PROJECT_DIR / "memory.db"))

        self.memory = MemoryManager(db_path=db_path)
        self.memory.set_tool_registry(self.tools)
        register_search_tools(self.tools)
        register_skill_tools(self.tools, self.memory)
        register_memory_tools(self.tools, self.memory)

    def _init_llm(self) -> None:
        """按当前激活模型重建 LLMClient。"""
        model_cfg = get_active_model()
        if not model_cfg:
            self.model_name = "无模型"
            self.llm = None
            return
        self.llm = LLMClient(
            api_key=model_cfg.get("api_key", ""),
            base_url=model_cfg.get("base_url", ""),
            model=model_cfg.get("model", ""),
            temperature=model_cfg.get("temperature", 0.7),
            max_tokens=model_cfg.get("max_tokens", 8192),
        )
        self.model_name = model_cfg.get("model", "未知模型")
        self.logger.info("LLM 已初始化: model=%s", self.model_name)

    # ------------------------------------------------------------------
    # 项目切换
    # ------------------------------------------------------------------

    def switch_project(self, hash_id: str) -> dict[str, Any]:
        """切换项目，重建 memory + tools。返回新的 session 列表与当前 session_id。"""
        if hash_id == get_current_project_hash():
            return {
                "sessions": self.memory.list_sessions(limit=10),
                "session_id": self.session_id,
            }

        config = load_config_dict()
        config["current_project"] = hash_id
        save_config_dict(config)

        self.memory.close()
        self._init_memory(hash_id)

        last = self.memory.get_last_session()
        if last:
            self.session_id = last["id"]
        else:
            self.session_id = self.memory.create_session("新会话")
        self.memory.current_session_id = self.session_id

        self.logger.info("项目已切换: hash=%s", hash_id)
        return {
            "sessions": self.memory.list_sessions(limit=10),
            "session_id": self.session_id,
        }

    # ------------------------------------------------------------------
    # 构建 system prompt
    # ------------------------------------------------------------------

    def build_system_prompt(self) -> str:
        hash_id = get_current_project_hash()
        project_prompt = ""
        if hash_id:
            work_dir = get_work_dir_str()
            project_prompt = load_project_config(hash_id).get("prompt", "")
        else:
            work_dir = ""
        return build_system_prompt(work_dir, project_prompt)

    # ------------------------------------------------------------------
    # 会话标题
    # ------------------------------------------------------------------

    def maybe_update_session_title(self, session_id: str, first_text: str) -> None:
        sessions = {s["id"]: s["title"] for s in self.memory.list_sessions(limit=10)}
        title = sessions.get(session_id, "")
        if title in ("默认会话", "新会话", ""):
            new_title = first_text.strip().replace("\n", " ")[:12]
            if new_title:
                self.memory.update_session_title(session_id, new_title)

    # ------------------------------------------------------------------
    # 项目档案辅助
    # ------------------------------------------------------------------

    def get_project_name(self) -> str:
        hash_id = get_current_project_hash()
        if not hash_id:
            return "默认工作区"
        cfg = load_project_config(hash_id)
        return cfg.get("path", "未知项目")

    @staticmethod
    def hash_path(path: str) -> str:
        return _hash_path(path)


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

# 先创建 app、注册顶层端点，再 include 路由。
# BackendApp 单例存放在独立的 _backend_ref 模块中，由 api/* 从中读取，
# 从而彻底打破 server ↔ api 循环导入。
from ._backend_ref import set_backend  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    b = BackendApp()
    b.init()
    set_backend(b)
    get_logger("selp_agent.server").info("后端服务启动完成")
    yield
    set_backend(None)
    b.memory.close()
    get_logger("selp_agent.server").info("后端服务已关闭")


app = FastAPI(title="selp-agent", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/status")
def status() -> dict[str, Any]:
    from ._backend_ref import _backend
    if _backend is None:
        return {"model_name": "", "project_name": "", "is_loading": False}
    return {
        "model_name": _backend.model_name,
        "project_name": _backend.get_project_name(),
        "is_loading": any(
            r.is_alive() for r in _backend._active_runners.values()
        ),
    }


from .api import (  # noqa: E402
    chat,
    messages,
    models,
    projects,
    sessions,
    settings,
    skills,
)

app.include_router(sessions.router)
app.include_router(messages.router)
app.include_router(chat.router)
app.include_router(models.router)
app.include_router(projects.router)
app.include_router(settings.router)
app.include_router(skills.router)


def main() -> None:
    port = int(os.environ.get("SELPA_BACKEND_PORT", "6790"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
