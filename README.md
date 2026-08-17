# selp-agent

个人 AI 助手，基于 LLM 的智能代理，支持工具调用、执行计划、子 Agent、记忆管理和自定义 Skill。

## 项目简介

selp-agent 是一个本地运行的 AI 编码助手，采用 **FastAPI 后端 + React/TypeScript 前端 + Electron 桌面壳** 的分离架构。

核心能力：

- **多轮对话**：基于 OpenAI SDK 接入任意兼容的 LLM（如 DeepSeek V4），SSE 流式输出。
- **工具调用**：文件读写、目录浏览、Shell 执行、网页抓取、记忆管理、Skill 管理等。
- **执行计划**：复杂任务自动拆解为多步骤计划，逐步推进，持久化到 SQLite。
- **子 Agent**：探索型子 Agent（explore），只读检索项目代码，返回结构化分析报告。
- **记忆系统**：自动维护短期对话记忆和长期记忆，支持同步压缩和语义检索。
- **Skill 系统**：支持安装和创建标准 `SKILL.md` 工作流程，AI 在后续对话中自动识别并按文档调用通用工具。
- **共享运行时**：首次启动后自动准备供所有 Skill 共用的 Python、pip、Node.js、npm 和 npx，不污染后端开发环境。

## 开发环境要求

- Python >= 3.11
- Node.js >= 18
- npm >= 9

## 安装

### 后端依赖

```bash
pip install -e .
```

### 前端依赖

```bash
npm install
```

## 运行方式

### 一键启动（推荐）

Windows 直接双击运行：

```bash
start.bat
```

效果：
- 启动 Vite 前端开发服务器
- 自动启动 Electron 桌面壳
- Electron 自动拉起 Python 后端进程
- 关闭 Electron 窗口时，后端随之一同退出

如果开发环境不使用 PATH 中的 Python，可先设置 `SELPA_PYTHON_PATH` 指向项目虚拟环境解释器。

### 命令行启动

```bash
# 一键启动（前端 + Electron + 后端）
npm run dev

# 仅前端开发模式（不启动 Electron，需手动启动后端）
npm run dev:web

# 后端（单独启动）
python -m selp_agent.server
# 默认端口 6790，可通过 SELPA_BACKEND_PORT 环境变量修改
```

### 构建前端与 Electron 主进程

```bash
npm run build
```

该命令只生成 `dist/` 和 `dist-electron/`，适合检查前端生产构建。

### 生成 Windows 安装包

打包环境需要 Windows x64、Node.js/npm、Python 3.11+，以及当前项目的前后端依赖。首次准备打包环境时安装：

```bash
npm install
python -m pip install -e . pyinstaller
```

生成完整的 Windows x64 NSIS 安装程序：

```bash
npm run dist:win
```

也可以直接双击项目根目录下的 `build-installer.bat`。脚本会检查环境、安装构建依赖、生成安装包，并在成功后打开产物目录。

该命令会依次构建 React/Electron、将 Python 后端冻结为独立目录，并生成：

```text
release/Selp Agent-Setup-<版本>-x64.exe
```

最终安装包不要求目标电脑预装 Python 或 Node.js。供 Skill 使用的共享 Python/Node 运行时仍会在应用首次启动时下载到 `~/.selp-agent/runtime/`。

## 配置说明

配置文件位于用户目录下：

- Windows: `C:\Users\<用户名>\.selp-agent\config.yaml`
- macOS/Linux: `~/.selp-agent/config.yaml`

支持的环境变量：

- `SELPA_BACKEND_PORT`：后端服务端口（默认 6790）
- `SELPA_USER_DATA_DIR`：用户数据目录（覆盖默认的 `~/.selp-agent`）
- `SELPA_PYTHON_PATH`：开发模式使用的 Python 解释器路径

Skill 运行时位于 `~/.selp-agent/runtime/`。Python/Node 及其依赖缓存由所有 Skill 共用，`run_shell` 会自动使用该环境；开发项目所用的 Python 和 Node 仅负责启动应用本身。

模型配置通过前端设置面板管理，包括 API Key、Base URL、模型名称、Temperature、Max Tokens。

## 项目结构

