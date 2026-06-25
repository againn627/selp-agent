"""项目弹窗 — 新建或编辑项目。"""

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    PROJECT_TYPES,
    _hash_path,
    load_project_config,
    save_project_config,
)
from .styles import MAIN_STYLE


class ProjectDialog(QDialog):
    """新建/编辑项目弹窗。

    - 新建：project_created 由调用方设置为 Signal，保存后 emit。
    - 编辑：传入 hash_id，保存后直接更新配置，不 emit 信号。
    """

    project_created = None

    def __init__(self, parent=None, hash_id: str | None = None):
        super().__init__(parent)
        self._hash_id = hash_id
        self._edit_mode = hash_id is not None

        self.setObjectName("settingsDialog")
        self.setStyleSheet(MAIN_STYLE)
        self.setWindowTitle("编辑项目" if self._edit_mode else "新建项目")
        self.setFixedSize(460, 380)

        icon_path = os.path.join(os.path.dirname(__file__), "resources", "icon.png")
        if os.path.isfile(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        layout = QVBoxLayout(self)

        hint_text = (
            "修改项目规范后点击保存即可更新。"
            if self._edit_mode
            else "选择项目目录并填写项目规范（可选），保存后将自动切换到此项目。"
        )
        hint = QLabel(hint_text)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()

        # 项目路径
        path_layout = QHBoxLayout()
        self._project_path = QLineEdit()
        self._project_path.setReadOnly(True)
        self._project_path.setContextMenuPolicy(Qt.NoContextMenu)
        path_layout.addWidget(self._project_path, 1)

        if self._edit_mode:
            # 编辑模式：路径不可改，隐藏选择按钮
            cfg = load_project_config(hash_id)
            self._project_path.setText(cfg.get("path", ""))
        else:
            pick_btn = QPushButton("选择...")
            pick_btn.clicked.connect(self._pick_path)
            path_layout.addWidget(pick_btn)

        form.addRow("项目路径：", path_layout)

        # 项目类型
        self._type_combo = QComboBox()
        self._type_combo.addItem("通用", "common")
        self._type_combo.addItem("写作", "writing")
        if self._edit_mode:
            current_type = cfg.get("type", "common")
            idx = self._type_combo.findData(current_type)
            if idx >= 0:
                self._type_combo.setCurrentIndex(idx)
        form.addRow("项目类型：", self._type_combo)

        layout.addLayout(form)

        # 项目规范
        layout.addSpacing(8)
        layout.addWidget(QLabel("项目规范："))
        self._prompt = QTextEdit()
        self._prompt.setPlaceholderText("描述项目结构、编码规范、常用命令等...")
        self._prompt.setMaximumHeight(120)
        self._prompt.setContextMenuPolicy(Qt.NoContextMenu)
        layout.addWidget(self._prompt)

        if self._edit_mode:
            self._prompt.setPlainText(cfg.get("prompt", ""))

        layout.addSpacing(12)

        btn_layout = QHBoxLayout()
        save_btn = QPushButton("保存" if self._edit_mode else "创建")
        save_btn.setObjectName("sendBtn")
        save_btn.clicked.connect(self._save)
        btn_layout.addStretch()
        btn_layout.addWidget(save_btn)
        layout.addLayout(btn_layout)

    def _pick_path(self):
        path = QFileDialog.getExistingDirectory(self, "选择项目目录")
        if path:
            self._project_path.setText(path)

    def _save(self):
        project_path = self._project_path.text().strip()
        if not project_path:
            QMessageBox.warning(self, "提示", "项目路径不能为空。")
            return

        hash_id = self._hash_id if self._edit_mode else _hash_path(project_path)
        cfg = {
            "path": project_path,
            "type": self._type_combo.currentData(),
            "prompt": self._prompt.toPlainText().strip(),
        }
        save_project_config(hash_id, cfg)

        if not self._edit_mode and self.project_created is not None:
            self.project_created.emit(hash_id)

        self.accept()
