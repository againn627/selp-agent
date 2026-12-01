"""FastAPI entry point and factories for isolated agent runs."""

from __future__ import annotations

import os
import json
import time
from contextlib import asynccontextmanager
from typing import Any, Callable

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from .agent.context import build_system_prompt
from .agent_runtime import ProjectContext, RunContext, RunManager
from .config import APP_MODE, DATABASE_PATH, DEFAULT_BACKEND_PORT, USER_DATA_DIR, _hash_path, get_active_model, get_compaction_settings, load_config_dict
from .llm.client import LLMClient
from .llm.codebuddy import CodeBuddyClient
from .llm.provider import DEFAULT_MAX_TOKENS, ModelProvider
from .logging_utils import get_logger, setup_logging
from .memory import MemoryManager
from .memory.store import MemoryStore
from .memory.event_store import EventStore
from .memory.jobs import MemoryJobs
from .tools.agent import register_agent_tools
from .tools.base import ToolRegistry
from .tools.file import register_file_tools
from .tools.history import register_history_tools
from .tools.memory import register_memory_tools
from .tools.memory_agent import register_memory_agent_tools
from .tools.plan import register_plan_tools
from .tools.search import register_search_tools
from .tools.shell import register_shell_tools, shared_background_processes
from .tools.skill import register_skill_tools
from .tools.web import register_web_tools
from .tools.interaction import register_interaction_tools
from .extensions import ExtensionRegistry
from .browser_bridge import BrowserBridge
from .interactions import InteractionService
from .credentials import CredentialStore
from .module_config import ModuleConfigStore
from .services import ServiceRegistry


