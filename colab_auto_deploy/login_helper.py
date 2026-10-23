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
from typing import Dict, Any, Optional, List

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
    """读取 accounts.yml / accounts.json 中的所有账号列表 (复用 config 统一高速缓存)"""
    return config.get_configured_accounts()


def check_auth_status(accounts: Optional[List[Dict[str, Any]]] = None):
    """列出 accounts.yml / accounts.json 中所有账号的凭据与授权状态 (支持复用外部传入账号列表，避免重复读盘)"""
    if accounts is None:
        accounts = config.get_configured_accounts()
    print("=" * 70)
    print("📋 账号授权与密码配置概览:")
    if not accounts:
        print(f"  [!] {config.get_accounts_file().name} 中暂未配置任何账号。")
    default_hw = getattr(config, "DEFAULT_TARGET_HARDWARE", ["G4", "A100", "L4", "T4"])
    for acc in accounts:
        email = acc.get("email", "")
        is_saved = config.is_account_authenticated(email)
        pwd_set = "已填密码" if acc.get("password") else "未填密码"
        status_str = "✅ 已授权 (Session有效)" if is_saved else "⏳ 待登录授权 (需原生登录)"
        nb = acc.get("notebook_url", "").strip()
        dummy_keywords = ["SampleNotebookId", "sample", "example", "placeholder"]
        if nb and not any(k.lower() in nb.lower() for k in dummy_keywords):
            nb_status = f"专属笔记本: {nb[:42]}..."
        else:
            nb_status = "未绑定笔记本 (按代码文件自动新建部署)"

        hw = acc.get("target_hardware") or default_hw
        hw_str = "/".join(hw) if isinstance(hw, list) else str(hw)
        hr_str = "High-RAM:默认开启" if acc.get("high_ram", True) else "High-RAM:关闭"
        enabled_str = "启用" if acc.get("enabled", True) else "禁用"
        d_code = acc.get("deploy_code_file", "").strip()
        code_tag = f" | 专属代码:{Path(d_code).name}" if d_code else ""
        print(f"  • [{email}] [{pwd_set}] [{enabled_str}] -> {status_str} | GPU:{hw_str} | {hr_str}{code_tag} | {nb_status}")
    print("=" * 70)


