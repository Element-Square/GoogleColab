@echo off
chcp 65001 >nul
set VENV_PYTHON="%~dp0colab_auto_deploy\.venv\Scripts\python.exe"

if "%~1"=="" (
    %VENV_PYTHON% "%~dp0colab_auto_deploy\quick_start.py"
) else (
    %VENV_PYTHON% "%~dp0colab_auto_deploy\%~1" %2 %3 %4 %5 %6 %7 %8 %9
)
