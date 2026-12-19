@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    echo [调试模式] 正在使用项目虚拟环境启动星露谷 1.6 CP/AT 双向美化工具箱...
    ".venv\Scripts\python.exe" -m src.gui
) else (
    echo [调试模式] 未检测到 .venv，正在回退使用系统 Python 启动星露谷 1.6 CP/AT 双向美化工具箱...
    python -m src.gui
)
echo.
echo 程序已退出（错误码：%ERRORLEVEL%）。如遇异常可同时查看根目录 crash.log。
pause
