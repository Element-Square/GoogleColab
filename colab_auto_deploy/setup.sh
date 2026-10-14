#!/usr/bin/env bash
# ========================================================
# Linux 服务器一键安装 Playwright 环境与自动化依赖
# ========================================================
set -e

echo "========================================================"
echo "🚀 开始在 Linux 服务器部署 Playwright 与 Colab 自动化环境..."
echo "========================================================"

# 检查 Python3
if ! command -v python3 &> /dev/null; then
    echo "[-] 未检测到 python3，请先安装: sudo apt-get update && sudo apt-get install -y python3 python3-pip"
    exit 1
fi

# 安装 pip 依赖
echo "[*] 安装 requirements.txt..."
python3 -m pip install --upgrade pip
python3 -m pip install -r requirements.txt

# 安装 Playwright Chromium 及系统库
echo "[*] 安装 Playwright Chromium 浏览器内核..."
python3 -m playwright install chromium

echo "[*] 安装 Linux 系统依赖库 (install-deps)..."
python3 -m playwright install-deps chromium || true

echo "========================================================"
echo "🎉 安装完成！"
echo "使用说明:"
echo "  1. 编辑 accounts.json 填写账号和密码"
echo "  2. 自动登录:  python3 login_helper.py --all"
echo "  3. 批量部署:  python3 batch_deploy.py"
echo "========================================================"
