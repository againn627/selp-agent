# Selp Agent

Selp Agent 是一个本地运行的 Agent 助手，支持多轮对话、工具调用、执行计划、子 Agent、记忆管理和自定义 Skill。

## 界面示例

<img src="https://cdn.jsdelivr.net/gh/againn627/selp-agent@main/docs/assets/selp-agent-settings.png" alt="Selp Agent 设置界面" width="900">

## 下载安装

Windows x64 用户可以直接下载：

- [下载 GitHub Releases 中的最新版本](https://github.com/againn627/selp-agent/releases/latest)

安装包只作为 GitHub Release 附件发布，不放在源码仓库目录中。普通用户无需下载源码或安装 Git LFS，直接打开 Release 页面下载安装包即可。

## 使用说明

### 1. 安装并启动

运行安装程序，按向导完成安装，然后启动 Selp Agent。应用本身不要求目标电脑预装 Python 或 Node.js。

### 2. 添加提供商

进入“设置 → 提供商”，添加 DeepSeek、OpenAI 兼容服务或 CodeBuddy。

- API 提供商：填写 API 地址和密钥，可获取模型目录并一次勾选多个模型；目录不可用时，也可手动填写多个模型 ID。
- CodeBuddy：添加后登录中国站或国际站。登录成功后，可用模型直接出现在聊天框的模型选择器中，设置页显示剩余额度。

模型按提供商分组显示。图片可直接附加到消息；若当前模型不接受图片，服务端会返回错误。CodeBuddy 只提供模型响应，对话和工具执行仍由 Selp Agent 负责。登录凭据保存在用户数据目录的 `codebuddy-auth.json`，与提供商配置分开。

### 3. 等待运行环境安装

首次使用需要为 Skill 准备共享运行环境：

- Python + pip
- Node.js + npm/npx

运行环境会自动下载到：

```text
C:\Users\<用户名>\.selp-agent\runtime\
```

首次安装需要能够访问 Python、Node.js 和 pip 的官方下载地址，可能需要等待一段时间。界面显示“等待安装”表示另一个运行时正在按顺序安装，并不代表失败。

如果中途退出应用，重新启动后会自动检查并重新安装未完成的运行时；已完整安装的部分会跳过。运行环境安装完成后，Skill 中的 Python、Node.js、npm 和 npx 会自动使用这套共享环境。

### 4. 开始对话

在底部输入框发送问题。需要操作代码或文件时，可以先在“设置 → 项目”中选择项目目录；也可以直接使用绝对路径访问其他目录。

## 注意事项

- Selp Agent 需要配置可用的模型 API 或登录 CodeBuddy；模型服务商可能会产生费用或消耗额度。
- API Key 和会话数据保存在本机用户目录下，请不要把配置文件或数据目录上传给他人。
- 工具可能会读取、修改文件或执行命令。涉及重要数据时，请先确认路径和命令内容，并保留必要备份。
- 运行环境下载失败时，优先检查网络、代理、防火墙和杀毒软件拦截情况。
- Windows 用户名包含空格是支持的；安装路径和用户数据路径会按系统实际路径处理。
- 卸载应用不会自动删除 `C:\Users\<用户名>\.selp-agent\` 下的会话、模型配置和运行环境数据。
- 当前安装包面向 Windows x64；其他系统需要按照开发文档自行构建。

## 数据目录

默认数据目录：

```text
C:\Users\<用户名>\.selp-agent\
```

其中包括模型配置、会话数据库、Skill、日志和共享运行环境。日志位于 `logs/selp-agent.log`，排查运行环境或模型问题时可以提供相关日志片段。

## 联系方式

QQ群：**1067126465**

## 开发文档

项目架构、开发环境、构建命令和 API 说明请参阅：[docs/项目开发说明.md](docs/项目开发说明.md)。
