"""主窗口"""

import os

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from .chat_panel import ChatPanel
from .input_bar import InputBar
from .session_sidebar import SessionSidebar
from .project_dialog import ProjectDialog
from .settings_dialog import SettingsDialog
from .styles import MAIN_STYLE

APP_TITLE = "Selp Agent"


class MainWindow(QMainWindow):
    skill_manager_triggered = Signal()
    settings_changed = Signal()
    project_switched = Signal(str)  # hash_id or ""
    project_edit_requested = Signal(str)  # hash_id
    project_delete_requested = Signal(str)  # hash_id

    # 模型相关信号
    model_switch_requested = Signal(str)  # model_id
    model_edit_requested = Signal(str)    # model_id
    model_delete_requested = Signal(str)  # model_id
    model_add_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)

        # 设置窗口图标
        icon_path = os.path.join(os.path.dirname(__file__), "resources", "icon.png")
        if os.path.isfile(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self.resize(1020, 620)
        self.setMinimumSize(680, 400)
        self.setStyleSheet(MAIN_STYLE)

        # 中心组件
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 左侧边栏
        self.session_sidebar = SessionSidebar()
        main_layout.addWidget(self.session_sidebar)

        # 右侧：聊天区 + 输入区 + 状态栏
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # 聊天区
        self.chat_panel = ChatPanel()
        right_layout.addWidget(self.chat_panel, 1)

        # 输入区
        self.input_bar = InputBar()
        right_layout.addWidget(self.input_bar)

        # 状态栏
        self._status = QLabel("就绪")
        self._status.setObjectName("statusBar")
        right_layout.addWidget(self._status)

        main_layout.addWidget(right, 1)

        # 菜单栏
        self._setup_menu()

        # 启动后自动聚焦输入框
        QTimer.singleShot(100, self.input_bar.setFocus)

    def _setup_menu(self):
        menubar = self.menuBar()
        menubar.setStyleSheet("QMenuBar { background-color: #181825; color: #cdd6f4; border-bottom: 1px solid #313244; }")

        # 工具菜单（放在第一位）
        tools_menu = menubar.addMenu("工具")

        # 模型子菜单
        self._model_menu = QMenu("模型", self)
        self._update_model_menu()
        tools_menu.addMenu(self._model_menu)

        tools_menu.addSeparator()

        skill_action = QAction("Skill 管理", self)
        skill_action.triggered.connect(self.skill_manager_triggered.emit)
        tools_menu.addAction(skill_action)

        tools_menu.addSeparator()

        settings_action = QAction("设置...", self)
        settings_action.triggered.connect(self._open_settings)
        tools_menu.addAction(settings_action)

        # 项目菜单
        self._project_menu = menubar.addMenu("项目")
        self._update_project_menu()

    def refresh_model_menu(self):
        self._update_model_menu()

    def _update_model_menu(self):
        from ..config import get_models, get_active_model

        self._model_menu.clear()

        # 新增模型
        add_action = QAction("新增模型...", self)
        add_action.triggered.connect(self.model_add_requested.emit)
        self._model_menu.addAction(add_action)
        self._model_menu.addSeparator()

        models = get_models()
        active_model = get_active_model()
        active_id = active_model.get("id") if active_model else ""

        if not models:
            empty_action = QAction("（暂无模型）", self)
            empty_action.setEnabled(False)
            self._model_menu.addAction(empty_action)
            return

        for m in models:
            model_id = m.get("id", "")
            model_name = m.get("model", "未命名")

            sub = QMenu(model_name, self)

            switch_action = QAction("使用此模型", self)
            switch_action.triggered.connect(lambda _=None, mid=model_id: self.model_switch_requested.emit(mid))
            if model_id == active_id:
                switch_action.setEnabled(False)
                # 让当前模型的菜单名加粗（通过设置图标或文本前缀）
                sub.setTitle(f"● {model_name}")
            sub.addAction(switch_action)

            edit_action = QAction("编辑模型...", self)
            edit_action.triggered.connect(lambda _=None, mid=model_id: self.model_edit_requested.emit(mid))
            sub.addAction(edit_action)

            delete_action = QAction("删除模型", self)
            delete_action.triggered.connect(lambda _=None, mid=model_id: self.model_delete_requested.emit(mid))
            sub.addAction(delete_action)

            self._model_menu.addMenu(sub)

    def refresh_project_menu(self):
        self._update_project_menu()

    def _update_project_menu(self):
        from ..config import get_current_project_hash, list_projects

        self._project_menu.clear()

        # 新建项目
        new_action = QAction("新建项目...", self)
        new_action.triggered.connect(self._open_settings_new_project)
        self._project_menu.addAction(new_action)
        self._project_menu.addSeparator()

        workspace_action = QAction("默认工作区", self)
        workspace_action.triggered.connect(lambda: self.project_switched.emit(""))
        workspace_action.setCheckable(True)
        self._project_menu.addAction(workspace_action)

        current_hash = get_current_project_hash()
        if not current_hash:
            workspace_action.setChecked(True)

        projects = list_projects()
        if projects:
            self._project_menu.addSeparator()
        for proj in projects:
            # 每个项目一个子菜单：切换 / 编辑 / 删除
            sub = QMenu(proj["path"], self)

            switch_action = QAction("切换到此项目", self)
            switch_action.triggered.connect(lambda _=None, h=proj["hash_id"]: self.project_switched.emit(h))
            if proj["hash_id"] == current_hash:
                switch_action.setEnabled(False)
            sub.addAction(switch_action)

            edit_action = QAction("编辑项目规范", self)
            edit_action.triggered.connect(lambda _=None, h=proj["hash_id"]: self.project_edit_requested.emit(h))
            sub.addAction(edit_action)

            delete_action = QAction("删除项目", self)
            delete_action.triggered.connect(lambda _=None, h=proj["hash_id"]: self.project_delete_requested.emit(h))
            sub.addAction(delete_action)

            self._project_menu.addMenu(sub)

    def _open_settings(self):
        dlg = SettingsDialog(self)
        if dlg.exec() == QDialog.Accepted:
            self.settings_changed.emit()

    def _open_settings_new_project(self):
        dlg = ProjectDialog(self)
        dlg.project_created = self.project_switched
        dlg.exec()

    def set_status(self, text: str):
        self._status.setText(text)

    def set_loading(self, loading: bool):
        self.input_bar.set_loading(loading)
        if loading:
            self.set_status("思考中...")
        else:
            self.set_status("就绪")
