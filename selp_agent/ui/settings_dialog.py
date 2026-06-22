"""设置弹窗 — 通用配置"""

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from ..config import load_config_dict, save_config_dict
from .styles import MAIN_STYLE


class SettingsDialog(QDialog):
    """通用配置弹窗。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("settingsDialog")
        self.setStyleSheet(MAIN_STYLE)
        self.setWindowTitle("设置")
        self.setFixedSize(480, 240)

        icon_path = os.path.join(os.path.dirname(__file__), "resources", "icon.png")
        if os.path.isfile(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        layout = QVBoxLayout(self)

        hint = QLabel("模型配置请通过菜单「工具 → 模型」进行管理。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        cfg = load_config_dict()

        self._max_turns = QSpinBox()
        self._max_turns.setRange(1, 100)
        self._max_turns.setValue(cfg.get("agent", {}).get("max_turns", 50))
        form.addRow("最大对话轮数:", self._max_turns)

        layout.addLayout(form)
        layout.addSpacing(12)

        btn_layout = QHBoxLayout()
        save_btn = QPushButton("保存")
        save_btn.setObjectName("sendBtn")
        save_btn.clicked.connect(self._save)
        btn_layout.addStretch()
        btn_layout.addWidget(save_btn)
        layout.addLayout(btn_layout)

    def _save(self):
        cfg = load_config_dict()
        cfg.setdefault("agent", {})
        cfg["agent"]["max_turns"] = self._max_turns.value()
        save_config_dict(cfg)
        self.accept()
