"""聊天消息列表，支持折叠和动画。"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)


ROLE_LABELS = {
    "user": "用户",
    "assistant": "助手",
    "tool": "工具",
    "tool_result": "工具结果",
    "thinking": "思考",
}


class CompactThinkingWidget(QFrame):
    """紧凑的思考指示器，可折叠，整行可点击。"""

    _spinner_chars = ["◐", "◓", "◑", "◒"]

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text
        self._folded = True
        self._setup_ui()

    def _setup_ui(self):
        self.setFrameShape(QFrame.NoFrame)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(2)

        # 可点击标题行
        self._header = QWidget()
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)

        self._arrow = QLabel("▶")
        self._arrow.setStyleSheet("color: #f9e2af; font-size: 10px;")
        header_layout.addWidget(self._arrow)

        self._title = QLabel("思考中...")
        self._title.setStyleSheet("color: #f9e2af; font-size: 11px;")
        header_layout.addWidget(self._title)

        self._spinner = QLabel(self._spinner_chars[0])
        self._spinner.setStyleSheet("color: #f9e2af; font-size: 11px;")
        header_layout.addWidget(self._spinner)

        header_layout.addStretch()

        self._header.setCursor(Qt.PointingHandCursor)
        self._header.mousePressEvent = lambda e: self._toggle()
        layout.addWidget(self._header)

        # 内容区
        self._content = QTextEdit()
        self._content.setReadOnly(True)
        self._content.setPlainText(self._text)
        self._content.setFrameShape(QFrame.NoFrame)
        self._content.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content.setStyleSheet(
            "QTextEdit { background-color: transparent; color: #a6adc8; font-size: 11px; border: none; }"
        )
        self._content.setVisible(False)
        layout.addWidget(self._content)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._spin)
        self._timer.start(200)
        self._spin_idx = 0

    def _spin(self):
        self._spin_idx = (self._spin_idx + 1) % len(self._spinner_chars)
        self._spinner.setText(self._spinner_chars[self._spin_idx])

    def _adjust_height(self):
        doc = self._content.document()
        vw = self._content.viewport().width()
        if vw <= 0:
            vw = self._content.width() or 600
        doc.setTextWidth(vw)
        height = int(doc.size().height()) + 6
        max_h = 400
        if height > max_h:
            self._content.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self._content.setMinimumHeight(max_h)
            self._content.setMaximumHeight(max_h)
        else:
            self._content.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self._content.setMinimumHeight(height)
            self._content.setMaximumHeight(height)

    def stop_spinner(self):
        self._timer.stop()
        self._spinner.setText("")
        self._title.setText("思考完成")
        self._adjust_height()

    def _toggle(self):
        self._folded = not self._folded
        self._content.setVisible(not self._folded)
        self._arrow.setText("▼" if not self._folded else "▶")
        if not self._folded:
            self._adjust_height()

    def _save_scroll_state(self):
        scrollbar = self._content.verticalScrollBar()
        return scrollbar.value(), scrollbar.maximum()

    def _restore_scroll_state(self, old_value, old_max):
        scrollbar = self._content.verticalScrollBar()
        new_max = scrollbar.maximum()
        if old_max > 0 and new_max > 0:
            if old_value >= old_max - 5:
                scrollbar.setValue(new_max)
            else:
                ratio = old_value / old_max
                scrollbar.setValue(int(ratio * new_max))
        else:
            scrollbar.setValue(new_max)

    def append_text(self, text):
        old_value, old_max = self._save_scroll_state()
        self._text += text
        self._content.setPlainText(self._text)
        self._adjust_height()
        self._restore_scroll_state(old_value, old_max)

    def set_text(self, text):
        old_value, old_max = self._save_scroll_state()
        self._text = text
        self._content.setPlainText(self._text)
        self._adjust_height()
        self._restore_scroll_state(old_value, old_max)


class ToolWidget(QFrame):
    """工具调用消息，可折叠，调用和结果合并显示。"""

    _MAX_TITLE_LEN = 80

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = text
        self._result_text = ""
        self._folded = True
        self._has_result = False
        self._setup_ui()

    def _setup_ui(self):
        self.setFrameShape(QFrame.StyledPanel)
        self.setStyleSheet(
            "ToolWidget { background-color: #181825; border: 1px solid #313244; border-radius: 8px; }"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)

        # 可点击标题行
        self._header = QWidget()
        self._header.setCursor(Qt.PointingHandCursor)
        self._header.mousePressEvent = lambda e: self._toggle()
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        icon = QLabel("🔧")
        icon.setStyleSheet("font-size: 12px;")
        header_layout.addWidget(icon)

        title_text = self._text[:self._MAX_TITLE_LEN]
        if len(self._text) > self._MAX_TITLE_LEN:
            title_text += "..."
        self._title = QLabel(title_text)
        self._title.setStyleSheet("color: #a6e3a1; font-size: 12px; font-weight: bold;")
        header_layout.addWidget(self._title)

        self._loading = QLabel("⏳")
        self._loading.setStyleSheet("font-size: 12px;")
        self._loading.setVisible(False)
        header_layout.addWidget(self._loading)

        header_layout.addStretch()

        layout.addWidget(self._header)

        self._body = QTextEdit()
        self._body.setReadOnly(True)
        self._body.setFrameShape(QFrame.NoFrame)
        self._body.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._body.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._body.setStyleSheet(
            "QTextEdit { background-color: transparent; color: #cdd6f4; font-size: 12px; border: none; }"
        )
        self._body.setVisible(False)
        layout.addWidget(self._body)

        self._update_body()

    def _update_body(self):
        parts = [self._text]
        if self._has_result:
            parts.append("─" * 30)
            parts.append("结果：")
            parts.append(self._result_text)
        self._body.setPlainText("\n\n".join(parts))
        self._adjust_body_height()

    def _adjust_body_height(self):
        doc = self._body.document()
        vw = self._body.viewport().width()
        if vw <= 0:
            vw = self._body.width() or 600
        doc.setTextWidth(vw)
        height = int(doc.size().height()) + 10
        # 内容多时限制最大高度，超出启用滚动条
        max_h = 500
        if height > max_h:
            self._body.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self._body.setMinimumHeight(max_h)
            self._body.setMaximumHeight(max_h)
        else:
            self._body.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self._body.setMinimumHeight(height)
            self._body.setMaximumHeight(height)

    def _toggle(self):
        self._folded = not self._folded
        self._body.setVisible(not self._folded)
        if not self._folded:
            self._adjust_body_height()

    def set_text(self, text):
        self._text = text
        title_text = text[:self._MAX_TITLE_LEN]
        if len(text) > self._MAX_TITLE_LEN:
            title_text += "..."
        self._title.setText(title_text)
        self._update_body()

    def add_result(self, text):
        self._result_text = text
        self._has_result = True
        self._update_body()
        if not self._folded:
            self._adjust_body_height()

    def set_loading(self, loading: bool):
        self._loading.setVisible(loading)


class PlainMessageWidget(QFrame):
    """用户 / 助手消息。"""

    rollback_clicked = Signal(int)  # message_id

    ROLE_COLORS = {"user": "#f5c2e7", "assistant": "#cdd6f4"}

    def __init__(self, role, text="", message_id=0, parent=None):
        super().__init__(parent)
        self._role = role
        self._text = text
        self._message_id = message_id
        self._setup_ui()

    def _setup_ui(self):
        self.setFrameShape(QFrame.NoFrame)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 3, 10, 3)
        layout.setSpacing(2)

        role_name = ROLE_LABELS.get(self._role, self._role)
        color = self.ROLE_COLORS.get(self._role, "#cdd6f4")

        # 标题行：角色名 | 弹性 | 回滚按钮（用户消息专属，放在最右）
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)

        header = QLabel(role_name)
        header.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: bold;")
        header_layout.addWidget(header)

        header_layout.addStretch()

        if self._role == "user" and self._message_id:
            self._rollback_btn = QPushButton("回滚到此")
            self._rollback_btn.setFixedHeight(18)
            self._rollback_btn.setCursor(Qt.PointingHandCursor)
            self._rollback_btn.setStyleSheet(
                "QPushButton { color: #f38ba8; font-size: 10px; border: 1px solid #f38ba8; border-radius: 6px; padding: 0 6px; background: transparent; }"
                "QPushButton:hover { background: #f38ba8; color: #1e1e2e; }"
            )
            self._rollback_btn.clicked.connect(lambda: self.rollback_clicked.emit(self._message_id))
            header_layout.addWidget(self._rollback_btn)

        layout.addLayout(header_layout)

        self._content = QTextEdit()
        self._content.setReadOnly(True)
        self._content.setFrameShape(QFrame.NoFrame)
        self._content.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self._content.setStyleSheet(
            "QTextEdit { color: #cdd6f4; font-size: 13px; background-color: transparent; border: none; }"
            "QTextEdit a { color: #89b4fa; }"
            "QTextEdit code { background-color: #313244; color: #f38ba8; padding: 1px 4px; border-radius: 3px; }"
            "QTextEdit pre { background-color: #1e1e2e; padding: 8px; border-radius: 6px; }"
        )
        self._content.setMarkdown(self._text)
        layout.addWidget(self._content)
        self._adjust_height()

    def _adjust_height(self):
        doc = self._content.document()
        vw = self._content.viewport().width()
        if vw <= 0:
            vw = self._content.width() or 600
        doc.setTextWidth(vw)
        height = int(doc.size().height()) + 10
        self._content.setMinimumHeight(height)
        self._content.setMaximumHeight(height)

    def append_text(self, text):
        self._text += text
        self._content.setMarkdown(self._text)
        self._adjust_height()

    def set_text(self, text):
        self._text = text
        self._content.setMarkdown(self._text)
        self._adjust_height()





class ChatPanel(QScrollArea):
    """聊天消息列表，支持折叠和动画。"""

    rollback_clicked = Signal(int)  # 用户消息回滚：message_id

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("chatArea")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self._container = QWidget()
        self._container.setObjectName("chatContainer")
        self._layout = QVBoxLayout(self._container)
        self._layout.setAlignment(Qt.AlignTop)
        self._layout.setSpacing(3)
        self._layout.addStretch()

        self.setWidget(self._container)

        self._messages: dict[int, QWidget] = {}
        self._msg_index = 0
        self._last_tool_idx: int | None = None
        self._at_bottom = True

        scrollbar = self.verticalScrollBar()
        scrollbar.valueChanged.connect(self._on_scroll_changed)

    def add_bubble(self, role: str, text: str = "", message_id: int = 0) -> int:
        idx = self._msg_index
        self._msg_index += 1

        if role == "tool_result" and self._last_tool_idx is not None:
            parent = self._messages.get(self._last_tool_idx)
            if isinstance(parent, ToolWidget):
                parent.add_result(text)
                return idx

        if role == "thinking":
            widget = CompactThinkingWidget(text)
        elif role == "tool":
            widget = ToolWidget(text)
            self._last_tool_idx = idx
        else:
            widget = PlainMessageWidget(role, text, message_id=message_id)
            if role == "user" and message_id:
                widget.rollback_clicked.connect(self.rollback_clicked.emit)

        self._messages[idx] = widget
        self._layout.insertWidget(self._layout.count() - 1, widget)
        self._smart_scroll()
        return idx

    def append_bubble_text(self, idx: int, text: str):
        widget = self._messages.get(idx)
        if hasattr(widget, "append_text"):
            widget.append_text(text)
        self._smart_scroll()

    def replace_bubble_text(self, idx: int, text: str):
        widget = self._messages.get(idx)
        if hasattr(widget, "set_text"):
            widget.set_text(text)

    def set_tool_loading(self, idx: int, loading: bool):
        widget = self._messages.get(idx)
        if isinstance(widget, ToolWidget):
            widget.set_loading(loading)

    def stop_thinking(self, idx: int):
        widget = self._messages.get(idx)
        if isinstance(widget, CompactThinkingWidget):
            widget.stop_spinner()

    def clear(self):
        for widget in self._messages.values():
            widget.deleteLater()
        self._messages.clear()
        self._msg_index = 0
        self._last_tool_idx = None
        self._at_bottom = True

    def scroll_to_bottom(self):
        """强制滚动到最新消息尾部（延迟一帧确保布局完成）。"""
        QTimer.singleShot(0, self._do_scroll_to_bottom)

    def _do_scroll_to_bottom(self):
        scrollbar = self.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
        self._at_bottom = True

    def _smart_scroll(self):
        if self._at_bottom:
            scrollbar = self.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())

    def _on_scroll_changed(self, value: int):
        scrollbar = self.verticalScrollBar()
        self._at_bottom = value >= scrollbar.maximum() - 20
