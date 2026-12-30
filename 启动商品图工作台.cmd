@echo off
setlocal
chcp 65001 >nul
title 智绘 Agent 商品图工作台
echo 正在启动智绘 Agent 商品图工作台，请稍候...
wsl.exe -d MopianAgent -u root --cd "%~dp0." --exec sh scripts/start-docker.sh
if errorlevel 1 (
    echo 启动失败，请查看上方提示。
    if /i not "%~1"=="--no-open" pause
    exit /b 1
)
if /i not "%~1"=="--no-open" start "" "http://127.0.0.1:18136/"
