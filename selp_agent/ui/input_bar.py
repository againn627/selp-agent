"""输入栏 — 输入框 + 发送/停止按钮（内嵌圆角容器风格）。"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QTextEdit, QPushButton, QWidget


class InputBar(QWidget):
    send_clicked = Signal(str)
    stop_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("inputFrame")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(0)

        # 圆角输入框容器（内部放 QTextEdit + 圆形按钮）
        self._box = QWidget()
        self._box.setObjectName("inputBox")
        box_layout = QHBoxLayout(self._box)
        box_layout.setContentsMargins(8, 6, 8, 6)
        box_layout.setSpacing(6)

        self._input = QTextEdit()
        self._input.setObjectName("inputField")
        self._input.setPlaceholderText("输入你的问题...")
        self._input.setAcceptRichText(False)
        self._input.setLineWrapMode(QTextEdit.WidgetWidth)
        self._input.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._input.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._input.installEventFilter(self)

        self._min_height = 36
        self._max_height = 120
        self._input.setFixedHeight(self._min_height)
        self._input.textChanged.connect(self._schedule_adjust_height)

        self._btn = QPushButton("➤")
        self._btn.setObjectName("sendBtn")
        self._btn.setFixedSize(28, 28)
        self._btn.setCursor(Qt.PointingHandCursor)
        self._btn.clicked.connect(self._on_button_click)

        box_layout.addWidget(self._input, 1)
        box_layout.addWidget(self._btn, alignment=Qt.AlignVCenter)

        layout.addWidget(self._box, 1)

        # loading 动画
        self._loading = False
        self._loading_timer = QTimer()
        self._loading_timer.timeout.connect(self._tick_loading)

        # 防抖定时器：延迟一帧统一调整高度
        self._adjust_timer = QTimer()
        self._adjust_timer.setSingleShot(True)
        self._adjust_timer.timeout.connect(self._do_adjust_height)

        # 初始高度校正
        self._do_adjust_height()

    def eventFilter(self, obj, event):
        if obj == self._input and event.type() == event.Type.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                if event.modifiers() == Qt.ShiftModifier:
                    return False  # Shift+Enter 换行
                self._on_send()
                return True  # 拦截普通回车，不插入换行
        return super().eventFilter(obj, event)

    def _schedule_adjust_height(self):
        self._adjust_timer.start(0)

    def _do_adjust_height(self):
        doc = self._input.document()
        doc.setTextWidth(self._input.viewport().width())
        margins = self._input.contentsMargins()
        h = int(doc.size().height()) + margins.top() + margins.bottom() + 6
        h = max(self._min_height, min(h, self._max_height))
        if self._input.height() != h:
            self._input.setFixedHeight(h)
            self._input.setVerticalScrollBarPolicy(
                Qt.ScrollBarAsNeeded if h >= self._max_height else Qt.ScrollBarAlwaysOff
            )

    def _on_send(self):
        text = self._input.toPlainText().strip()
        if text and not self._loading:
            self.send_clicked.emit(text)
            self._input.setPlainText("")
            self._schedule_adjust_height()

    def _on_button_click(self):
        if self._loading:
            self.stop_clicked.emit()
            return
        self._on_send()

    def set_loading(self, loading: bool):
        self._loading = loading
        if loading:
            self._btn.setText("◼")
            self._btn.setEnabled(True)
            self._input.setEnabled(False)
            self._loading_timer.start(400)
        else:
            self._loading_timer.stop()
            self._btn.setText("➤")
            self._btn.setEnabled(True)
            self._input.setEnabled(True)
            self._input.setFocus()

    def _tick_loading(self):
        self._btn.setText("◼")

    def set_enabled(self, enabled: bool):
        if not self._loading:
            self._input.setEnabled(enabled)
            self._btn.setEnabled(enabled)
        if enabled:
            self._input.setFocus()

    def set_input_text(self, text: str):
        """设置输入框文本并触发高度自适应。"""
        self._input.setPlainText(text)
        self._schedule_adjust_height()