class BackendApp:
    """Shared services; mutable execution state lives in RunContext objects."""

    def __init__(self) -> None:
        self.logger = get_logger("selp_agent.server")
        self.store: MemoryStore
        self.run_manager: RunManager
        self.model_name = ""
        self.agent_config: dict[str, Any] = {}
        self.memory_config: dict[str, Any] = {}

    def init(self) -> None:
        config = load_config_dict()
        self.agent_config = config.get("agent") or {}
        self.memory_config = config.get("memory") or {}
        self.memory_config["db_path"] = str(DATABASE_PATH)
        self.store = MemoryStore(db_path=str(DATABASE_PATH))
        self.events = EventStore(self.store)
        self.memory_jobs = MemoryJobs(self)
        self.store.execute(
            "UPDATE runs SET status = 'interrupted', finished_at = ? WHERE status = 'running'",
            (time.time(),),
        )
        self.run_manager = RunManager(self.store)
        self.browser = BrowserBridge()
        self.interactions = InteractionService(self.store)
        self.credentials = CredentialStore(self.store)
        self.extensions = ExtensionRegistry()
        self.extensions.register("browser", "内置浏览器：网页阅读、截图、点击、输入和登录", self.browser.tools(), lambda: self.browser.available)
        self.module_config = ModuleConfigStore(self.store)
        self.services = ServiceRegistry(self.module_config)
        self._init_llm()

    def _init_llm(self) -> None:
        selected = get_active_model()
        self.model_name = selected[1] if selected else "无模型"

    @staticmethod
    def _llm_from_config(provider: dict[str, Any], model_id: str, reasoning_effort: str = "high") -> ModelProvider:
        if provider["type"] == "codebuddy":
            return CodeBuddyClient(
                model=model_id,
                provider_id=provider["id"],
                reasoning_effort=reasoning_effort,
            )
        return LLMClient(
            reasoning_effort=reasoning_effort,
            api_key=provider["api_key"],
            base_url=provider["base_url"],
            model=model_id,
            temperature=provider.get("temperature", 0.7),
            max_tokens=provider.get("max_tokens", DEFAULT_MAX_TOKENS),
        )

    def create_llm_factory(
        self, reasoning_effort: str | None = None, *, session_id: str | None = None,
        selection: dict | None = None,
    ) -> tuple[Callable[[], ModelProvider], str]:
        config = load_config_dict()
        if session_id is not None:
            selection = self.store.sessions.get_model(session_id)
            if selection is None:
                raise ValueError("请先为该会话选择模型")
        elif selection is None:
            selection = (config.get("llm", {}).get("active") or {})
        provider = next((p for p in config.get("llm", {}).get("providers", [])
                         if p["id"] == selection.get("provider_id")), None)
        model_id = selection.get("model_id")
        if not provider or not model_id:
            raise ValueError("该模型的提供商不存在，请重新选择模型")
        if provider["type"] == "openai" and not any(m["id"] == model_id for m in provider["models"]):
            raise ValueError("该模型已被移除，请重新选择模型")
        effort = reasoning_effort if reasoning_effort is not None else selection.get("reasoning_effort", "high")
        return lambda: self._llm_from_config(provider, model_id, effort), f"{provider['id']}:{model_id}"

    def create_llm(self, reasoning_effort: str | None = None, *, session_id: str | None = None) -> tuple[ModelProvider, str]:
        factory, model_id = self.create_llm_factory(reasoning_effort, session_id=session_id)
        return factory(), model_id

    def get_project_context(self, project_id: str) -> ProjectContext:
        record = self.store.projects.get(project_id)
        if not record:
            raise ValueError("项目不存在")
        return ProjectContext.from_record(record)

    def memory_for_project(self, project: ProjectContext | str) -> MemoryManager:
        context = self.get_project_context(project) if isinstance(project, str) else project
        compact_threshold, keep_tokens = get_compaction_settings(self.memory_config)
        return MemoryManager(
            store=self.store,
            project_id=context.project_id,
            project_context=context,
            compact_threshold=compact_threshold,
            keep_tokens=keep_tokens,
            automatic_memory=self.memory_enabled,
            events=self.events,
        )

    @property
    def memory_enabled(self) -> bool:
        return bool(self.memory_config.get("automatic_enabled", True))

    def build_tools(self, memory: MemoryManager) -> ToolRegistry:
        tools = ToolRegistry()
        tools.wait_for_user = self.browser.wait_until_resumed
        register_file_tools(tools)
        register_search_tools(tools)
        register_shell_tools(tools)
        register_web_tools(tools)
        register_interaction_tools(tools, self)
        self.extensions.register_tools(tools)
        register_plan_tools(tools)
        register_agent_tools(tools)
        register_skill_tools(tools, memory)
        # 本会话历史检索与会话能力相关，不随自动记忆开关变化
        register_history_tools(tools, memory)
        if memory.automatic_memory:
            register_memory_agent_tools(tools, self, memory)
        else:
            register_memory_tools(tools, memory)
        memory.set_tool_registry(tools)
        return tools

    def create_run(self, session_id: str, resume_run_id: str | None = None) -> RunContext:
        session = self.store.sessions.get_session(session_id)
        if not session:
            raise ValueError("会话不存在")
        project = self.get_project_context(session["project_id"])
        memory = self.memory_for_project(project)
        tools = self.build_tools(memory)
        if resume_run_id:
            row = self.store.fetchone("SELECT m.model_json FROM run_models m JOIN runs r ON r.id=m.run_id WHERE m.run_id=? AND r.session_id=?",
                                      (resume_run_id, session_id))
            if not row:
                raise ValueError("该任务没有保存模型选择，请重新发送消息")
            selection = json.loads(row["model_json"])
        else:
            selection = self.store.sessions.get_model(session_id)
            if selection is None:
                raise ValueError("请先为该会话选择模型")
        llm_factory, model_id = self.create_llm_factory(selection=selection)
        llm = llm_factory()
        memory.on_prompt_tokens = lambda tokens, sid=session_id: self.store.sessions.update_context_tokens(
            sid, tokens, estimated=False
        )
        # 提取不再跟随压缩：改成每天 0 点一次 + 启动补漏（jobs._schedule_daily）
        return self.run_manager.create(project, session_id, memory, tools, llm, model_id, llm_factory, resume_run_id=resume_run_id, model_selection=selection)

    def build_system_prompt(self, run: RunContext) -> str:
        return self.build_system_prompt_for_project(run.project, run.memory)

    @staticmethod
    def build_system_prompt_for_project(project: ProjectContext, memory: MemoryManager) -> str:
        memory_paths = {
            scope: str(memory.file_store.path_for(scope).resolve())
            for scope in ("rules", "global", "project")
        }
        return build_system_prompt(
            str(project.root_path) if project.root_path else "",
            [str(path) for path in project.auxiliary_paths],
            memory_paths,
            automatic_memory=memory.automatic_memory,
        )

    def get_project_name(self, project_id: str = "default") -> str:
        project = self.store.projects.get(project_id)
        return project["name"] if project else "未知项目"

    @staticmethod
    def hash_path(path: str) -> str:
        return _hash_path(path)


from ._backend_ref import set_backend  # noqa: E402
from .runtime_manager import shared_runtime  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    backend = BackendApp()
    backend.init()
    set_backend(backend)
    backend.memory_jobs.start()
    shared_runtime.start_background_install()
    # 语音服务是子进程，后端重启后会丢失；后台尝试自动拉起（已安装+总开关开时才起），
    # 失败静默、不阻塞后端启动，用户仍可在设置 → 语音里手动启动。
    import threading as _threading
    from .speech_manager import speech_manager as _speech_manager_start
    _threading.Thread(target=_speech_manager_start.auto_start_if_enabled, daemon=True,
                      name="speech-auto-start").start()
    get_logger("selp_agent.server").info("后端服务启动完成")
    yield
    backend.services.shutdown()
    from .speech_manager import speech_manager as _speech_manager
    _speech_manager.shutdown()
    backend.run_manager.cancel_all()
    shared_background_processes.stop_all()
    memory_jobs_stopped = backend.memory_jobs.stop()
    set_backend(None)
    if memory_jobs_stopped:
        backend.store.close()
    else:
        get_logger("selp_agent.server").warning("记忆任务仍在运行，等待进程退出后由下次启动恢复")
    get_logger("selp_agent.server").info("后端服务已关闭")


