@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Selp Agent Launcher

echo ========================================
echo   Selp Agent - 开发模式
echo ========================================
echo.

echo [CLEAN] Freeing dev ports 5174 and 6791...
powershell.exe -NoProfile -Command "Get-NetTCPConnection -LocalPort 5174,6791 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }"

echo [BUILD] Building mobile PWA (selp-app/dist)...
pushd "%~dp0selp-app"
call npm run build
if errorlevel 1 echo [WARN] Mobile PWA build failed.
popd

echo [START] Starting dev services...
call npm run dev
