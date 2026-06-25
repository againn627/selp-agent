"""selp-agent 应用 — QApplication + 主窗口 + Agent 绑定"""

from __future__ import annotations

import json
import threading

from PySide6.QtWidgets import QDialog, QMessageBox

from .agent.context import build_system_prompt
from .agent.loop import run_agent_in_thread
from .config import (
    COMMON_PROJECT_DIR,
    USER_DATA_DIR,
    delete_project,
    get_active_model,
    get_current_project_hash,
    get_models,
    get_project_dir,
    get_work_dir_str,
    load_config_dict,
    load_project_config,
    save_config_dict,
    save_models,
    set_active_model,
)
from .llm.client import LLMClient
from .logging_utils import get_logger
from .memory import MemoryManager
from .tools.base import ToolRegistry
from .tools.file import register_file_tools
from .tools.memory import register_memory_tools
from .tools.search import register_search_tools
from .tools.shell import register_shell_tools
from .tools.skill import register_skill_tools
from .tools.web import register_web_tools
from .ui.main_window import MainWindow
from .ui.model_dialog import ModelDialog
from .ui.project_dialog import ProjectDialog
from .ui.skill_manager_dialog import SkillManagerDialog


class App:
    """应用主控 — 组装各模块，绑定 UI 与 Agent"""

    def __init__(self):
        self.logger = get_logger("selp_agent.app")
        config = load_config_dict()
        self.agent_config = config.get("agent") or {}
        self.memory_config = config.get("memory") or {}

        self.tools = ToolRegistry()
        # 启动时根据 current_project 确定项目类型
        hash_id = get_current_project_hash()
        project_type = "common"
        if hash_id:
            project_cfg = load_project_config(hash_id)
            project_type = project_cfg.get("type", "common")
        register_file_tools(self.tools, project_type)
        register_search_tools(self.tools)
        register_shell_tools(self.tools)
        register_web_tools(self.tools)

        # 启动时根据 current_project 选择正确的数据库
        if hash_id:
            db_path = str(get_project_dir(hash_id) / "memory.db")
        else:
            db_path = self.memory_config.get("db_path", str(COMMON_PROJECT_DIR / "memory.db"))

        self.memory = MemoryManager(db_path=db_path)
        self.memory.set_tool_registry(self.tools)
        if hash_id:
            self.memory.set_project_type(project_type)
        register_search_tools(self.tools)
        register_skill_tools(self.tools, self.memory)
        register_memory_tools(self.tools, self.memory)

        # 加载最近一个会话，没有则新建
        last = self.memory.get_last_session()
        if last:
            self.session_id = last["id"]
        else:
            self.session_id = self.memory.create_session("默认会话")
        self.memory.current_session_id = self.session_id

        self.window = MainWindow()
        self._current_thread = None
        self._run_id = 0
        self._model_name = ""

        # 初始化 LLM（依赖配置中的激活模型）
        self._init_llm()

        # 绑定 UI 事件
        self.window.input_bar.send_clicked.connect(self._on_send)
        self.window.input_bar.stop_clicked.connect(self._on_stop)
        self.window.session_sidebar.new_session_requested.connect(self._on_new_session)
        self.window.session_sidebar.session_selected.connect(self._on_switch_session)
        self.window.session_sidebar.session_delete_requested.connect(self._on_delete_session)
        self.window.skill_manager_triggered.connect(self._on_skill_manager)
        self.window.settings_changed.connect(self._on_settings_changed)
        self.window.project_switched.connect(self._on_project_switched)
        self.window.project_edit_requested.connect(self._on_project_edit)
        self.window.project_delete_requested.connect(self._on_project_delete)

        # 回滚
        self.window.chat_panel.rollback_clicked.connect(self._on_rollback_to_message)

        # 模型菜单事件
        self.window.model_switch_requested.connect(self._on_model_switch)
        self.window.model_edit_requested.connect(self._on_model_edit)
        self.window.model_delete_requested.connect(self._on_model_delete)
        self.window.model_add_requested.connect(self._on_model_add)

        self._refresh_session_list()
        if last:
            self._load_session_messages(self.session_id)

        # 启动时异步处理所有未扫描的 session（兜底）
        self._process_unscanned_sessions()

        # 启动时检查当前 session 上下文大小，超过阈值则异步压缩
        self.memory.check_and_compact_async(self.session_id, self.llm)

    def _get_project_name(self) -> str:
        """返回当前项目显示名。"""
        hash_id = get_current_project_hash()
        if not hash_id:
            return "默认工作区"
        cfg = load_project_config(hash_id)
        return cfg.get("path", "未知项目")

    def _connect_model_label(self, model_name: str):
        project = self._get_project_name()
        self.window.set_status(f"就绪 | {model_name} | 项目: {project}")

    def _init_llm(self):
        """根据当前激活模型重建 LLMClient。"""
        model_cfg = get_active_model()
        if not model_cfg:
            self._model_name = "无模型"
            self._connect_model_label(self._model_name)
            return
        self.llm = LLMClient(
            api_key=model_cfg.get("api_key", ""),
            base_url=model_cfg.get("base_url", ""),
            model=model_cfg.get("model", ""),
            temperature=model_cfg.get("temperature", 0.7),
            max_tokens=model_cfg.get("max_tokens", 4096),
        )
        self._model_name = model_cfg.get("model", "未知模型")
        self._connect_model_label(self._model_name)
        self.logger.info("LLM 已初始化: model=%s", self._model_name)

    def _on_settings_changed(self):
        """非模型类的通用设置变更。"""
        config = load_config_dict()
        self.agent_config = config.get("agent", {})
        self.memory_config = config.get("memory", {})
        self.logger.info("通用配置已更新")

    # ------------------------------------------------------------------
    # 模型管理
    # ------------------------------------------------------------------

    def _on_model_switch(self, model_id: str):
        set_active_model(model_id)
        self._init_llm()
        self.window.refresh_model_menu()
        self.logger.info("模型已切换: model_id=%s", model_id)

    def _on_model_edit(self, model_id: str):
        models = get_models()
        target = None
        for m in models:
            if m.get("id") == model_id:
                target = m
                break
        if not target:
            return

        dlg = ModelDialog(self.window, model_data=target)
        if dlg.exec() != QDialog.Accepted:
            return

        updated = dlg.get_data()
        for i, m in enumerate(models):
            if m.get("id") == model_id:
                models[i] = updated
                break

        save_models(models)
        self.window.refresh_model_menu()

        active = get_active_model()
        if active and active.get("id") == model_id:
            self._init_llm()
            self.logger.info("当前激活模型已更新: model_id=%s", model_id)

    def _on_model_delete(self, model_id: str):
        models = get_models()
        if len(models) <= 1:
            QMessageBox.warning(self.window, "提示", "至少需要保留一个模型配置")
            return

        ret = QMessageBox.question(
            self.window,
            "确认删除",
            "确定要删除该模型配置吗？",
        )
        if ret != QMessageBox.Yes:
            return

        new_models = [m for m in models if m.get("id") != model_id]
        active = get_active_model()
        active_id = active.get("id") if active else ""

        if model_id == active_id and new_models:
            active_id = new_models[0].get("id")
        elif not new_models:
            active_id = ""

        save_models(new_models, active_id)
        self.window.refresh_model_menu()

        if new_models and active_id:
            self._init_llm()
        else:
            self._model_name = "无模型"
            self._connect_model_label(self._model_name)
        self.logger.info("模型已删除: model_id=%s", model_id)

    def _on_model_add(self):
        dlg = ModelDialog(self.window)
        if dlg.exec() != QDialog.Accepted:
            return

        new_model = dlg.get_data()
        models = get_models()
        models.append(new_model)

        save_models(models, new_model.get("id"))
        self.window.refresh_model_menu()
        self._init_llm()
        self.logger.info("模型已新增并激活: model_id=%s", new_model.get("id"))

    def _on_project_switched(self, hash_id: str):
        self.switch_project(hash_id)

    def _on_project_edit(self, hash_id: str):
        dlg = ProjectDialog(self.window, hash_id=hash_id)
        dlg.exec()
        self.window.refresh_project_menu()

    def _on_project_delete(self, hash_id: str):
        if hash_id == get_current_project_hash():
            self.switch_project("")
        delete_project(hash_id)
        self.window.refresh_project_menu()

    def switch_project(self, hash_id: str):
        """切换项目（热切换），切换记忆库、系统提示词与 UI。"""
        # 如果目标项目与当前相同，不处理
        if hash_id == get_current_project_hash():
            return

        # 保存当前会话记忆（后台异步提取，不阻塞 UI）
        if self.session_id:
            self.memory.extract_memories_async(self.session_id, llm=self.llm, force=True)

        # 写入主配置
        config = load_config_dict()
        config["current_project"] = hash_id
        save_config_dict(config)

        # 关闭旧 MemoryManager，重新打开（指向新项目 DB）
        self.memory.close()
        project_cfg = load_project_config(hash_id)
        project_path = project_cfg.get("path", "")
        db_path = str(get_project_dir(hash_id) / "memory.db")

        project_type = project_cfg.get("type", "common")
        self.memory = MemoryManager(db_path=db_path)
        self.memory.set_tool_registry(self.tools)
        self.memory.set_project_type(project_type)
        register_file_tools(self.tools, project_type)
        register_skill_tools(self.tools, self.memory)
        register_memory_tools(self.tools, self.memory)

        # 重新加载最近会话
        last = self.memory.get_last_session()
        if last:
            self.session_id = last["id"]
        else:
            self.session_id = self.memory.create_session("默认会话")
        self.memory.current_session_id = self.session_id

        # 刷新 UI
        self.window.chat_panel.clear()
        self._load_session_messages(self.session_id)
        self._refresh_session_list()
        self.window.refresh_project_menu()
        self._connect_model_label(self._model_name)

        work_dir = get_work_dir_str()
        self.logger.info("项目已切换: hash=%s path=%s work_dir=%s", hash_id, project_path, work_dir)

    def _build_system_prompt(self) -> str:
        """根据当前项目/工作区构建系统提示词。"""
        hash_id = get_current_project_hash()
        project_prompt = ""
        if hash_id:
            work_dir = get_work_dir_str()
            project_prompt = load_project_config(hash_id).get("prompt", "")
        else:
            work_dir = ""
        return build_system_prompt(work_dir, project_prompt)

    def _reset_loading(self, status: str | None = None):
        self.window.set_loading(False)
        project = self._get_project_name()
        self.window.set_status(status or f"就绪 | {self._model_name} | 项目: {project}")

    def _stop_current_task(self, status: str = "已停止"):
        self._run_id += 1
        if self._current_thread and self._current_thread.isRunning():
            self._current_thread._cancel()
        self._current_thread = None
        self._reset_loading(status)

    def _on_send(self, text: str):
        # 取消上一个请求
        if self._current_thread and self._current_thread.isRunning():
            self._stop_current_task("已取消上一任务")

        text = text.strip()
        if not text:
            return

        # 保存用户消息到 DB（先保存以获取 message_id，用于气泡显示回滚按钮）
        msg_id = self.memory.record_user_message(self.session_id, text)

        # UI 显示用户消息
        self.window.chat_panel.add_bubble("user", text, message_id=msg_id)
        self.window.set_loading(True)

        # 如果是默认/新会话，用用户消息前12字作为标题
        self._maybe_update_session_title(text)

        self.logger.info("开始处理用户请求: session_id=%s text=%s", self.session_id, text[:200])

        # 启动 Agent 线程（messages 构建在后台线程完成，避免阻塞 UI）
        thread, signals = run_agent_in_thread(
            self.llm,
            self.tools,
            self.memory,
            self.session_id,
            self._build_system_prompt(),
            text,
            max_turns=int(self.agent_config.get("max_turns", 50)),
        )
        self._current_thread = thread
        self._run_id += 1
        run_id = self._run_id

        # 跟踪当前 UI 状态
        state = {
            "thinking_idx": -1,
            "thinking_buf": [],
            "text_idx": -1,
            "text_buf": [],
            "tool_map": {},  # tool_call_id -> bubble_idx
        }

        def on_thinking_start():
            if run_id != self._run_id:
                return
            state["thinking_idx"] = self.window.chat_panel.add_bubble("thinking")
            state["thinking_buf"] = []

        def on_thinking_delta(t: str):
            if run_id != self._run_id:
                return
            state["thinking_buf"].append(t)
            self.window.chat_panel.append_bubble_text(state["thinking_idx"], t)

        def on_thinking_end():
            if run_id != self._run_id:
                return
            self.window.chat_panel.stop_thinking(state["thinking_idx"])
            thinking_text = "".join(state["thinking_buf"])
            if thinking_text.strip():
                self.memory.record_thinking(self.session_id, thinking_text)

        def on_text_start():
            if run_id != self._run_id:
                return
            state["text_idx"] = self.window.chat_panel.add_bubble("assistant")
            state["text_buf"] = []

        def on_text_delta(t: str):
            if run_id != self._run_id:
                return
            state["text_buf"].append(t)
            self.window.chat_panel.append_bubble_text(state["text_idx"], t)

        def on_tool_call_start(name: str, tool_call_id: str = ""):
            if run_id != self._run_id:
                return
            idx = self.window.chat_panel.add_bubble("tool", f"准备调用 {name}...")
            self.window.chat_panel.set_tool_loading(idx, True)
            if tool_call_id:
                state["tool_map"][tool_call_id] = idx

        def on_tool_call(name: str, args_json: str, tool_call_id: str = ""):
            if run_id != self._run_id:
                return
            if tool_call_id and tool_call_id in state["tool_map"]:
                idx = state["tool_map"][tool_call_id]
                self.window.chat_panel.replace_bubble_text(
                    idx, f"调用 {name}({args_json})..."
                )
            else:
                idx = self.window.chat_panel.add_bubble("tool", f"调用 {name}({args_json})...")
                self.window.chat_panel.set_tool_loading(idx, True)
                if tool_call_id:
                    state["tool_map"][tool_call_id] = idx
            try:
                args = json.loads(args_json)
            except json.JSONDecodeError:
                args = {"raw_args": args_json}
            self.memory.record_tool_call(self.session_id, name, args, tool_call_id=tool_call_id)
            self.logger.info(
                "记录工具调用: session_id=%s tool=%s tool_call_id=%s args=%s",
                self.session_id,
                name,
                tool_call_id,
                args_json[:200],
            )

        def on_tool_result(name: str, result: str, tool_call_id: str = ""):
            if run_id != self._run_id:
                return
            preview = result[:300]
            self.window.chat_panel.add_bubble("tool_result", f"{name}: {preview}")
            if tool_call_id and tool_call_id in state["tool_map"]:
                idx = state["tool_map"].pop(tool_call_id)
                self.window.chat_panel.set_tool_loading(idx, False)
            self.memory.record_tool_result(
                self.session_id, name, result, llm=self.llm, tool_call_id=tool_call_id
            )
            self.logger.info(
                "记录工具结果: session_id=%s tool=%s tool_call_id=%s result=%s",
                self.session_id,
                name,
                tool_call_id,
                preview[:200],
            )

        def on_finished(final_text: str):
            if run_id != self._run_id:
                return
            self._reset_loading()
            self._current_thread = None
            if state["text_buf"]:
                reply_text = "".join(state["text_buf"])
                self.window.chat_panel.replace_bubble_text(state["text_idx"], reply_text)
            else:
                reply_text = final_text
            self.memory.record_assistant_message(self.session_id, reply_text, llm=self.llm)
            self.logger.info(
                "请求处理完成: session_id=%s reply_length=%s",
                self.session_id,
                len(reply_text),
            )

        def on_error(err: str):
            if run_id != self._run_id:
                return
            self._reset_loading(f"错误 | {self._model_name}")
            self._current_thread = None
            self.window.chat_panel.add_bubble("assistant", f"错误: {err}")
            self.logger.exception("请求处理失败: session_id=%s error=%s", self.session_id, err)

        signals.thinking_start.connect(on_thinking_start)
        signals.thinking_delta.connect(on_thinking_delta)
        signals.thinking_end.connect(on_thinking_end)
        signals.text_start.connect(on_text_start)
        signals.text_delta.connect(on_text_delta)
        signals.tool_call_start.connect(on_tool_call_start)
        signals.tool_call.connect(on_tool_call)
        signals.tool_result.connect(on_tool_result)
        signals.compact_start.connect(
            lambda: self.window.set_status("整理历史记录中...")
        )
        signals.compact_end.connect(
            lambda: self.window.set_status(f"就绪 | {self._model_name} | 项目: {self._get_project_name()}")
        )
        signals.finished.connect(on_finished)
        signals.error.connect(on_error)

        thread.start()

    def _on_stop(self):
        self._stop_current_task()

    def _maybe_update_session_title(self, text: str):
        sessions = {s["id"]: s["title"] for s in self.memory.list_sessions(limit=10)}
        title = sessions.get(self.session_id, "")
        if title in ("默认会话", "新会话", ""):
            new_title = text.strip().replace("\n", " ")[:12]
            if new_title:
                self.memory.update_session_title(self.session_id, new_title)
                self._refresh_session_list()

    def _refresh_session_list(self):
        sessions = self.memory.list_sessions(limit=10)
        self.window.session_sidebar.set_sessions(sessions)
        self.window.session_sidebar.set_current_session(self.session_id)

    def _on_new_session(self):
        self._stop_current_task("已停止")
        self.session_id = self.memory.create_session("新会话")
        self.memory.current_session_id = self.session_id
        self.window.chat_panel.clear()
        self._refresh_session_list()
        self.window.input_bar.setFocus()

    def _on_switch_session(self, session_id: str):
        # 切走前，把旧会话的遗漏记忆提炼完（后台异步，不阻塞 UI）
        if self.session_id and self.session_id != session_id:
            self.memory.extract_memories_async(self.session_id, llm=self.llm, force=True)
        self._stop_current_task("已停止")
        self.session_id = session_id
        self.memory.current_session_id = session_id
        self.window.chat_panel.clear()
        self._load_session_messages(session_id)
        self._refresh_session_list()
        self.window.input_bar.setFocus()

    def _on_delete_session(self, session_id: str):
        from PySide6.QtWidgets import QMessageBox
        ret = QMessageBox.question(
            self.window,
            "确认删除",
            "确定要删除该会话及其所有对话记录吗？此操作不可撤销。",
        )
        if ret != QMessageBox.Yes:
            return
        self.memory.delete_session(session_id)
        if self.session_id == session_id:
            self.window.chat_panel.clear()
            last = self.memory.get_last_session()
            if last:
                self.session_id = last["id"]
                self._load_session_messages(self.session_id)
            else:
                self.session_id = self.memory.create_session("新会话")
        self._refresh_session_list()

    def _on_rollback_to_message(self, message_id: int):
        """回滚到指定用户消息，删除其后所有内容，并把该消息回填到输入框。"""
        from PySide6.QtWidgets import QMessageBox

        # 确认弹窗
        ret = QMessageBox.question(
            self.window,
            "确认回滚",
            "回滚后将删除此消息之后的所有对话记录，且不可撤销。\n确定要继续吗？",
        )
        if ret != QMessageBox.Yes:
            return

        # 停止当前任务
        self._stop_current_task("已停止")

        # 获取回填内容（回滚前先取到消息原文）
        messages = self.memory.store.sessions.get_recent_messages(self.session_id, limit=200)
        user_text = ""
        for msg in messages:
            if msg["id"] == message_id and msg["role"] == "user":
                user_text = msg["content"]
                break

        # 执行回滚
        result = self.memory.rollback_to_message(self.session_id, message_id - 1)
        self.logger.info(
            "回滚结果: session_id=%s message_id=%s deleted_msgs=%s",
            self.session_id, message_id, result.get("deleted_messages", 0),
        )

        # 刷新 UI
        self.window.chat_panel.clear()
        self._load_session_messages(self.session_id)

        # 回填用户消息到输入框
        if user_text:
            self.window.input_bar.set_input_text(user_text)
            self.window.input_bar.setFocus()

    def _load_session_messages(self, session_id: str):
        messages = self.memory.store.sessions.get_recent_messages(session_id, limit=200)
        for msg in messages:
            role = msg["role"]
            kind = msg["kind"]
            content = msg["content"]
            msg_id = msg["id"]
            if kind == "thinking":
                idx = self.window.chat_panel.add_bubble("thinking")
                self.window.chat_panel.append_bubble_text(idx, content)
                self.window.chat_panel.stop_thinking(idx)
            elif kind == "tool_call":
                tool_name = msg.get("tool_name", "")
                self.window.chat_panel.add_bubble("tool", content)
            elif kind == "tool_result":
                tool_name = msg.get("tool_name", "")
                preview = content[:1000]
                self.window.chat_panel.add_bubble("tool_result", f"{tool_name}: {preview}")
            elif role == "user":
                self.window.chat_panel.add_bubble("user", content, message_id=msg_id)
            elif role == "assistant":
                self.window.chat_panel.add_bubble("assistant", content)
        self.window.chat_panel.scroll_to_bottom()

    def _process_unscanned_sessions(self):
        """启动时遍历所有 session，把长期记忆扫描未完成的处理掉（后台线程）。"""
        def _scan():
            try:
                sessions = self.memory.list_sessions(limit=100)
                for session in sessions:
                    last_scanned = session.get("memory_scanned_until_message_id", 0)
                    last_message = self.memory.store.sessions.get_last_message_id(session["id"])
                    if last_message and last_scanned < last_message:
                        self.memory.extract_memories_async(session["id"], llm=self.llm, force=True)
            except Exception:
                self.logger.exception("启动时处理未扫描 session 失败")

        threading.Thread(target=_scan, daemon=True).start()

    def _on_skill_manager(self):
        self._skill_dialog = SkillManagerDialog(self.window)
        dialog = self._skill_dialog
        skills = self.memory.list_skills()
        dialog.set_skills(skills)
        if skills:
            first = skills[0]["name"]
            detail = self.memory.get_skill_info(first)
            dialog.set_skill_detail(detail)
        dialog.skill_selected.connect(self._on_skill_dialog_selected)
        dialog.delete_skill_requested.connect(self._on_delete_skill)
        dialog.exec()
        self._skill_dialog = None

    def _on_skill_dialog_selected(self, name: str):
        detail = self.memory.get_skill_info(name)
        self._skill_dialog.set_skill_detail(detail)

    def _on_delete_skill(self, name: str):
        success = self.memory.delete_skill(name)
        self.logger.info("Skill 删除结果: name=%s success=%s", name, success)
        dialog = self._skill_dialog
        if dialog:
            dialog.set_skills(self.memory.list_skills())
            if dialog._skills:
                detail = self.memory.get_skill_info(dialog._skills[0]["name"])
                dialog.set_skill_detail(detail)
            else:
                dialog.set_skill_detail(None)

    def run(self):
        self.window.show()
