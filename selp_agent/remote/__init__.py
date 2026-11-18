"""手机远程访问模块。

对外的 HTTP 路由分两类：
- /remote/* ：手机端使用，用访问码换发的短期令牌鉴权
- /api/remote/* ：桌面端设置菜单使用，沿用本地 browser token 鉴权

模块内部不复制业务逻辑，统一通过 _backend_ref 调用现有 BackendApp 能力。
"""
