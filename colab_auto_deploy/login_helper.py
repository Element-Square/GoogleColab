"""
Google 账号自动登录与登录态（Session/Profile）捕获工具
--------------------------------------------------------
功能：
1. 从 accounts.json 读取 email、password、recovery_email 与 totp_secret
2. 自动化在浏览器中模拟输入邮箱、密码及处理辅助邮箱/TOTP两步验证
3. 登录成功后将持久化会话保存到 profiles/<account_id> 目录
4. 服务器端直接复用该 profiles 目录，永久免密运行！
"""

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

import json
import time
import argparse
import subprocess
import shutil
from pathlib import Path
from typing import Dict, Any, Optional

from playwright.sync_api import sync_playwright, Page

try:
    from playwright_stealth import stealth_sync
except ImportError:
    try:
        from playwright_stealth import Stealth
        stealth_sync = lambda p: Stealth().apply_stealth_sync(p)
    except ImportError:
        stealth_sync = None

try:
    import pyotp
except ImportError:
    pyotp = None

import config


def get_configured_accounts():
    """读取 accounts.yml / accounts.json 中的所有账号列表 (优先 YAML)"""
    acc_file = config.get_accounts_file()
    if not acc_file.exists():
        return []
    try:
        data = config.load_config(acc_file)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("accounts", [])
        return []
    except Exception as e:
        print(f"[ERROR] 读取 {acc_file.name} 失败: {e}")
        return []


def check_auth_status():
    """列出 accounts.json 中所有账号的凭据与授权状态"""
    accounts = get_configured_accounts()
    print("=" * 70)
    print("📋 账号授权与密码配置概览:")
    if not accounts:
        print("  [!] accounts.json 中暂未配置任何账号。")
    for acc in accounts:
        email = acc.get("email", "")
        pdir = config.PROFILES_DIR / email
        is_saved = pdir.exists() and any(pdir.iterdir()) if pdir.exists() else False
        pwd_set = "已填密码" if acc.get("password") else "未填密码"
        status_str = "✅ 已授权 (Session有效)" if is_saved else "⏳ 待登录授权"
        nb = acc.get("notebook_url", "").strip()
        dummy_keywords = ["SampleNotebookId", "sample", "example", "placeholder"]
        if nb and not any(k.lower() in nb.lower() for k in dummy_keywords):
            nb_status = f"专属笔记本: {nb[:42]}..."
        else:
            nb_status = "未绑定笔记本 (按代码文件自动新建部署)"

        hw = acc.get("target_hardware", ["A100", "L4", "T4"])
        hw_str = "/".join(hw) if isinstance(hw, list) else str(hw)
        hr_str = "High-RAM:默认开启" if acc.get("high_ram", True) else "High-RAM:关闭"
        print(f"  • [{email}] [{pwd_set}] -> {status_str} | GPU:{hw_str} | {hr_str} | {nb_status}")
    print("=" * 70)


