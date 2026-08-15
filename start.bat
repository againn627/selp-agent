@echo off
chcp 65001 >nul
title Selp Agent Launcher

echo ========================================
echo   Selp Agent - 开发模式
echo ========================================
echo.

echo [启动] 正在启动开发服务...
npm run dev
