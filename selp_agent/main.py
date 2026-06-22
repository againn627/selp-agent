"""入口 — 启动 QApplication"""

import os
import sys

# PyInstaller 打包后，把 selp_agent 父目录加到路径，使绝对导入生效
if getattr(sys, "frozen", False):
    # 运行在打包后的 exe 中
    _bundle_dir = os.path.dirname(sys.executable)
    # 向上退一级，把 selp-agent 项目根目录加入 sys.path
    _project_root = os.path.dirname(_bundle_dir)
    if _project_root not in sys.path:
        sys.path.insert(0, _project_root)
    # 让 selp_agent 包可导入
    _pkg_dir = os.path.join(_bundle_dir, "selp_agent")
    if _pkg_dir not in sys.path:
        sys.path.insert(0, _bundle_dir)

from PySide6.QtWidgets import QApplication

from selp_agent.config import get_models, load_config_dict, save_models
from selp_agent.logging_utils import get_logger, setup_logging


def main():
    setup_logging()
    logger = get_logger("selp_agent.main")

    qapp = QApplication(sys.argv)
    qapp.setApplicationName("selp-agent")

    # 加载配置
    config = load_config_dict()

    # 如果没有任何模型配置，强制弹窗让用户新增第一个模型
    if not get_models():
        from selp_agent.ui.model_dialog import ModelDialog

        dlg = ModelDialog()
        dlg.setWindowTitle("请先配置第一个模型")
        if dlg.exec() != ModelDialog.Accepted:
            logger.error("启动失败：用户未配置模型")
            sys.exit(1)

        new_model = dlg.get_data()
        save_models([new_model], new_model.get("id"))
        config = load_config_dict()

    from selp_agent.app import App

    app = App()
    logger.info("应用启动成功")
    app.run()

    sys.exit(qapp.exec())


if __name__ == "__main__":
    main()
