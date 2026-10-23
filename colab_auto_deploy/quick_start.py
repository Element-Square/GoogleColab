"""
Colab A100 自动化部署运维交互式一键启动控制面板
--------------------------------------------------------
让您可以用最直接、最高效的方式完成：
1. 依赖与 Playwright 浏览器安装
2. 账号密码全自动登录
3. 批量 A100 自动化部署 (自动从 codes.txt 分配独占流量路由)
4. 查看资源池与账号占用状态
5. 应急重置释放 Codes
"""

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def run_script(script_name, args=None):
    cmd = [sys.executable, str(BASE_DIR / script_name)]
    if args:
        cmd.extend(args)
    print(f"\n[*] 正在启动: {script_name} {' '.join(args or [])} ...\n")
    return subprocess.run(cmd, cwd=str(BASE_DIR)).returncode


def print_menu():
    print("=" * 65)
    print("⚡ Google Colab A100 自动化控制中心")
    print("=" * 65)
    print("  [1] 🚀 参数化综合部署 (按 accounts.yml 立即启动 A100 部署与流量分配)")
    print("  [2] 🛑 释放 Colab 会话 (【一键释放/关闭会话】彻底停止账户计费)")
    print("  [3] 📊 查看状态监控 (查看 accounts.yml 参数、账号与 Code 路由池)")
    print("  [4] 🔑 原生安全登录 (【推荐】调起真实 Chrome 登录，100% 杜绝拦截)")
    print("  [5] 🤖 批量安全登录 (逐一调起原生 Chrome 窗口为所有未授权账号完成登录)")
    print("  [6] ♻️ 释放重置路由 (一键释放 codes.txt 所有已占用路由资源)")
    print("  [7] 🛠️  一键安装环境 (安装 Python 虚拟环境与 Playwright 依赖)")
    print("  [0] 🚪 退出")
    print("=" * 65)


def main():
    if len(sys.argv) > 1:
        action = sys.argv[1].lower()
        if action in ["deploy", "run"]:
            run_script("profile_control.py", ["--action", "deploy"])
        elif action in ["terminate", "kill", "stop", "sessions"]:
            args = ["--action", "terminate"]
            if len(sys.argv) > 2:
                args.extend(sys.argv[2:])
            run_script("profile_control.py", args)
        elif action in ["status", "stat"]:
            run_script("profile_control.py", ["--action", "status"])
        elif action in ["login-native", "native"]:
            import config
            from login_helper import get_configured_accounts
            accs = get_configured_accounts()
            pending_acc = next((a["email"] for a in accs if a.get("enabled", True) and not config.is_account_authenticated(a.get("email"))), None)
            first_enabled = pending_acc or next((a["email"] for a in accs if a.get("enabled", True)), (accs[0]["email"] if accs else "ruperucswf619@gmail.com"))
            target_email = sys.argv[2] if len(sys.argv) > 2 else first_enabled
            run_script("login_helper.py", ["-a", target_email, "-n"])
        elif action in ["login", "auth"]:
            run_script("login_helper.py", ["--all"])
        elif action in ["release", "reset"]:
            run_script("profile_control.py", ["--action", "release"])
        elif action in ["setup", "install"]:
            run_script("setup_env.py")
        else:
            print(f"[!] 未知参数: {action}")
            print("可用快捷参数: deploy | terminate | status | login-native | login | release | setup")
        return

    while True:
        print_menu()
        choice = input("请输入操作编号 [0-7]: ").strip()
        if choice == "1":
            # 选择即执行：直接按 accounts.yml 配置启动综合部署
            run_script("profile_control.py", ["--action", "deploy"])
        elif choice == "2":
            print("\n" + "=" * 55)
            print("🛑 释放 Colab 会话与额度保护 (多账号并发快速处理):")
            print("  [1] ⚡ 一键释放所有账号的所有会话 (全并发秒级清空)")
            print("  [2] 🎯 释放指定账号的所有会话")
            print("  [3] 🔍 查看当前正在进行的会话列表 (全并发快速查询)")
            print("  [4] ❌ 关闭指定账号的某个特定会话 (如 Untitled9.ipynb)")
            print("  [0] 返回主菜单")
            print("=" * 55)
            sub_c = input("请选择操作 [1-4, 0 返回]: ").strip()
            if sub_c == "1":
                run_script("profile_control.py", ["--action", "terminate"])
            elif sub_c == "2":
                target_email = input("请输入要释放会话的账号邮箱: ").strip()
                if target_email:
                    run_script("profile_control.py", ["--action", "terminate", "-u", target_email])
            elif sub_c == "3":
                run_script("profile_control.py", ["--action", "list-sessions"])
            elif sub_c == "4":
                target_email = input("请输入账号邮箱: ").strip()
                sess_name = input("请输入要关闭的会话名称 (如 Untitled9.ipynb) 或序号: ").strip()
                if target_email and sess_name:
                    run_script("profile_control.py", ["--action", "terminate", "-u", target_email, "-s", sess_name])
        elif choice == "3":
            run_script("profile_control.py", ["--action", "status"])
        elif choice == "4":
            import config
            from login_helper import get_configured_accounts
            accs = get_configured_accounts()
            pending_acc = next((a["email"] for a in accs if a.get("enabled", True) and not config.is_account_authenticated(a.get("email"))), None)
            first_enabled = pending_acc or next((a["email"] for a in accs if a.get("enabled", True)), (accs[0]["email"] if accs else "ruperucswf619@gmail.com"))
            email = input(f"请输入要登录的账号邮箱 (回车默认 {first_enabled}): ").strip() or first_enabled
            run_script("login_helper.py", ["-a", email, "-n"])
        elif choice == "5":
            run_script("login_helper.py", ["--all"])
        elif choice == "6":
            run_script("profile_control.py", ["--action", "release"])
        elif choice == "7":
            run_script("setup_env.py")
        elif choice == "0":
            print("\n👋 已退出。")
            break
        else:
            print("\n[!] 无效输入，请重新选择。\n")
        
        input("\n按 [Enter/回车] 继续...")


if __name__ == "__main__":
    main()