```
selp-agent/
├── selp_agent/               # Python 后端
│   ├── server.py             # FastAPI 入口 + BackendApp 单例
│   ├── _backend_ref.py       # 后端单例引用（打破循环导入）
│   ├── config.py             # 配置管理 + 压缩阈值
│   ├── logging_utils.py      # 日志
│   ├── agent/                # Agent 核心
│   │   ├── loop.py           # ReAct 循环（callback + threading）
│   │   ├── context.py        # 系统提示词 + 上下文组装
│   │   ├── explore.py        # 探索型子 Agent
│   │   └── plan.py           # 执行计划上下文注入
│   ├── api/                  # FastAPI 路由
│   │   ├── chat.py           # SSE 流式聊天
│   │   ├── sessions.py       # 会话管理
│   │   ├── messages.py       # 历史消息
│   │   ├── models.py         # 模型配置
│   │   ├── projects.py       # 项目管理
│   │   ├── settings.py       # 全局设置
│   │   └── skills.py         # Skill 管理
│   ├── llm/                  # LLM 客户端（OpenAI 兼容）
│   ├── memory/               # 记忆系统
│   │   ├── store.py          # SQLite 连接 + 表结构
│   │   ├── manager.py        # 记忆管理 + 同步压缩
│   │   ├── session_store.py  # 会话表
│   │   ├── summary_store.py  # 摘要表
│   │   ├── plan_store.py     # 执行计划表
│   │   ├── skill_store.py    # Skill 存储
│   │   └── file_memory.py    # 文件记忆
│   ├── tools/                # 工具注册
│   │   ├── base.py           # ToolDef + ToolRegistry（含 subset）
│   │   ├── file.py           # 文件读写
│   │   ├── search.py         # glob + grep（内置 rg.exe）
│   │   ├── shell.py          # Shell 执行
│   │   ├── web.py            # 网页抓取
│   │   ├── memory.py         # 记忆查询
│   │   ├── skill.py          # Skill 操作
│   │   ├── plan.py           # 执行计划工具
│   │   └── agent.py          # 子 Agent 调用工具
│   └── vendor/               # 内置工具（rg.exe）
├── src/                      # React 前端
│   ├── App.tsx               # 应用入口
│   ├── components/           # UI 组件
│   │   ├── TitleBar.tsx      # 标题栏 + 模型选择器
│   │   ├── SessionSidebar.tsx # 会话列表 + 项目选择
│   │   ├── ChatPanel.tsx     # 聊天区
│   │   ├── ChatBubble.tsx    # 消息气泡（含 PlanCard / SubAgentCard）
│   │   ├── InputBar.tsx      # 输入框
│   │   ├── SettingsPanel.tsx # 设置面板
│   │   └── ModelDialog.tsx   # 模型配置弹窗
│   ├── stores/               # Zustand 状态管理
│   │   ├── chatStore.ts      # 聊天 + SSE 事件处理
│   │   ├── sessionStore.ts   # 会话状态
│   │   ├── appStore.ts       # 模型/项目/配置/Skill
│   │   └── uiStore.ts        # UI 状态
│   ├── services/api.ts       # API 客户端（IPC 优先 / fetch 回退）
│   ├── types/index.ts        # TypeScript 类型定义
│   └── styles/               # CSS（Catppuccin Mocha 暗色主题）
├── electron/                 # Electron 主进程
│   ├── main.ts               # 后端进程管理 + 窗口创建 + IPC
│   └── preload.ts            # contextBridge
├── public/                   # 前端静态资源
├── tests/                    # Python 单元测试
├── pyproject.toml            # Python 依赖
├── package.json              # Node 依赖
├── vite.config.ts            # Vite 配置
├── tsconfig.json             # TypeScript 配置
└── index.html                # HTML 入口
```

## 技术栈

### 后端

- **Web 框架**: FastAPI + Uvicorn
- **LLM**: OpenAI SDK（兼容任意 OpenAI API 格式服务）
- **数据存储**: SQLite（WAL 模式）
- **流式通信**: SSE（Server-Sent Events）
- **异步处理**: threading.Thread（记忆压缩、Agent 执行）

### 前端

- **构建工具**: Vite 6
- **框架**: React 19
- **语言**: TypeScript 5.7
- **状态管理**: Zustand 5
- **桌面壳**: Electron 34
- **Markdown 渲染**: marked

## API 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| GET | `/api/status` | 服务状态（模型名、项目名、加载状态） |
| GET | `/api/sessions` | 会话列表 |
| POST | `/api/sessions` | 创建会话 |
| DELETE | `/api/sessions/{id}` | 删除会话 |
| GET | `/api/sessions/{id}/messages` | 历史消息 |
| POST | `/api/sessions/{id}/messages` | 发送消息（SSE 流式响应） |
| POST | `/api/sessions/{id}/cancel` | 取消当前 Agent 执行 |
| GET | `/api/models` | 模型列表 |
| PUT | `/api/models` | 保存模型列表 |
| PUT | `/api/models/active` | 切换当前模型 |
| GET | `/api/projects` | 项目列表 |
| PUT | `/api/projects` | 新增或更新项目 |
| POST | `/api/projects/switch` | 切换当前项目 |
| GET | `/api/config` | 全局配置 |
| PUT | `/api/config` | 更新配置 |
| GET | `/api/skills` | Skill 列表 |

## 架构设计

### 后端单例模式

`BackendApp` 通过 `_backend_ref.py` 的 `set_backend()` / `get_backend()` 暴露给 API 路由层，打破 `server ↔ api` 循环导入。

### Agent 执行模型

```
用户消息 → API 入库 → AgentRunner(threading.Thread)
  → run_agent_sync(ReAct 循环)
    → LLM 流式事件 → callbacks → _EventBridge → queue.Queue
    → 工具执行 → 结果入库 + 回调
  → SSE 流式输出到前端
```

### 子 Agent 机制

主 Agent 通过 `call_agent` 工具调用探索型子 Agent：
- 子 Agent 使用 `ToolRegistry.subset()` 过滤为只读工具集
- 子 Agent 事件打上 `source=sub_agent` 标签后转发到主 SSE 流
- 前端将子 Agent 事件归入容器气泡的 children 渲染

### 执行计划

通过 `plan` 工具管理（create/update/finish/stop），计划数据持久化到 SQLite `plans` 表，每次构建 system prompt 时注入当前计划状态。

### 记忆压缩

当对话 token 超过 `COMPACT_THRESHOLD`（默认 300000）时，当前请求会同步调用 LLM 生成摘要；前端显示“上下文压缩中”，压缩完成后再继续请求。摘要存入 `session_summaries` 表，后续上下文使用摘要替代原始消息。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `COMPACT_THRESHOLD` | 300000 | 触发压缩的 token 阈值 |
| `KEEP_TOKENS` | 80000 | 压缩后保留最近对话的 token 数 |
| `MAX_TOOL_RESULT_CHARS` | 50000 | 工具结果超此字符数则落盘 |
| `SKILL_MAX_TOKENS` | 2000 | Skill 描述注入的 token 上限 |
