@echo off
chcp 65001 >nul
echo ========================================================
echo 🚀 开始在 Windows 安装 Playwright 浏览器与运行依赖...
echo ========================================================

python -m pip install --upgrade pip
python -m pip install -r requirements.txt

echo [*] 安装 Playwright Chromium 浏览器内核...
python -m playwright install chromium

echo ========================================================
echo 🎉 安装完成！
echo 运行: python quick_start.py
echo ========================================================
pause
