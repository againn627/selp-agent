@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Selp Agent Launcher

echo ========================================
echo   Selp Agent - 开发模式
echo ========================================
echo.

echo [清理] 正在释放开发端口 5174 和后端端口 6791...
powershell.exe -NoProfile -Command "$pids = Get-NetTCPConnection -LocalPort 5174,6791 -State Listen -ErrorAction SilentlyContinue ^| Select-Object -ExpandProperty OwningProcess -Unique; foreach ($procId in $pids) { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue }"

echo [构建] 正在构建手机端 PWA（selp-app/dist）...
pushd "%~dp0selp-app"
call npm run build
if errorlevel 1 echo [警告] 手机端 PWA 构建失败，手机端可能仍显示旧版本。
popd

echo [启动] 正在启动开发服务...
call npm run dev