def auto_fill_login(page: Page, account: Dict[str, Any]) -> bool:
    """自动在浏览器中执行 Google 账号密码登录交互"""
    email = account.get("email", "")
    password = account.get("password", "")
    recovery_email = account.get("recovery_email")
    totp_secret = account.get("totp_secret")

    if not email or not password:
        print(f"[!] 账号 [{email}] 未完整填写 email 或 password，请人工手动输入。")
        return False

    print(f"[*] 正在自动输入账号: {email} ...")
    try:
        # 1. 检查并输入邮箱
        try:
            email_input = page.locator('input[type="email"], #identifierId').first
            if email_input.is_visible(timeout=3000):
                print(f"[*] 自动输入账号: {email} ...")
                email_input.fill(email)
                time.sleep(0.5)
                next_btn = page.locator('#identifierNext button, #identifierNext, button:has-text("下一步"), button:has-text("Next")').first
                if next_btn.is_visible(timeout=1500):
                    next_btn.click()
                else:
                    email_input.press("Enter")
                time.sleep(2)
        except Exception:
            pass

        # 2. 检查并输入密码
        try:
            pwd_input = page.locator('input[type="password"], input[name="Passwd"], input[name="password"]').first
            pwd_input.wait_for(state="visible", timeout=6000)
            if pwd_input.is_visible():
                print("[*] 自动输入密码...")
                pwd_input.click()
                pwd_input.fill(password)
                time.sleep(0.5)
                pwd_next = page.locator('#passwordNext button, #passwordNext, button:has-text("下一步"), button:has-text("Next")').first
                if pwd_next.is_visible():
                    pwd_next.click()
                else:
                    pwd_input.press("Enter")
                time.sleep(3)
        except Exception:
            pass

        # 2. 检查辅助邮箱验证挑战 (Confirm recovery email)
        if recovery_email:
            try:
                rec_option = page.locator('div[data-challengetype="12"], div:has-text("确认您的辅助邮箱"), div:has-text("Confirm your recovery email")').first
                if rec_option.is_visible(timeout=3000):
                    print("[*] 触发辅助邮箱验证，正在自动点击...")
                    rec_option.click()
                    time.sleep(2)
                
                rec_input = page.locator('input#knowledge-preregistered-email-response, input[name="knowledgePreregisteredEmailResponse"], input[type="email"]').first
                if rec_input.is_visible(timeout=3000):
                    print(f"[*] 自动输入辅助邮箱: {recovery_email} ...")
                    rec_input.fill(recovery_email)
                    page.locator('button:has-text("下一步"), button:has-text("Next")').first.click()
                    time.sleep(3)
            except Exception:
                pass

        # 3. 检查 TOTP / 两步验证 (Google Authenticator)
        if totp_secret and pyotp:
            try:
                totp_input = page.locator('input#idvPin, input#totpPin, input[type="tel"]').first
                if totp_input.is_visible(timeout=3000):
                    totp_code = pyotp.TOTP(totp_secret).now()
                    print(f"[*] 检测到两步验证，自动生成 TOTP 动态验证码: {totp_code}")
                    totp_input.fill(totp_code)
                    page.locator('button:has-text("下一步"), button:has-text("Next")').first.click()
                    time.sleep(3)
            except Exception:
                pass

        # 4. 忽略可选提示 (如「暂不添加地址」、「暂不设置密钥」等)
        for dismiss_text in ["以后再说", "暂不", "Not now", "Skip", "跳过"]:
            try:
                dismiss_btn = page.locator(f'button:has-text("{dismiss_text}"), span:has-text("{dismiss_text}")').first
                if dismiss_btn.is_visible(timeout=2000):
                    dismiss_btn.click()
                    time.sleep(1)
            except Exception:
                pass

        return True
    except Exception as e:
        print(f"[WARN] 自动填充登录步骤遇到异常: {e}")
        try:
            page.screenshot(path="login_debug.png")
            print(f"[*] 截取调试截图至: login_debug.png (当前 URL: {page.url})")
        except Exception:
            pass
        print("[提示] 若遇到图形验证码或短信验证，请在弹出的浏览器中手动完成最后一步！")
        return False


