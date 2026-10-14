@echo off
chcp 65001 >nul
cd /d "%~dp0"
set VENV_PYTHON="%~dp0.venv\Scripts\python.exe"

if not exist %VENV_PYTHON% (
    echo [!] 虚拟环境未找到，正在初始化...
    call "%~dp0setup.bat"
)

%VENV_PYTHON% "%~dp0quick_start.py" %*
