"""模型新增/编辑弹窗"""

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QDoubleSpinBox,
    QVBoxLayout,
)

from ..config import generate_model_id
from .styles import MAIN_STYLE


class ModelDialog(QDialog):
    """新增或编辑模型配置的弹窗。"""

    def __init__(self, parent=None, model_data: dict | None = None):
        super().__init__(parent)
        self.setObjectName("modelDialog")
        self.setStyleSheet(MAIN_STYLE)
        self._data = model_data or {}
        self._is_edit = bool(model_data)

        self.setWindowTitle("编辑模型" if self._is_edit else "新增模型")
        self.setFixedSize(480, 300)

        icon_path = os.path.join(os.path.dirname(__file__), "resources", "icon.png")
        if os.path.isfile(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 16, 20, 16)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignRight)

        self._base_url = QLineEdit()
        self._base_url.setText(self._data.get("base_url", "https://api.deepseek.com"))
        form.addRow("Base URL:", self._base_url)

        self._model = QLineEdit()
        self._model.setText(self._data.get("model", ""))
        self._model.setPlaceholderText("例如：deepseek-v4-pro")
        form.addRow("Model ID:", self._model)

        self._api_key = QLineEdit()
        self._api_key.setText(self._data.get("api_key", ""))
        self._api_key.setEchoMode(QLineEdit.Password)
        form.addRow("API Key:", self._api_key)

        self._temperature = QDoubleSpinBox()
        self._temperature.setRange(0.0, 2.0)
        self._temperature.setSingleStep(0.1)
        self._temperature.setDecimals(1)
        self._temperature.setValue(self._data.get("temperature", 0.7))
        form.addRow("Temperature:", self._temperature)

        self._max_tokens = QSpinBox()
        self._max_tokens.setRange(1, 65536)
        self._max_tokens.setSingleStep(1024)
        self._max_tokens.setValue(self._data.get("max_tokens", 4096))
        form.addRow("Max Tokens:", self._max_tokens)

        layout.addLayout(form)
        layout.addStretch()

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        save_btn = QPushButton("保存")
        save_btn.setObjectName("sendBtn")
        save_btn.clicked.connect(self._save)
        btn_layout.addWidget(save_btn)

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)

        layout.addLayout(btn_layout)

    def _save(self):
        model = self._model.text().strip()
        if not model:
            QMessageBox.warning(self, "提示", "Model ID 不能为空")
            return

        self._result = {
            "id": self._data.get("id") or generate_model_id(),
            "model": model,
            "api_key": self._api_key.text().strip(),
            "base_url": self._base_url.text().strip(),
            "temperature": self._temperature.value(),
            "max_tokens": self._max_tokens.value(),
        }
        self.accept()

    def get_data(self) -> dict:
        return getattr(self, "_result", {})