def login_and_capture(account: Dict[str, Any], headless: bool = False):
    """为指定账号执行登录捕获并持久化存储"""
    email = account.get("email", "")
    profile_dir = config.PROFILES_DIR / email
    profile_dir.mkdir(parents=True, exist_ok=True)

    print("\n" + "=" * 70)
    print(f"[*] 开始处理账号: {email}")
    print(f"[*] Session 存储目录: {profile_dir.resolve()}")
    print("=" * 70)

    with sync_playwright() as p:
        proxy_config = {"server": config.PROXY_SERVER} if getattr(config, "PROXY_SERVER", None) else None
        browser = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=headless,
            proxy=proxy_config,
            ignore_default_args=["--enable-automation"],
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-infobars",
                "--window-size=1280,800",
            ],
            viewport={"width": 1280, "height": 800},
        )

        page = browser.new_page()
        if stealth_sync:
            stealth_sync(page)

        # 打开 Google 登录页面或 Colab 首页
        try:
            page.goto("https://accounts.google.com/ServiceLogin?continue=https://colab.research.google.com/", timeout=60000)
            time.sleep(3)
        except Exception as e:
            print(f"\n[WARN] 访问 Google 登录页面超时 ({e})！\n       请检查本地科学上网代理服务 (配置: {getattr(config, 'PROXY_SERVER', '未设置')}) 是否已启动并正常连通。\n")

        # 如果未登录，执行自动填充密码
        if "accounts.google.com" in page.url:
            auto_fill_login(page, account)

        # 轮询检查是否已成功跳转至 Colab 页面
        login_success = False
        print("[*] 正在验证登录跳转状态 (若遇手机 2FA 或短信，请在弹出的浏览器中确认)...")
        for i in range(45):
            try:
                curr_url = page.url
            except Exception:
                break
            if "colab.research.google.com" in curr_url and "accounts.google.com" not in curr_url:
                login_success = True
                break
            time.sleep(2)

        if login_success:
            print(f"🎉 账号 [{email}] 已全自动成功登录并进入 Google Colab！")
        else:
            print(f"[!] 账号 [{email}] 尚未完全跳转至 Colab，继续保存当前会话...")

        # 确保跳转至 Colab 写入 cookies
        try:
            page.goto("https://colab.research.google.com/", wait_until="load", timeout=15000)
            time.sleep(3)
        except Exception:
            pass
        browser.close()

    print(f"✅ 账号 [{email}] 登录凭据已持久化保存至: {profile_dir.name}/")


def wait_for_profile_unlocked(profile_dir: Path, timeout_sec: int = 15) -> bool:
    """等待所有占用该 profile 的 Chrome 进程完全退出并释放锁"""
    start = time.time()
    lock_file = profile_dir / "lockfile"
    while time.time() - start < timeout_sec:
        # 清理单例相关文件
        for lk_name in ["SingletonLock", "SingletonCookie", "SingletonSocket"]:
            try:
                (profile_dir / lk_name).unlink(missing_ok=True)
            except Exception:
                pass

        if not lock_file.exists():
            return True
        try:
            with open(lock_file, "r+") as f:
                pass
            lock_file.unlink(missing_ok=True)
            return True
        except (PermissionError, OSError):
            time.sleep(0.5)
    try:
        lock_file.unlink(missing_ok=True)
    except Exception:
        pass
    return True


def open_native_chrome_login(account: Dict[str, Any], and_deploy: bool = False):
    """使用系统原生 Google Chrome 启动指定账号的隔离会话，100% 绕过自动化风控拦截"""
    import shutil
    import subprocess
    email = account.get("email", "")
    profile_dir = (config.PROFILES_DIR / email).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)

    chrome_candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome") or shutil.which("google-chrome"),
    ]
    chrome_path = next((p for p in chrome_candidates if p and Path(p).exists()), None)
    if not chrome_path:
        print("[!] 未在系统找到 Google Chrome，将回退至 Playwright 模式...")
        return login_and_capture(account, headless=False)

    print("\n" + "=" * 70)
    print(f"🚀 [原生安全模式] 已调起真实 Google Chrome 独立环境: [{email}]")
    print(f"📁 Session 隔离存储目录: {profile_dir}")
    print(f"🔑 目标登录邮箱: {email}")
    print("💡 说明: 原生 Chrome 不带任何自动化探针，100% 杜绝「此浏览器或应用可能不安全」")
    print("=" * 70)

    url = "https://accounts.google.com/ServiceLogin?continue=https://colab.research.google.com/"
    cmd_args = [str(chrome_path), f"--user-data-dir={profile_dir}"]
    if getattr(config, "PROXY_SERVER", None):
        cmd_args.append(f"--proxy-server={config.PROXY_SERVER}")
    cmd_args.append(url)

    from desktop_launcher import launch_on_default_desktop
    proc = launch_on_default_desktop(cmd_args)
    print(">>> 桌面真实 Chrome 窗口已弹出！")
    print(">>> 1. 如果是首次登录，请在窗口中输入密码或完成 2FA 验证（此原生窗口防 Google 拦截）。")
    print(">>> 2. 登录成功并进入 Colab 页面后，请【关闭该 Chrome 窗口】以保存凭据！")
    print(">>> 3. 关闭窗口后，系统将自动无缝接管并执行全流程自动化部署安装！\n")

    if and_deploy:
        print("[*] 正在等待 Chrome 登录窗口关闭以释放 Profile 锁...")
        try:
            proc.wait()
        except KeyboardInterrupt:
            print("\n[!] 用户中断了等待。")
            return

        print("✅ Chrome 窗口已关闭，登录会话已成功持久化落盘！")
        print("[*] 正在等待 Profile 锁完全释放...")
        wait_for_profile_unlocked(profile_dir)

        print("🚀 正在自动无缝进入 Colab 全流程自动化部署...\n")
        time.sleep(1)
        from profile_control import run_worker_task, load_control_config, get_merged_account_settings
        cfg = load_control_config()
        settings = get_merged_account_settings(cfg, email, {})
        run_worker_task(account, settings)


