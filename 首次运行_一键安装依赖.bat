@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   星露谷 1.6 CP/AT 双向美化工具箱 - 首次运行一键安装依赖
echo   Stardew CP-AT Toolkit - First-Time Dependency Setup
echo ============================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [错误 / ERROR] 未检测到可用 Python，请先安装 Python 3.10+ 并勾选 "Add Python to PATH"。
    echo Please install Python 3.10+ with "Add Python to PATH" checked, then re-run this script.
    echo.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] 正在创建独立虚拟环境 .venv ... / Creating virtual environment .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo.
        echo [错误 / ERROR] 创建 .venv 虚拟环境失败，请检查 Python 安装是否完整。
        echo Failed to create .venv virtual environment. Please check your Python installation.
        echo.
        pause
        exit /b 1
    )
) else (
    echo [1/2] 检测到已有 .venv，跳过创建。 / Existing .venv detected, skipping creation.
)

echo.
echo [2/2] 正在安装运行依赖 (requirements.txt) ... / Installing dependencies ...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [错误 / ERROR] 依赖安装失败，请检查网络连接或代理设置后重试。
    echo Failed to install dependencies. Please check your network connection and try again.
    echo.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   [完成 / SUCCESS] 依赖安装成功！
echo   以后直接双击根目录的 "启动工具.bat" 即可启动工具箱。
echo   Setup complete! You can now double-click "启动工具.bat" to launch.
echo ============================================================
echo.
pause
