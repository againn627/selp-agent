"""QSS 样式表 — Catppuccin Mocha 暗色主题"""

MAIN_STYLE = """
QMainWindow {
    background-color: #1e1e2e;
    color: #cdd6f4;
}

QWidget {
    font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 14px;
    background-color: #1e1e2e;
    color: #cdd6f4;
}

QMenuBar {
    background-color: #181825;
    color: #cdd6f4;
    border-bottom: 1px solid #313244;
    padding: 2px 4px;
}

QMenuBar::item:selected {
    background-color: #45475a;
    border-radius: 4px;
}

QMenu {
    background-color: #1e1e2e;
    color: #cdd6f4;
    border: 1px solid #45475a;
    border-radius: 6px;
    padding: 4px;
}

QMenu::item:selected {
    background-color: #45475a;
    border-radius: 4px;
}

QScrollArea#chatArea {
    border: none;
    background-color: #1e1e2e;
}

QScrollArea#chatArea > QWidget {
    background-color: #1e1e2e;
}

QScrollBar:vertical {
    background: #181825;
    width: 8px;
    border-radius: 4px;
}

QScrollBar::handle:vertical {
    background: #585b70;
    border-radius: 4px;
    min-height: 30px;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}

/* ---- 输入区 ---- */
#inputFrame {
    background-color: #181825;
    border-top: 1px solid #313244;
}

#inputBox {
    background-color: #313244;
    border: 1px solid #45475a;
    border-radius: 10px;
}

#inputField {
    background-color: transparent;
    color: #cdd6f4;
    border: none;
    padding: 2px 4px;
    font-size: 14px;
}

#inputField:focus {
    outline: none;
}

#inputField:disabled {
    color: #6c7086;
}

#sendBtn {
    background-color: #89b4fa;
    color: #1e1e2e;
    border: none;
    border-radius: 14px;
    font-weight: bold;
    font-size: 12px;
    min-width: 28px;
    min-height: 28px;
    max-width: 28px;
    max-height: 28px;
    text-align: center;
    padding: 0px;
}

#sendBtn:hover {
    background-color: #b4d0fb;
}

#sendBtn:pressed {
    background-color: #74a2f7;
}

#sendBtn:disabled {
    background-color: #585b70;
    color: #a6adc8;
}

/* ---- 状态栏 ---- */
#statusBar {
    background-color: #181825;
    border-top: 1px solid #313244;
    color: #6c7086;
    padding: 4px 12px;
    font-size: 12px;
}

/* ---- 侧边栏 ---- */
#sessionSidebar {
    background-color: #181825;
    border-right: 1px solid #313244;
}

#newSessionBtn {
    background-color: #313244;
    color: #cdd6f4;
    border: 1px solid #45475a;
    border-radius: 8px;
    padding: 8px;
    font-size: 13px;
    font-weight: bold;
}

#newSessionBtn:hover {
    background-color: #45475a;
}

#sessionList {
    background-color: #181825;
    border: none;
    outline: none;
}

#sessionList::item {
    border-bottom: 1px solid #252536;
    padding: 4px;
}

#sessionList::item:selected {
    background-color: #313244;
    border-left: 3px solid #89b4fa;
}

#sessionList::item:hover {
    background-color: #252536;
}

#sessionTitle {
    color: #cdd6f4;
    font-size: 13px;
    font-weight: bold;
    background-color: transparent;
}

#sessionTime {
    color: #6c7086;
    font-size: 11px;
    background-color: transparent;
}

#sessionDeleteBtn {
    color: #6c7086;
    background-color: transparent;
    border: none;
    font-size: 14px;
    font-weight: bold;
}

#sessionDeleteBtn:hover {
    color: #f38ba8;
    background-color: #252536;
    border-radius: 4px;
}

/* ---- Skill 管理弹窗 ---- */
#skillManagerDialog {
    background-color: #1e1e2e;
}

#skillSidebar {
    background-color: #181825;
    border-right: 1px solid #313244;
}

#skillList {
    background-color: #181825;
    border: none;
    outline: none;
}

#skillList::item {
    border-bottom: 1px solid #252536;
}

#skillList::item:selected {
    background-color: #313244;
    border-left: 3px solid #89b4fa;
}

#skillList::item:hover {
    background-color: #252536;
}

#skillDeleteBtn {
    color: #6c7086;
    background-color: transparent;
    border: none;
    font-size: 14px;
    font-weight: bold;
}

#skillDeleteBtn:hover {
    color: #f38ba8;
    background-color: rgba(243, 139, 168, 0.15);
    border-radius: 4px;
}

#skillTitle {
    color: #cdd6f4;
    font-size: 13px;
    font-weight: bold;
    background-color: transparent;
}

#skillDetailName {
    color: #cdd6f4;
    font-size: 15px;
    font-weight: bold;
    background-color: transparent;
}

#skillDetailDesc {
    color: #6c7086;
    font-size: 11px;
    background-color: transparent;
}

#skillTabBar {
    background-color: #1e1e2e;
    border-bottom: 1px solid #313244;
}

#skillTabBar::tab {
    color: #6c7086;
    font-size: 12px;
    padding: 6px 14px;
    border-bottom: 2px solid transparent;
}

#skillTabBar::tab:selected {
    color: #cdd6f4;
    border-bottom: 2px solid #89b4fa;
}

#skillFileEdit {
    background-color: #181825;
    color: #cdd6f4;
    border: 1px solid #313244;
    border-radius: 6px;
    font-family: "Consolas", "Courier New", monospace;
    font-size: 13px;
    padding: 8px;
}

#skillManagerDialog QPushButton {
    text-align: center;
}

#skillNameEdit {
    color: #cdd6f4;
    font-size: 15px;
    font-weight: bold;
    background-color: transparent;
    border: none;
    padding: 2px 0;
}

#skillNameEdit:!read-only {
    background-color: #181825;
    border: 1px solid #45475a;
    border-radius: 4px;
    padding: 2px 6px;
}

#skillDescEdit {
    color: #6c7086;
    font-size: 11px;
    background-color: transparent;
    border: none;
    padding: 2px 0;
}

#skillDescEdit:!read-only {
    color: #cdd6f4;
    background-color: #181825;
    border: 1px solid #45475a;
    border-radius: 4px;
    padding: 2px 6px;
}

/* ---- 设置弹窗 ---- */
#settingsDialog {
    background-color: #1e1e2e;
}

#settingsDialog QLabel {
    color: #cdd6f4;
    background-color: transparent;
}

#settingsDialog QLineEdit {
    background-color: #313244;
    color: #cdd6f4;
    border: 1px solid #45475a;
    border-radius: 6px;
    padding: 6px 10px;
}

#settingsDialog QComboBox {
    background-color: #313244;
    color: #cdd6f4;
    border: 1px solid #45475a;
    border-radius: 6px;
    padding: 6px 10px;
}

#newProjectBtn {
    background-color: #45475a;
    color: #cdd6f4;
    border: 1px solid #585b70;
    border-radius: 6px;
    padding: 6px 14px;
    font-size: 13px;
}

#newProjectBtn:hover {
    background-color: #585b70;
}

#deleteProjectBtn {
    background-color: transparent;
    color: #f38ba8;
    border: 1px solid #f38ba8;
    border-radius: 6px;
    padding: 6px 14px;
    font-size: 13px;
}

#deleteProjectBtn:hover {
    background-color: rgba(243, 139, 168, 0.15);
}

#deleteProjectBtn:disabled {
    color: #585b70;
    border-color: #45475a;
}
"""

