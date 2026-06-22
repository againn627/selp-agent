# selp-agent

个人 AI 助手，基于 LLM 的智能代理，支持工具调用、记忆管理和自定义 Skill。

## 项目简介

selp-agent 是一个本地运行的个人 AI 助手，具备以下核心能力：

- **多轮对话**：基于 OpenAI SDK 接入任意兼容的 LLM（如 DeepSeek）。
- **工具调用**：支持文件读写、目录浏览、Shell 执行、网页抓取、记忆管理、Skill 管理等工具。
- **记忆系统**：自动维护短期对话记忆和长期记忆，支持记忆压缩和语义检索。
- **Skill 系统**：可将常用操作保存为 Skill 脚本，AI 在后续对话中自动识别并调用。
- **本地 GUI**：基于 PySide6 的桌面应用，配置和对话均在本地完成。

## 环境要求

- Python >= 3.11

## 安装依赖

```bash
pip install -e ".[build]"
```

或手动安装核心依赖：

```bash
pip install openai>=1.0.0 PySide6>=6.6.0 markdown>=3.5.0 pyyaml>=6.0 httpx>=0.27.0 html2text>=2025.4.15
```

## 运行方式

### 开发模式

```bash
python -m selp_agent.main
```

或安装后：

```bash
pip install -e .
selp
```

### 打包为可执行文件

项目使用 PyInstaller 打包为无窗口桌面应用：

```bash
pyinstaller selp-agent.spec
```

打包完成后，可执行文件位于 `dist/selp-agent/selp-agent.exe`（Windows）。

## 配置说明

首次启动时如果没有配置 API Key，会弹出设置窗口强制要求配置。

配置文件位于用户目录下：

- Windows: `C:\Users\<用户名>\.selp-agent\config.yaml`
- macOS/Linux: `~/.selp-agent/config.yaml`

配置项包括：

- `llm.provider` / `llm.model` / `llm.api_key` / `llm.base_url`：LLM 接入信息
- `agent.max_turns`：单次对话最大轮数
- `memory.db_path`：记忆数据库存放路径

## 项目结构

```
selp-agent/
├── selp_agent/           # 主代码包
│   ├── main.py           # 程序入口
│   ├── app.py            # QApplication + 主窗口绑定
│   ├── config.py         # 配置管理
│   ├── llm/              # LLM 客户端
│   ├── agent/            # Agent 循环和上下文构建
│   ├── memory/           # 记忆系统（存储、管理、压缩）
│   ├── tools/            # 工具注册与实现
│   ├── ui/               # PySide6 界面
│   └── resources/        # 图标等资源文件
├── selp-agent.spec       # PyInstaller 打包配置
├── pyproject.toml        # 项目依赖与脚本配置
└── README.md             # 本文件
```

## 技术栈

- **GUI**: PySide6
- **LLM**: OpenAI SDK（兼容任意 OpenAI API 格式服务）
- **数据存储**: SQLite（记忆数据库）
- **打包**: PyInstaller
