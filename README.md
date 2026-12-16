# Selp Agent

> 一个装在你自己电脑上的**通用 AI Agent 助手**——桌面与手机双端协同，支持本地语音输入输出，开箱即用。

[![version](https://img.shields.io/badge/version-0.1.3-blue)](https://github.com/againn627/selp-agent/releases/latest)
[![platform](https://img.shields.io/badge/platform-Windows%20x64-0078d4)](https://github.com/againn627/selp-agent/releases/latest)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Selp Agent 是一个跑在你自己电脑上的**通用 Agent 助手**：它既能像普通智能体一样与你多轮对话、调用工具、操作文件与执行命令、管理记忆与 Skill，也有两个拿手好戏——**桌面端与手机端的可靠双端协同**，以及**完全本地的语音输入与播报**。

模型只负责"思考"，真正干活的对话编排、工具执行、文件读写都发生在你自己的电脑上；聊天记录和 API 密钥默认只存在本机，不上传云端。换句话讲：AI 是你的员工，但资料和工位都在你家里。

## ✨ 项目亮点

### 1. 📱💻 双端协同：一条复制日志统一桌面与手机

桌面端与手机端不是"各记各的"，而是共用一套复制状态机，把会话当成一条可重放的日志：

- SQLite 事件表是唯一重放源，通知只负责唤醒，不丢内容；
- 快照与增量走同一条 SSE 同步流，seq 严格递增、客户端连续校验，断线按游标补发；
- 发送、重试、补充都是**幂等命令**，消息用稳定 `message_id` 去重；
- run 的终态是唯一权威，两端读同一份状态，不靠"最后一条是不是正文"来猜。

结果：弱网重连、进程重启、多端并发都不产生重复消息卡片，也不会出现"一端显示已完成、一端还在转圈"的状态分叉。

### 2. 🎙️ 本地语音：离线语音输入 + 中文播报

可选的语音模块完全跑在本机，模型不联网：

- **语音输入**：点一下录音，本地 ASR 模型把说话转成文字填进输入框；
- **语音播报**：回复旁点"播报"，本地 TTS 把文字读出来，边合成边播放；
- 模型按需加载、闲置自动释放；首次使用一键下载模型（约 1 GB）与私有运行时，不碰系统 Python；
- 桌面端直连语音服务，手机端经后端代理，两端都能用；可在设置里随时开关或卸载模型。

### 3. 🧰 通用智能体能力，该有的都有

- **多轮对话**：SSE 流式输出，运行中可追加补充说明，会话可按任意消息分支；
- **工具调用**：文件读写、代码搜索（rg）、Shell 与后台进程、网页抓取、交互表单、扩展等，参数经 Schema 校验；
- **执行计划**：复杂任务拆步骤、持久化到 SQLite、注入每轮上下文，长任务不迷路；
- **子 Agent**：`explore`（只读代码探索）与 `history`（跨会话历史汇总）并行工作，可续接上下文；
- **记忆系统**：用户指令 > 项目记忆 > 全局记忆，模型可按范围读写（Markdown + 乐观锁 + 原子保存），历史按需直查；
- **Skill 系统**：把可复用工作流写成 `SKILL.md`，即装即用，安装带暂存、备份与回滚；
- **多模型来源**：DeepSeek、任意 OpenAI 兼容服务，或登录 CodeBuddy；模型按提供商分组，CodeBuddy 显示剩余额度，图片可作为附件输入。

## 📥 下载安装

Windows x64 用户请到 [GitHub Releases](https://github.com/againn627/selp-agent/releases/latest) 下载最新安装包。

- 当前最新版本：**v0.1.3**（`Selp Agent-Setup-0.1.3-x64.exe`，约 113 MB）
- 安装包仅作为 GitHub Release 附件发布，不进源码仓库；普通用户无需下载源码或安装 Git LFS。
- 应用不要求目标电脑预装 Python / Node.js；Skill 与语音所需的运行时在首次使用时自动下载、断点续装。

## 🚀 快速开始

1. 运行安装包按向导完成，启动 Selp Agent；
2. "设置 → 提供商"添加 DeepSeek / OpenAI 兼容服务或 CodeBuddy，勾选或填写模型；
3. 首次使用等待共享运行时自动安装（Python、Node.js；语音模型按需在"设置 → 语音"里安装）；
4. 底部输入框发消息；需要操作代码时先在"设置 → 项目"选择目录，或直接用绝对路径。

## 🔐 隐私与安全

- 数据、API Key、会话默认保存在本机 `~/.selp-agent/`，卸载不删数据；站点密码另用 Windows DPAPI 加密。
- 本地 API 使用随机 browser token；远程访问由用户自配 HTTPS + 访问码换短期令牌 + 登录限流，项目不内置任何穿透域名。
- 工具可执行敏感操作并受路径守卫约束，另有阻塞式用户确认表单；涉及重要数据请核对路径与命令并备份。

> ⚠️ 模型服务商可能产生费用或额度消耗；请勿把配置或数据目录上传他人。

## 🏗️ 技术栈

| 层 | 技术 |
| --- | --- |
| 后端 | Python 3.11+ · FastAPI · Pydantic 2 · OpenAI SDK · SQLite（WAL） · PyInstaller |
| 桌面端 | Electron · React · TypeScript · Vite · Zustand |
| 手机端 | PWA（React + Vite + TypeScript），由后端同源托管 |
| 语音 | sherpa-onnx 本地 ASR/TTS，独立进程 + 私有运行时 |
| 打包 | electron-builder（NSIS，x64） |

## 💬 社区与文档

- 邮箱：**792977633@qq.com**
- 开发与架构说明：[docs/项目开发说明.md](docs/项目开发说明.md)