def auto_fill_login(page: Page, account: Dict[str, Any]) -> bool:
    """自动在浏览器中执行 Google 账号密码登录交互 (支持账号选择、密码、辅助邮箱、TOTP 及跳过提示)"""
    email = account.get("email", "")
    password = account.get("password", "")
    recovery_email = account.get("recovery_email", "")
    totp_secret = account.get("totp_secret", "")

    if not email or not password:
        print(f"[!] 账号 [{email}] 未完整填写 email 或 password，请人工手动输入。")
        return False

    print(f"[*] 正在自动执行 Google 账号登录: {email} ...")
    try:
        # 0. 优先检查账号选择器 (accountchooser 页面，点击匹配的目标账号)
        try:
            acc_item = page.locator(f'div[data-email="{email}"], div[data-identifier="{email}"], li:has-text("{email}"), div[role="link"]:has-text("{email}")').first
            if acc_item.is_visible(timeout=2000):
                print(f"[*] 检测到历史账号列表，自动点击目标账号: {email} ...")
                acc_item.click()
                time.sleep(2)
        except Exception:
            pass

        # 1. 检查并输入邮箱
        try:
            email_input = page.locator('input[type="email"], #identifierId').first
            if email_input.is_visible(timeout=3000):
                curr_val = email_input.input_value().strip()
                if curr_val != email:
                    print(f"[*] 自动输入账号: {email} ...")
                    email_input.click()
                    time.sleep(0.2)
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
                curr_pwd = pwd_input.input_value()
                if curr_pwd != password:
                    print("[*] 自动输入密码并提交...")
                    pwd_input.click()
                    time.sleep(0.2)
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

        # 3. 检查辅助邮箱验证挑战 (Confirm recovery email)
        if recovery_email:
            try:
                rec_option = page.locator('div[data-challengetype="12"], div:has-text("确认您的辅助邮箱"), div:has-text("Confirm your recovery email")').first
                if rec_option.is_visible(timeout=3000):
                    print("[*] 触发辅助邮箱验证挑战，正在点击确认...")
                    rec_option.click()
                    time.sleep(2)

                rec_input = page.locator('input#knowledge-preregistered-email-response, input[name="knowledgePreregisteredEmailResponse"], input[type="email"]').first
                if rec_input.is_visible(timeout=3000):
                    curr_rec = rec_input.input_value().strip()
                    if curr_rec != recovery_email:
                        print(f"[*] 自动输入辅助邮箱: {recovery_email} ...")
                        rec_input.click()
                        time.sleep(0.2)
                        rec_input.fill(recovery_email)
                        time.sleep(0.5)
                        page.locator('button:has-text("下一步"), button:has-text("Next")').first.click()
                        time.sleep(3)
            except Exception:
                pass

        # 4. 检查 TOTP / 两步验证 (Google Authenticator)
        if totp_secret and pyotp:
            try:
                totp_input = page.locator('input#idvPin, input#totpPin, input[type="tel"][name="Pin"], input[name="totpPin"]').first
                if totp_input.is_visible(timeout=3000):
                    totp_code = pyotp.TOTP(totp_secret.replace(" ", "")).now()
                    print(f"[*] 检测到动态两步验证，自动填入 TOTP 验证码: {totp_code}")
                    totp_input.fill(totp_code)
                    time.sleep(0.5)
                    page.locator('button:has-text("下一步"), button:has-text("Next")').first.click()
                    time.sleep(3)
            except Exception:
                pass

        # 5. 忽略可选提示 (如「暂不添加地址」、「暂不设置密钥」等)
        for dismiss_text in ["以后再说", "暂不", "Not now", "Skip", "跳过"]:
            try:
                dismiss_btn = page.locator(f'button:has-text("{dismiss_text}"), span:has-text("{dismiss_text}")').first
                if dismiss_btn.is_visible(timeout=1500):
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
        print("[提示] 若遇到图形验证码或手机确认，请在弹出的浏览器中手动完成！")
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

    # 如果尚未登录授权，主动清理旧的被拦截或未认证 profile 缓存，确保纯净状态登录
    if not config.is_account_authenticated(email):
        config.clean_unauthenticated_profile(email)

    profile_dir.mkdir(parents=True, exist_ok=True)

    chrome_path = config.find_chrome_executable()
    if not chrome_path:
        print("[!] 未在系统找到 Google Chrome，将回退至 Playwright 模式...")
        return login_and_capture(account, headless=False)

    print("\n" + "=" * 70)
    print(f"🚀 [原生安全登录] 已调起真实 Google Chrome 独立环境: [{email}]")
    print(f"📁 Session 隔离存储目录: {profile_dir}")
    print(f"🔑 目标登录邮箱: {email}")
    if account.get("password"):
        print(f"🔑 配置文件已填密码: {account.get('password')}")
    print("💡 说明: 原生 Chrome 不带任何自动化探针，100% 杜绝「此浏览器或应用可能不安全」")
    print("=" * 70)

    url = f"https://accounts.google.com/ServiceLogin?continue=https://colab.research.google.com/&Email={email}"
    cmd_args = [str(chrome_path), f"--user-data-dir={profile_dir}"]
    if getattr(config, "PROXY_SERVER", None):
        cmd_args.append(f"--proxy-server={config.PROXY_SERVER}")
    cmd_args.append(url)

    pwd = account.get("password")
    if pwd:
        try:
            subprocess.run("clip", input=pwd.encode("gbk", errors="ignore"), check=True)
            print("📋 【自动复制】账号密码已自动复制到您的系统剪贴板！直接按 [Ctrl + V] 即可一键粘贴！")
        except Exception:
            pass

    from desktop_launcher import launch_on_default_desktop
    proc = launch_on_default_desktop(cmd_args)
    print(">>> 桌面真实 Chrome 窗口已弹出！")
    print(">>> 1. 邮箱已自动填入，在密码框直接 [Ctrl + V] 粘贴并回车。")
    print(">>> 2. 程序已开启【后台实时监听】：一旦成功进入 Colab 并写入凭据，程序将自动捕获并无缝接管！")
    print(">>> 3. 您也可以在登录成功后随时手动【关闭该 Chrome 窗口】。\n")

    # 循环监听登录状态
    login_success = False
    start_time = time.time()
    try:
        while proc.poll() is None:
            time.sleep(1.5)
            if config.is_account_authenticated(email):
                login_success = True
                print(f"\n🎉 成功检测到账号 [{email}] 登录成功 (已捕获核心会话凭据 SID)！")
                print("🔄 正在自动保存会话并继续后续流程...")
                time.sleep(2)
                try:
                    proc.terminate()
                except Exception:
                    pass
                break
            if time.time() - start_time > 600:
                print("\n[!] 登录等待超时 (10分钟)。")
                break
    except KeyboardInterrupt:
        print("\n[!] 用户中断了登录流程。")
        try:
            proc.terminate()
        except Exception:
            pass
        return

    wait_for_profile_unlocked(profile_dir)
    if not login_success:
        login_success = config.is_account_authenticated(email)

    if login_success:
        print(f"✅ 账号 [{email}] 登录凭据已成功持久化保存至: {profile_dir.name}/")
        if and_deploy:
            print("🚀 正在自动无缝进入 Colab 全流程自动化部署...\n")
            time.sleep(1)
            from profile_control import run_worker_task, load_control_config, get_merged_account_settings
            cfg = load_control_config()
            settings = get_merged_account_settings(cfg, email, {})
            run_worker_task(account, settings)
    else:
        print(f"⚠️ 账号 [{email}] 尚未完成完整登录授权 (未检测到有效的 Google 登录凭据)。")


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
        print(f"[!] 请先在 {config.get_accounts_file().name} 中配置您的账号信息与密码！")
        return

    if args.list:
        check_auth_status()
        return

    if args.all:
        for acc in accounts:
            if acc.get("enabled", True):
                if not config.is_account_authenticated(acc.get("email")):
                    open_native_chrome_login(acc, and_deploy=False)
                else:
                    print(f"✅ 账号 [{acc.get('email')}] 已处于有效授权状态，跳过重复登录。")
        check_auth_status()
        return

    # 读取 accounts.yml 控制参数
    ctrl_file = config.get_control_file() if hasattr(config, "get_control_file") else config.get_accounts_file()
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
