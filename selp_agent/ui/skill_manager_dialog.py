"""Skill 管理弹窗：查看、删除 Skill。"""

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTabBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class SkillManagerDialog(QDialog):
    skill_selected = Signal(str)
    delete_skill_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Skill 管理")
        self.resize(900, 600)
        self.setObjectName("skillManagerDialog")

        self._skills: list[dict[str, str]] = []
        self._current_skill: dict[str, any] | None = None

        # 主布局：左侧列表 + 右侧详情
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # ---- 左侧 Skill 列表 ----
        left = QWidget()
        left.setObjectName("skillSidebar")
        left.setFixedWidth(220)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 12, 8, 8)
        left_layout.setSpacing(10)

        self._skill_list = QListWidget()
        self._skill_list.setObjectName("skillList")
        self._skill_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._skill_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._skill_list.itemClicked.connect(self._on_skill_selected)
        left_layout.addWidget(self._skill_list)

        self._skill_names: list[str] = []
        self._current_skill_name: str | None = None

        main_layout.addWidget(left)

        # ---- 右侧详情区 ----
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(16, 16, 16, 16)
        right_layout.setSpacing(12)

        # 信息卡（名称 + 描述）
        self._name_edit = QLineEdit()
        self._name_edit.setObjectName("skillNameEdit")
        self._name_edit.setReadOnly(True)
        right_layout.addWidget(self._name_edit)

        self._desc_edit = QLineEdit()
        self._desc_edit.setObjectName("skillDescEdit")
        self._desc_edit.setReadOnly(True)
        right_layout.addWidget(self._desc_edit)

        # 分割线
        line = QWidget()
        line.setFixedHeight(1)
        line.setStyleSheet("background-color: #313244;")
        right_layout.addWidget(line)

        # TabBar + StackedWidget
        self._tab_bar = QTabBar()
        self._tab_bar.setObjectName("skillTabBar")
        self._tab_bar.currentChanged.connect(self._on_tab_changed)
        right_layout.addWidget(self._tab_bar)

        self._stack = QStackedWidget()
        self._stack.setObjectName("skillStack")
        right_layout.addWidget(self._stack, 1)

        main_layout.addWidget(right, 1)

    # ---------- 数据加载 ----------

    def set_skills(self, skills: list[dict[str, str]]):
        self._skills = skills
        self._skill_list.clear()
        self._skill_names = []
        for s in skills:
            self._add_skill_item(s["name"])
        if skills:
            self._current_skill_name = skills[0]["name"]
            self._select_current()
            self._load_skill(0)

    def _add_skill_item(self, name: str):
        item = QListWidgetItem()
        item.setSizeHint(item.sizeHint().expandedTo(QSize(0, 36)))

        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(6, 4, 2, 4)
        row_layout.setSpacing(4)

        label = QLabel(name)
        label.setObjectName("skillTitle")
        label.setWordWrap(True)
        row_layout.addWidget(label, 1)

        del_btn = QPushButton("×")
        del_btn.setObjectName("skillDeleteBtn")
        del_btn.setFixedSize(20, 20)
        del_btn.setFlat(True)
        del_btn.setCursor(Qt.PointingHandCursor)
        del_btn.clicked.connect(lambda: self._on_delete_skill_item(name))
        row_layout.addWidget(del_btn, alignment=Qt.AlignTop)

        self._skill_list.addItem(item)
        self._skill_list.setItemWidget(item, row_widget)
        self._skill_names.append(name)

    def set_skill_detail(self, detail: dict[str, any] | None):
        self._current_skill = detail

        if not detail:
            self._name_edit.setText("-")
            self._desc_edit.setText("")
            self._clear_tabs()
            return

        self._name_edit.setText(detail.get("name", ""))
        self._desc_edit.setText(detail.get("description", ""))

        # 重建 tabs
        self._clear_tabs()

        readme = detail.get("readme", "")
        self._add_tab("README", readme)

        scripts = detail.get("scripts", {})
        for name, content in scripts.items():
            self._add_tab(name, content)

        if self._tab_bar.count() > 0:
            self._tab_bar.setCurrentIndex(0)

    def _add_tab(self, title: str, content: str):
        self._tab_bar.addTab(title)
        edit = QTextEdit()
        edit.setObjectName("skillFileEdit")
        edit.setPlainText(content)
        edit.setReadOnly(True)
        self._stack.addWidget(edit)

    def _clear_tabs(self):
        while self._tab_bar.count() > 0:
            self._tab_bar.removeTab(0)
        while self._stack.count() > 0:
            w = self._stack.widget(0)
            self._stack.removeWidget(w)
            w.deleteLater()

    # ---------- 事件处理 ----------

    def _on_skill_selected(self, item: QListWidgetItem):
        idx = self._skill_list.row(item)
        if 0 <= idx < len(self._skill_names):
            name = self._skill_names[idx]
            if name != self._current_skill_name:
                self._current_skill_name = name
                self._select_current()
                self._load_skill(idx)

    def _load_skill(self, idx: int):
        if 0 <= idx < len(self._skills):
            name = self._skills[idx]["name"]
            self.skill_selected.emit(name)

    def _select_current(self):
        for i, name in enumerate(self._skill_names):
            item = self._skill_list.item(i)
            item.setSelected(name == self._current_skill_name)

    def _on_tab_changed(self, index: int):
        self._stack.setCurrentIndex(index)

    def _on_delete_skill_item(self, name: str):
        ret = QMessageBox.question(
            self,
            "确认删除",
            f'确定要删除 Skill "{name}" 吗？此操作不可撤销。',
        )
        if ret == QMessageBox.Yes:
            self.delete_skill_requested.emit(name)
