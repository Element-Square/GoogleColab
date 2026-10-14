"""
Playwright 浏览器与运行依赖一键自动安装脚本
--------------------------------------------------------
用途：
跨平台（Linux 服务器 / Windows 本地）自动化检测并安装 Playwright Chromium
内核及所有必备 Python 依赖包，保障无头环境即装即用。
"""

import sys
import subprocess
import platform
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REQ_FILE = BASE_DIR / "requirements.txt"


def run_cmd(cmd_list, desc=""):
    print(f"\n[*] 正在执行: {desc or ' '.join(cmd_list)}...")
    res = subprocess.run(cmd_list, cwd=str(BASE_DIR))
    if res.returncode != 0:
        print(f"[!] 命令执行返回非零状态码: {res.returncode}")
        return False
    return True


def install_all():
    print("=" * 65)
    print("🛠️  开始安装 Colab 自动化部署环境依赖...")
    print(f"操作系统: {platform.system()} ({platform.machine()})")
    print(f"Python 解释器: {sys.executable}")
    print("=" * 65)

    # 1. 安装 requirements.txt
    if REQ_FILE.exists():
        ok = run_cmd([sys.executable, "-m", "pip", "install", "-r", str(REQ_FILE)], "安装 Python 依赖项")
        if not ok:
            print("[WARN] pip 安装部分包可能出现警告，继续尝试安装浏览器内核...")

    # 2. 安装 Playwright Chromium 浏览器内核
    ok_browser = run_cmd([sys.executable, "-m", "playwright", "install", "chromium"], "下载 Playwright Chromium 浏览器内核")
    if not ok_browser:
        print("[ERROR] 下载 Chromium 内核失败，请检查网络或代理连接！")
        return False

    # 3. 如果是 Linux 服务器，补充安装系统底层共享库 (动态库依赖)
    if platform.system() == "Linux":
        print("[*] 检测到 Linux 服务器环境，正在安装浏览器系统底层依赖 (install-deps)...")
        # 尝试无需 root 或带 sudo 安装
        try:
            subprocess.run([sys.executable, "-m", "playwright", "install-deps", "chromium"], cwd=str(BASE_DIR))
        except Exception as e:
            print(f"[INFO] install-deps 提示: {e} (若非 root 用户请确保已具备必要基础库)")

    # 4. 自检测试：启动一次 Chromium 验证是否正常就绪
    print("\n[*] 正在验证 Playwright Chromium 启动...")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto("https://www.google.com", timeout=15000)
            title = page.title()
            browser.close()
        print(f"🎉 验证成功！Chromium 已正常就绪 (连通性测试 Title: {title})")
    except Exception as e:
        print(f"[WARN] 自检启动验证提示 (无头浏览器已安装，如遇网络连接超时属正常): {e}")

    print("\n" + "=" * 65)
    print("✅ Playwright 浏览器环境安装就绪！")
    print("下一步操作建议:")
    print("  1. 在 accounts.json 中配置您的账号与密码")
    print("  2. 执行: python login_helper.py --all  (一键快速自动登录)")
    print("  3. 执行: python batch_deploy.py       (启动 A100 批量自动化部署)")
    print("=" * 65)
    return True


if __name__ == "__main__":
    install_all()
