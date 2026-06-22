"""会话侧边栏：最近会话列表 + 新建会话 + Skill 管理入口。"""

import time
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def _format_time(ts: float) -> str:
    if not ts:
        return ""
    now = time.time()
    diff = now - ts
    if diff < 60:
        return "刚刚"
    if diff < 3600:
        return f"{int(diff // 60)}分钟前"
    if diff < 86400:
        return f"{int(diff // 3600)}小时前"
    return f"{int(diff // 86400)}天前"


def _truncate_title(title: str, max_len: int = 10) -> str:
    """标题截断，超过 max_len 个字符时尾部显示 ..."""
    if len(title) <= max_len:
        return title
    return title[:max_len] + "..."


class SessionSidebar(QWidget):
    session_selected = Signal(str)
    new_session_requested = Signal()
    session_delete_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sessionSidebar")
        self.setFixedWidth(200)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 12, 8, 8)
        layout.setSpacing(10)

        # 新建会话按钮
        self._new_btn = QPushButton("+ 新会话")
        self._new_btn.setObjectName("newSessionBtn")
        self._new_btn.clicked.connect(self.new_session_requested.emit)
        layout.addWidget(self._new_btn)

        # 会话列表
        self._list = QListWidget()
        self._list.setObjectName("sessionList")
        self._list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self._list, 1)

        self._session_ids: list[str] = []
        self._current_session_id: str | None = None

    def set_sessions(self, sessions: list[dict]):
        self._list.clear()
        self._session_ids = []
        for s in sessions:
            sid = s["id"]
            title = s.get("title") or "未命名会话"
            updated = s.get("updated_at", 0)
            time_str = _format_time(updated)

            item = QListWidgetItem()
            widget = QWidget()
            hbox = QHBoxLayout(widget)
            hbox.setContentsMargins(6, 4, 2, 4)
            hbox.setSpacing(4)

            # 左侧：标题 + 时间
            vbox = QVBoxLayout()
            vbox.setSpacing(2)
            vbox.setContentsMargins(0, 0, 0, 0)

            title_lbl = QLabel(_truncate_title(title))
            title_lbl.setObjectName("sessionTitle")
            vbox.addWidget(title_lbl)

            if time_str:
                time_lbl = QLabel(time_str)
                time_lbl.setObjectName("sessionTime")
                vbox.addWidget(time_lbl)

            hbox.addLayout(vbox, 1)

            # 右侧：删除按钮
            del_btn = QPushButton("×")
            del_btn.setObjectName("sessionDeleteBtn")
            del_btn.setFixedSize(20, 20)
            del_btn.setFlat(True)
            del_btn.clicked.connect(lambda _=False, id=sid: self.session_delete_requested.emit(id))
            hbox.addWidget(del_btn, alignment=Qt.AlignTop)

            item.setSizeHint(widget.sizeHint())
            self._list.addItem(item)
            self._list.setItemWidget(item, widget)
            self._session_ids.append(sid)

        self._select_current()

    def set_current_session(self, session_id: str):
        self._current_session_id = session_id
        self._select_current()

    def _select_current(self):
        for i, sid in enumerate(self._session_ids):
            item = self._list.item(i)
            if sid == self._current_session_id:
                item.setSelected(True)
                self._list.scrollToItem(item)
            else:
                item.setSelected(False)

    def _on_item_clicked(self, item: QListWidgetItem):
        idx = self._list.row(item)
        if 0 <= idx < len(self._session_ids):
            sid = self._session_ids[idx]
            if sid != self._current_session_id:
                self.session_selected.emit(sid)