def main():
    parser = argparse.ArgumentParser(description="Google 账号密码自动登录与授权工具")
    parser.add_argument("--account", "-a", type=str, default=None, help="指定要登录授权的账号 ID (如 equation.2468@gmail.com)")
    parser.add_argument("--all", action="store_true", help="根据 accounts.json 自动登录所有未授权账号")
    parser.add_argument("--native", "-n", action="store_true", help="使用真实系统 Chrome 原生登录 (防 Google 安全拦截)")
    parser.add_argument("--deploy", "-d", action="store_true", default=True, help="登录完成后自动无缝触发全流程自动化部署安装 (默认开启)")
    parser.add_argument("--no-deploy", action="store_true", help="仅打开原生 Chrome 登录，关闭后不自动触发部署")
    parser.add_argument("--list", "-l", action="store_true", help="查看所有账号授权与密码配置状态")
    parser.add_argument("--headless", action="store_true", help="以无头模式尝试纯自动登录")
    args = parser.parse_args()

    accounts = get_configured_accounts()
    if not accounts:
        print("[!] 请先在 accounts.json 中配置您的账号信息与密码！")
        return

    if args.list:
        check_auth_status()
        return

    if args.all:
        for acc in accounts:
            if acc.get("enabled", True):
                login_and_capture(acc, headless=args.headless)
        check_auth_status()
        return

    # 读取 control.yml / control.json 默认参数
    ctrl_file = config.get_control_file() if hasattr(config, "get_control_file") else (config.BASE_DIR / "control.yml")
    target_from_cfg = None
    native_default = True
    if ctrl_file.exists():
        try:
            cdata = config.load_config(ctrl_file)
            g = cdata.get("global_settings", {})
            native_default = g.get("auto_open_browser", not g.get("headless", False))
            targets = cdata.get("target_accounts", [])
            if targets:
                target_from_cfg = targets[0]
        except Exception:
            pass

    use_account = args.account or target_from_cfg
    use_native = args.native or (native_default if not args.headless else False)

    if use_account and not args.list and not args.all:
        target_acc = next((a for a in accounts if a.get("email") == use_account or a.get("email", "").startswith(use_account)), None)
        if not target_acc:
            print(f"[!] 在 accounts.json 中未找到 [{use_account}] 对应的邮箱账号！")
            return
        if use_native:
            should_deploy = False if args.no_deploy else args.deploy
            open_native_chrome_login(target_acc, and_deploy=should_deploy)
        else:
            login_and_capture(target_acc, headless=args.headless)
        return

    # 默认展示列表并提供指引
    check_auth_status()
    print("\n💡 操作指南:")
    print("  1. 在 accounts.json 中填好各账号的 email 和 password")
    print("  2. 执行: python login_helper.py -a equation.2468@gmail.com -n  # 【推荐】启动原生 Chrome 窗口登录（永久免密、防 Google 拦截）")
    print("  3. 执行: python login_helper.py -a equation.2468@gmail.com     # 使用 Playwright 自动模式尝试登录")
    print("  4. 执行: python batch_deploy.py                               # 启动多账号 A100 批量调度与部署")


if __name__ == "__main__":
    main()