CHAT_STYLE = """
QWidget#chatContainer {
    background-color: #1e1e2e;
}

#userBubble {
    background-color: #45475a;
    border: 1px solid #585b70;
    border-radius: 14px;
    padding: 8px 14px;
    margin: 4px 60px 4px 12px;
}

#assistantBubble {
    background-color: transparent;
    border: none;
    padding: 8px 14px;
    margin: 4px 12px 4px 12px;
}

#toolBubble {
    background-color: #252536;
    border: 1px solid #313244;
    border-radius: 8px;
    padding: 4px 12px;
    margin: 2px 12px 2px 32px;
}

#thinkingBubble {
    background-color: #252536;
    border: 1px solid #313244;
    border-radius: 8px;
    padding: 6px 12px;
    margin: 2px 12px 2px 32px;
}

#userLabel {
    color: #f5c2e7;
    font-weight: bold;
    font-size: 12px;
    background-color: transparent;
}

#assistantLabel {
    color: #89b4fa;
    font-weight: bold;
    font-size: 12px;
    background-color: transparent;
}

#toolLabel {
    color: #a6e3a1;
    font-size: 11px;
    background-color: transparent;
}

#thinkingLabel {
    color: #f9e2af;
    font-size: 11px;
    background-color: transparent;
}
"""