app = FastAPI(title="selp-agent", lifespan=lifespan)

# CORS：手机端 PWA 由后端同源托管，不依赖跨域；这里只保留桌面开发端口放行。
_default_cors = ["http://localhost:5174", "http://127.0.0.1:5174", "http://localhost:5176", "http://127.0.0.1:5176"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_default_cors,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def authenticate_api(request, call_next):
    """统一鉴权：/api/* 接受 desktop browser token 或远程短期令牌任一。

    - desktop：Electron 注入 SELPA_BROWSER_TOKEN，未注入时保持宽容（兼容纯本地/开发直跑）。
    - 手机 PWA：访问码换发的短期令牌，由 remote.auth 校验签名/版本/过期。
    这样一套 /api/* 接口同时服务两端，不再维护 /remote/* 的业务副本。
    """
    import hmac
    from fastapi.responses import JSONResponse

    path = request.url.path
    # Native file viewers use a scoped, expiring file capability, validated by
    # the content handler itself (never a general API bearer in the URL).
    if path.startswith('/api/fs/content/') and request.method in {'GET', 'HEAD'}:
        return await call_next(request)
    if not path.startswith("/api/") or path == "/api/health" or request.method == "OPTIONS":
        return await call_next(request)

    authorization = request.headers.get("authorization", "")
    bearer = authorization[7:].strip() if authorization.startswith("Bearer ") else ""

    local_token = os.environ.get("SELPA_BROWSER_TOKEN", "")
    if local_token and hmac.compare_digest(authorization, f"Bearer {local_token}"):
        return await call_next(request)

    # 远程令牌：仅当配置了访问码时校验；有效则放行。
    if bearer:
        try:
            from .remote import auth as remote_auth
            if remote_auth.verify_token(bearer):
                return await call_next(request)
        except Exception:
            pass

    if local_token or bearer:
        return JSONResponse({"detail": "未授权的请求"}, status_code=401)
    # browser token 未注入且请求无令牌：本地直跑宽容模式，保持既有行为。
    return await call_next(request)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "user_data_dir": str(USER_DATA_DIR), "app_mode": APP_MODE,
            "pid": os.getpid(), "owner_pid": int(os.environ.get("SELPA_ELECTRON_PID", "0"))}


@app.get("/api/status")
def status() -> dict[str, Any]:
    from ._backend_ref import _backend
    if _backend is None:
        return {"model_name": "", "project_name": "", "is_loading": False}
    return {
        "model_name": _backend.model_name,
        "project_name": "",
        "is_loading": bool(_backend.run_manager.active_session_ids()),
    }


from .api import interaction, chat, codebuddy, files, memories, messages, providers, projects, runtime, search, sessions, settings, skills, speech, uploads, usage  # noqa: E402
from .api import services as services_api  # noqa: E402
from .remote.router import admin_router, events_router, remote_router  # noqa: E402
from .remote.pwa import mount_pwa  # noqa: E402
from .remote.state import get_bind_host, record_runtime_listen  # noqa: E402

app.include_router(remote_router)
app.include_router(events_router)
app.include_router(admin_router)
app.include_router(interaction.router)
app.include_router(sessions.router)
app.include_router(search.router)
app.include_router(messages.router)
app.include_router(chat.router)
app.include_router(memories.router)
app.include_router(providers.router)
app.include_router(codebuddy.router)
app.include_router(projects.router)
app.include_router(runtime.router)
app.include_router(settings.router)
app.include_router(skills.router)
app.include_router(services_api.router)
app.include_router(speech.router)
app.include_router(uploads.router)
app.include_router(files.router)
app.include_router(usage.router)

# PWA 通配路由必须最后注册，避免吞掉 /remote/* 与 /api/* 接口。
mount_pwa(app)


def main() -> None:
    port = int(os.environ.get("SELPA_BACKEND_PORT", str(DEFAULT_BACKEND_PORT)))
    # 默认只监听回环；「启用远程访问」开启后监听 0.0.0.0（见 remote/state.py），重启应用生效。
    host = get_bind_host(os.environ.get("SELPA_BACKEND_HOST") or None)
    record_runtime_listen(host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
