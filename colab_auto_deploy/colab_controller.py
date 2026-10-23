"""
Colab 自动化执行核心控制器 (Colab Automation Core Controller)
--------------------------------------------------------------------------------
功能：
1. 独占分配 codes.txt 中的路由 Code (绝不冲突)
2. 无头/可视化环境下加载 Google 登录态 (Profile/Cookies)
3. 智能检测笔记本是否存在：若不存在或为空，自动使用 control.json 指定的代码文件新建并部署
4. 自动化向 Colab 新建笔记本中注入多单元格执行代码 (克隆、下权重、启动ComfyUI+隧道)
5. 自动化配置 GPU 硬件加速器 (优先尝试配置 A100)
6. 自动化触发运行全部单元格 (Ctrl+F9)
7. 自动捕获并点击 Google Drive 挂载授权弹窗与安全警告
8. 实时监控提取控制台输出日志与 Cloudflare 隧道公网 URL
9. 自动注入心跳防闲置脚本保持长时间在线
10. 任务结束/退出/异常时自动释放占用的 Code 回池供复用
"""

import os
import sys
import re
import time
import socket
import shutil
import subprocess
import urllib.request
import logging
from pathlib import Path
from typing import Optional, Dict, Any, List, Union
from playwright.sync_api import sync_playwright, Page, BrowserContext

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    from playwright_stealth import stealth_sync
except ImportError:
    try:
        from playwright_stealth import Stealth
        stealth_sync = lambda p: Stealth().apply_stealth_sync(p)
    except ImportError:
        stealth_sync = None

import config
from code_pool import code_pool
import code_extractor
from desktop_launcher import launch_on_default_desktop, DesktopProcess
from login_helper import auto_fill_login

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S"
)
logger = logging.getLogger("ColabController")

# Google 登录检测选择器常量 (多处复用)
SIGN_IN_SELECTORS = [
    'a[href*="ServiceLogin"]',
    'button:has-text("Sign in")',
    'button:has-text("登录")',
    'md-text-button:has-text("Sign in")',
    'md-text-button:has-text("登录")',
    'mwc-dialog:has-text("登录")',
    'mwc-dialog:has-text("Sign in")',
    'div:has-text("需要登录 Google 账号")',
    'div:has-text("Google sign-in required")',
]
SIGN_IN_SELECTOR_STR = ", ".join(SIGN_IN_SELECTORS)

# 统一 Monaco 编辑器与 Shadow DOM 递归遍历 JS 辅助工具
JS_HELPERS = """
function getCellModels() {
    if (!window.monaco || !window.monaco.editor) return [];
    return window.monaco.editor.getModels().filter(m => {
        const lang = m.getLanguageId ? m.getLanguageId() : '';
        return (lang === 'notebook-python' || lang === 'python') && lang !== 'notebook-python-lsp';
    });
}
function walkShadow(root, fn) {
    if (!root) return null;
    const res = fn(root);
    if (res !== undefined && res !== null && res !== false) return res;
    const all = root.querySelectorAll ? root.querySelectorAll('*') : [];
    for (const el of all) {
        if (el.shadowRoot) {
            const r = walkShadow(el.shadowRoot, fn);
            if (r !== undefined && r !== null && r !== false) return r;
        }
    }
    return null;
}
"""

def update_account_notebook_url(email: str, notebook_url: str):
    """当新建笔记本成功后，自动将 URL 持久化到 accounts.yml / accounts.json 中，并 100% 完整保留文件原有注释与对齐格式"""
    try:
        acc_file = config.get_accounts_file()
        if not acc_file.exists() or not notebook_url or "#create=true" in notebook_url:
            return
        content = acc_file.read_text(encoding="utf-8")
        import re
        is_yaml = acc_file.suffix.lower() in [".yml", ".yaml"]
        delimiter = "- email:" if "- email:" in content else ('{"email":' if '{"email":' in content else None)

        def _format_yaml_line(raw_match):
            indent = raw_match.group(1) or "    "
            val = f'"{notebook_url}"'
            code_part = f'{indent}notebook_url: {val}'
            comment_part = raw_match.group(2).strip()
            padded = config.pad_to(code_part, 74)
            return f"{padded}{comment_part}"

        if delimiter:
            blocks = content.split(delimiter)
            new_blocks = []
            replaced = False
            for b in blocks:
                if not replaced and email in b:
                    if is_yaml and "notebook_url:" in b:
                        b = re.sub(r'([ \t]*)notebook_url:\s*["\']?[^"\'\r\n#]*["\']?\s*(#.*)', _format_yaml_line, b, count=1)
                        replaced = True
                    elif not is_yaml:
                        json_sub = r'("notebook_url":\s*")[^"]*(".*)'
                        if re.search(json_sub, b):
                            b = re.sub(json_sub, rf'\g<1>{notebook_url}\g<2>', b, count=1)
                            replaced = True
                new_blocks.append(b)
            if replaced:
                acc_file.write_text(delimiter.join(new_blocks), encoding="utf-8")
                logger.info(f"💾 已自动将新创建的笔记本 URL 持久化回 {acc_file.name}: {notebook_url}")
        else:
            if is_yaml:
                new_content = re.sub(r'([ \t]*)notebook_url:\s*["\']?[^"\'\r\n#]*["\']?\s*(#.*)', _format_yaml_line, content, count=1)
            else:
                sub_pattern = r'(notebook_url:\s*["\']?)[^"\'\r\n#]*(["\']?)(.*)'
                new_content = re.sub(sub_pattern, rf'\g<1>{notebook_url}\g<2>\g<3>', content, count=1)
            acc_file.write_text(new_content, encoding="utf-8")
            logger.info(f"💾 已自动将新创建的笔记本 URL 持久化回 {acc_file.name}: {notebook_url}")
    except Exception as e:
        logger.debug(f"持久化笔记本 URL 略过: {e}")


class ColabController:
    def __init__(
        self,
        email: str,
        notebook_url: Optional[str] = None,
        deploy_code_file: Optional[str] = None,
        target_hardware: Optional[Union[str, List[str]]] = None,
        high_ram: bool = True,
        code_strategy: str = "random",
        preferred_code: Optional[str] = None,
        headless: bool = True
    ):
        self.email = email
        self.account_id = email  # 保持向下兼容
        self.notebook_url = notebook_url.strip() if notebook_url else ""
        self.deploy_code_file = deploy_code_file or config.DEFAULT_DEPLOY_CODE_FILE
        
        # 显卡多选与回退优先级列表
        default_hw = getattr(config, "DEFAULT_TARGET_HARDWARE", ["G4", "A100", "L4", "T4"])
        raw_hw = target_hardware or default_hw
        if isinstance(raw_hw, list):
            self.target_hardware_list = [h.strip() for h in raw_hw if h]
        elif isinstance(raw_hw, str):
            self.target_hardware_list = [h.strip() for h in raw_hw.split(",") if h.strip()]
        else:
            self.target_hardware_list = list(default_hw)
        self.target_hardware = self.target_hardware_list[0] if self.target_hardware_list else "G4"

        self.high_ram = high_ram
        self.code_strategy = code_strategy
        self.preferred_code = preferred_code
        self.headless = headless
        self.profile_dir = config.PROFILES_DIR / email
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.playwright = None
        self.browser = None
        self.chrome_proc: Optional[Union[subprocess.Popen, DesktopProcess]] = None
        self.allocated_code: Optional[str] = None
        self.allocated_url: Optional[str] = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def is_notebook_missing(self) -> bool:
        """判定目标笔记本是否缺失、为空或为假占位符"""
        if not self.notebook_url:
            return True
        dummy_keywords = ["SampleNotebookId", "sample", "example", "placeholder", "your_notebook_here"]
        return any(kw.lower() in self.notebook_url.lower() for kw in dummy_keywords)

    def _ensure_profile_cookie_settings(self):
        """确保 Chrome Profile 允许第三方 Cookie，防止 Colab googleusercontent.com 输出沙箱报错"""
        try:
            default_dir = self.profile_dir / "Default"
            default_dir.mkdir(parents=True, exist_ok=True)
            pref_file = default_dir / "Preferences"
            prefs = {}
            if pref_file.exists():
                try:
                    prefs = json.loads(pref_file.read_text(encoding="utf-8"))
                except Exception:
                    prefs = {}

            profile = prefs.setdefault("profile", {})
            profile["cookie_controls_mode"] = 0  # 0: 允许所有第三方 Cookie

            content_settings = profile.setdefault("content_settings", {})
            exceptions = content_settings.setdefault("exceptions", {})
            cookies = exceptions.setdefault("cookies", {})

            # 明确为 Google Colab 与 googleusercontent 沙箱授权放行 Cookie
            for host_pattern in ["[*.]googleusercontent.com,*", "[*.]google.com,*", "https://colab.research.google.com:443,*"]:
                cookies[host_pattern] = {"setting": 1}

            pref_file.write_text(json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.debug(f"配置 Profile Cookie 策略略过: {e}")

    def start(self) -> bool:
        """从资源池获取独占 Code，启动浏览器并准备目标 Colab 笔记本"""
        # 1. 动态调节：从 codes.txt / code_pool_state.json 随机独占分配流量路由 Code (避开已占用的)
        self.allocated_code, self.allocated_url = code_pool.allocate(
            account_id=self.email,
            strategy=self.code_strategy,
            preferred_code=self.preferred_code
        )
        if not self.allocated_code:
            logger.error(f"❌ 账号 [{self.email}] 分配 Code 失败：所有 Cloudflare 路由 Code 均已被占用或池子耗尽！")
            return False

        if not self.allocated_url:
            self.allocated_url = f"https://{self.allocated_code}.{config.DEFAULT_DOMAIN}/?frontend=classic"

        logger.info(f"✅ 账号 [{self.email}] 成功动态分配到独占路由: [{self.allocated_code}] (策略: {self.code_strategy})")
        logger.info(f"🔗 预期访问地址: {self.allocated_url}")

        # 2. 检查并准备登录凭据目录
        if not self.profile_dir.exists():
            logger.info(f"账号 [{self.email}] 持久化会话目录不存在，自动创建: {self.profile_dir}")
            self.profile_dir.mkdir(parents=True, exist_ok=True)

        logger.info(f"正在准备账号 [{self.email}] 的浏览器环境 (Headless={self.headless})...")
        from login_helper import wait_for_profile_unlocked
        wait_for_profile_unlocked(self.profile_dir)

        # 寻找真实系统 Google Chrome 路径 (复用带单例缓存的全局查找)
        chrome_path = config.find_chrome_executable()

        # 智能防护：如果该笔记本 URL 与其他已配置账号完全相同且非空，判定为跨账号复制粘贴残留冲突
        if self.notebook_url and not self.is_notebook_missing():
            try:
                from login_helper import get_configured_accounts
                for acc in get_configured_accounts():
                    if acc.get("email") != self.email and acc.get("notebook_url", "").strip() == self.notebook_url:
                        logger.warning(
                            f"⚠️ 账号 [{self.email}] 的 notebook_url 与账号 [{acc.get('email')}] 完全相同！\n"
                            f"   由于 Google Drive 笔记本权限独立隔离，跨账号无法直接访问，已自动重置为空并触发新建专属笔记本！"
                        )
                        self.notebook_url = ""
                        break
            except Exception as e:
                logger.debug(f"检查重复笔记本 URL 略过: {e}")

        target_dest = self.notebook_url if not self.is_notebook_missing() else "https://colab.research.google.com/#create=true"
        init_target = f"https://accounts.google.com/ServiceLogin?continue={target_dest}"

        if not self.headless and chrome_path:
            # 原生 Chrome + CDP 模式：桌面直接弹出真实 Chrome 窗口，100% 杜绝 Google 安全拦截
            self._ensure_profile_cookie_settings()
            cdp_port = config.get_free_port()
            cmd = [
                str(chrome_path),
                f"--user-data-dir={self.profile_dir.resolve()}",
                f"--remote-debugging-port={cdp_port}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-blink-features=AutomationControlled",
                "--disable-features=TrackingProtection3pcd,ThirdPartyCookieDeprecation",
                "--window-size=1440,900"
            ]
            if getattr(config, "PROXY_SERVER", None):
                cmd.append(f"--proxy-server={config.PROXY_SERVER}")
            cmd.append(init_target)

            logger.info(f"🚀 已在桌面直接调起真实 Google Chrome 浏览器窗口 (CDP 调试端口: {cdp_port})")
            logger.info(f"🔗 正在加载入口: {init_target}")
            self.chrome_proc = launch_on_default_desktop(cmd)

            cdp_ready = False
            for _ in range(40):
                time.sleep(0.5)
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/version", timeout=1) as resp:
                        if resp.status == 200:
                            cdp_ready = True
                            break
                except Exception:
                    pass

            if not cdp_ready:
                logger.error("❌ 原生 Chrome CDP 调试接口连接超时失败！")
                self.release_code_resource()
                return False

            self.playwright = sync_playwright().start()
            self.browser = self.playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            if hasattr(self.chrome_proc, "focus"):
                self.chrome_proc.focus()
            self.context = self.browser.contexts[0]
            time.sleep(1.5)
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()

        else:
            # 无头或回退模式：使用 Playwright launch_persistent_context
            self.playwright = sync_playwright().start()
            proxy_config = {"server": config.PROXY_SERVER} if getattr(config, "PROXY_SERVER", None) else None
            launch_args = [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-infobars",
                "--window-size=1440,900"
            ]
            try:
                self.context = self.playwright.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    channel="chrome" if chrome_path else None,
                    headless=self.headless,
                    proxy=proxy_config,
                    ignore_default_args=["--enable-automation"],
                    args=launch_args,
                    viewport={"width": 1440, "height": 900}
                )
            except Exception as e:
                logger.debug(f"启动系统 Chrome 渠道失败 ({e})，使用 Chromium 引擎启动...")
                self.context = self.playwright.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=self.headless,
                    proxy=proxy_config,
                    ignore_default_args=["--enable-automation"],
                    args=launch_args,
                    viewport={"width": 1440, "height": 900}
                )
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            try:
                self.page.goto(init_target, timeout=config.PAGE_TIMEOUT_SEC * 1000, wait_until="load")
            except Exception:
                pass

        if stealth_sync:
            stealth_sync(self.page)

        # 3. 校验 Google 账号登录态
        logger.info(f"正在校验账号 [{self.email}] 的 Google 登录状态...")
        time.sleep(2)
        curr_url = self.page.url
        logger.info(f"当前页面 URL: {curr_url}")

        if "accounts.google.com" in curr_url or "ServiceLogin" in curr_url:
            logger.info(f"⚠️ 账号 [{self.email}] 尚未登录 Google，正在启动登录引导...")
            if not self._handle_login_redirect():
                self.release_code_resource()
                return False

        # 如果在 Colab 页面，检查页面内是否有 "Sign in" 或 "登录" 按钮/弹窗
        try:
            sign_in_btn = self.page.locator(SIGN_IN_SELECTOR_STR).first
            if sign_in_btn.is_visible():
                logger.info("⚠️ 检测到 Colab 提示未登录 Google，正在跳转登录入口...")
                self.page.goto(f"https://accounts.google.com/ServiceLogin?continue={init_target}", timeout=30000)
                if not self._handle_login_redirect():
                    self.release_code_resource()
                    return False
        except Exception:
            pass

        logger.info(f"✅ 账号 [{self.email}] Google 登录凭据有效！")

        # 4. 判断笔记本是否存在
        if self.is_notebook_missing():
            logger.info(f"⚠️ 账号 [{self.email}] 未指定有效笔记本 URL，触发从代码文件自动创建并部署！")
            logger.info(f"📄 指定代码部署文件: {self.deploy_code_file}")
            return self.create_and_populate_notebook()
        else:
            logger.info(f"正在导航至目标笔记本: {self.notebook_url}")
            if self.page.url != self.notebook_url:
                try:
                    self.page.goto(self.notebook_url, timeout=config.PAGE_TIMEOUT_SEC * 1000, wait_until="load")
                    time.sleep(5)
                except Exception as e:
                    logger.warning(f"打开指定笔记本发生异常: {e}，将自动切换至通过代码文件新建部署！")
                    return self.create_and_populate_notebook()

            if "accounts.google.com" in self.page.url:
                if not self._handle_login_redirect():
                    self.release_code_resource()
                    return False

            if self._check_notebook_not_found():
                logger.warning(f"检测到笔记本页面无法打开 (404/文件不存在/无访问权限)，自动清空旧 URL 并切换至新建专属笔记本！")
                self.notebook_url = ""
                return self.create_and_populate_notebook()

            logger.info("已成功进入现有 Colab 笔记本页面！")
            # 优先配置硬件加速器 (先选择 GPU 与 High-RAM，再部署同步代码)
            logger.info("⚡ [执行顺序] 先配置 GPU 硬件加速器，再校准同步部署代码...")
            self.check_and_set_hardware_accelerator(targets=self.target_hardware_list, high_ram=self.high_ram)
            time.sleep(1)

            # 自动同步并校准现有笔记本单元格，确保与部署文档 100% 对齐且无格式错误
            self.sync_existing_notebook_cells()
            return True

    def _try_step_fill_login(self, page: Page, account: Dict[str, Any]) -> bool:
        """复用 login_helper.auto_fill_login 通用登录交互逻辑，消除冗余代码"""
        return auto_fill_login(page, account)


    def _handle_login_redirect(self) -> bool:
        """处理跳转到 Google 登录页面的逻辑 (避免在 CDP 调试模式下直接操作 Google Accounts 触发安全拦截)"""
        logger.info(f"检测到账号 [{self.email}] 尚未登录或登录态过期...")
        print("\n" + "=" * 70)
        print(f"⚠️ 检测到账号 [{self.email}] Google 登录凭据缺失或已失效！")
        print("💡 说明: Google 登录页面会检测并拦截 CDP 调试端口 (提示「此浏览器或应用可能不安全」)")
        print("🚀 系统正在自动安全关闭调试窗口，并切换至【原生安全 Chrome 窗口】为您完成登录授权...")
        print("=" * 70 + "\n")

        # 安全关闭当前的 CDP 浏览器实例，释放 profile 锁
        self.close(keep_chrome=False, release_code=False)

        from login_helper import open_native_chrome_login, get_configured_accounts
        accounts = get_configured_accounts()
        target_acc = next((a for a in accounts if a.get("email") == self.email), {"email": self.email})

        open_native_chrome_login(target_acc, and_deploy=False)

        if config.is_account_authenticated(self.email):
            logger.info(f"✅ 账号 [{self.email}] 原生安全登录成功！正在重新启动 Colab 自动化部署...")
            return self.start()
        else:
            logger.error(f"❌ 账号 [{self.email}] 未完成安全登录授权！")
            return False

    def _check_notebook_not_found(self) -> bool:
        """检查当前页面是否提示笔记本不存在、404 或无访问权限 (例如跨账号私有笔记本未授权/显示 You need access)"""
        try:
            curr_url = (self.page.url or "").lower()

            # 1. 检查是否重定向到 Google Drive 权限申请或预览页面
            if "drive.google.com" in curr_url and ("view" in curr_url or "request" in curr_url or "access" in curr_url or "folders" in curr_url):
                logger.warning(f"⚠️ 当前页面停留在 Google Drive 而非 Colab 笔记本 (跨账号私有文件或未授权): {self.page.url}")
                return True

            # 2. 检查页面中是否存在权限申请按钮 (例如 You need access / Request access / 请求访问权限)
            try:
                req_btn = self.page.locator('button:has-text("Request access"), button:has-text("请求访问权限")').first
                if req_btn.count() > 0 and req_btn.is_visible():
                    logger.warning("⚠️ 检测到页面包含「Request access / 请求访问权限」申请按钮，当前账号无权打开此笔记本！")
                    return True
            except Exception:
                pass

            # 3. 检查页面文本特征
            body_text = self.page.inner_text("body", timeout=3000)
            missing_or_forbidden_signals = [
                # 404 / 文件不存在
                "找不到笔记本",
                "无法打开笔记本",
                "Google 云端硬盘中的文件不存在",
                "Notebook not found",
                "File does not exist",
                "404 Not Found",
                "The requested URL was not found",
                # 权限不足 / 跨账号私有文件拦截
                "You need access",
                "Request access",
                "switch to an account with access",
                "您需要访问权限",
                "请求访问权限",
                "或者切换到拥有访问权限的帐号",
                "切换到有访问权限的账号",
                "Access denied",
                "Permission denied",
                "未授权访问"
            ]
            for sig in missing_or_forbidden_signals:
                if sig.lower() in body_text.lower():
                    logger.warning(f"⚠️ 检测到笔记本页面无法打开或权限不足信号: [{sig}]")
                    return True
        except Exception:
            pass
        return False

    def sync_existing_notebook_cells(self) -> bool:
        """
        同步并校准现有笔记本单元格代码，确保与部署文档保持 100% 纯净与对齐。
        若发现旧单元格存在缩进错乱、多余或缺失，通过 Monaco Model API 直接精确覆写修正，并在单元格不足时自动补齐。
        """
        try:
            code_file_path = code_extractor.resolve_code_file_path(self.deploy_code_file)
            cells = code_extractor.extract_code_cells(code_file_path, token_override=self.allocated_code)
            logger.info(f"正在校验现有笔记本代码单元格 (目标源: {code_file_path.name}, 共 {len(cells)} 个核心步骤)...")
            time.sleep(3)

            # 1. 检查当前笔记本存在的有效代码单元格模型数量
            current_cell_count = self.page.evaluate(f"""() => {{
                {JS_HELPERS}
                return getCellModels().length;
            }}""")

            # 2. 若现有单元格不足，自动在末尾添加代码单元格补齐
            if current_cell_count < len(cells):
                needed = len(cells) - current_cell_count
                logger.info(f"现有代码单元格数量 ({current_cell_count}) 小于所需步骤数 ({len(cells)})，自动补齐新增 {needed} 个代码单元格...")
                for _ in range(needed):
                    try:
                        self.page.click("body")
                        time.sleep(0.5)
                        self.page.keyboard.press("Control+m")
                        self.page.keyboard.press("b")
                        time.sleep(2)
                    except Exception as e:
                        logger.warning(f"快捷键增加单元格异常: {e}")

            # 3. 通过 Monaco Model API 同步并覆写各单元格代码
            res = self.page.evaluate(f"""(cells) => {{
                {JS_HELPERS}
                const cellModels = getCellModels();
                if (cellModels.length === 0) return {{ success: false, reason: 'no_cell_models' }};

                let updated = 0;
                for (let i = 0; i < cellModels.length; i++) {{
                    if (i < cells.length) {{
                        if (cellModels[i].getValue().trim() !== cells[i].code.trim()) {{
                            cellModels[i].setValue(cells[i].code);
                            updated++;
                        }}
                    }} else {{
                        if (cellModels[i].getValue().trim() !== '# 该单元格已自动清理') {{
                            cellModels[i].setValue('# 该单元格已自动清理');
                            updated++;
                        }}
                    }}
                }}
                return {{ success: true, total: cellModels.length, updated: updated }};
            }}""", cells)

            if res.get("success"):
                if res.get("updated", 0) > 0 or current_cell_count < len(cells):
                    logger.info(f"✅ 成功校准并同步现有笔记本中 {res.get('updated', 0)} 个代码单元格 (已持久化保存)！")
                    self.page.keyboard.press("Control+s")
                    time.sleep(2)
                else:
                    logger.info("ℹ️ 现有笔记本代码单元格已与部署文档完全一致，格式标准无语法异常。")
                return True
            else:
                logger.debug(f"通过 Monaco 同步现有单元格状态: {res}")
                return False
        except Exception as e:
            logger.warning(f"同步校准现有笔记本单元格时遇到异常: {e}")
            return False

    def create_and_populate_notebook(self) -> bool:
        """
        核心方法：当笔记本不存在时，新建 Colab 空白笔记本，并从代码文件中解析注入全部部署单元格
        """
        logger.info("=" * 65)
        logger.info("🛠️  开始执行【新建空白笔记本并自动注入代码】流程...")
        logger.info(f"   代码源文件: {self.deploy_code_file}")
        logger.info("=" * 65)

        # 1. 解析目标代码文件并动态注入分配的独占路由 Code
        code_file_path = code_extractor.resolve_code_file_path(self.deploy_code_file)
        if not code_file_path.exists():
            logger.error(f"❌ 找不到指定的部署代码文件: {code_file_path}")
            self.release_code_resource()
            return False

        try:
            cells = code_extractor.extract_code_cells(code_file_path, token_override=self.allocated_code)
            logger.info(f"成功从 [{code_file_path.name}] 提取出 {len(cells)} 个核心部署单元格 (已注入专属路由: {self.allocated_code})")
        except Exception as e:
            logger.error(f"❌ 提取代码单元格失败: {e}")
            self.release_code_resource()
            return False

        # 2. 导出备份 Jupyter Notebook (.ipynb)
        try:
            ipynb_path = code_extractor.generate_ipynb_file(code_file_path)
            logger.info(f"已同步生成本地规范笔记本: {ipynb_path.name}")
        except Exception as e:
            logger.debug(f"生成本地 ipynb 备份略过: {e}")

        # 3. 打开 Colab 新建笔记本页面
        create_url = "https://colab.research.google.com/#create=true"
        if "#create=true" not in self.page.url:
            logger.info(f"正在导航至 Colab 创建入口: {create_url}")
            self.page.goto(create_url, timeout=config.PAGE_TIMEOUT_SEC * 1000, wait_until="load")

        # 循环等待全新笔记本就绪，同时持续监测是否弹出 Google 登录要求
        is_ready = False
        for wait_i in range(40):
            time.sleep(1)
            curr_url = self.page.url
            title = self.page.title() or ""

            # 检查是否重定向至 accounts.google.com
            if "accounts.google.com" in curr_url:
                logger.info("检测到重定向至 Google 登录页面...")
                if not self._handle_login_redirect():
                    self.release_code_resource()
                    return False
                self.page.goto(create_url, timeout=config.PAGE_TIMEOUT_SEC * 1000, wait_until="load")
                continue

            # 检查是否弹出 Google sign-in required / 登录 拦截
            try:
                modal_btn = self.page.locator('mwc-dialog md-text-button, md-text-button[slot="primaryAction"], ' + SIGN_IN_SELECTOR_STR).first
                if modal_btn.count() > 0 and (modal_btn.is_visible() or self.page.locator('mwc-dialog').count() > 0):
                    logger.info("⚠️ 检测到当前尚未登录 Google 账号 (Colab 提示需登录)！")
                    if not self.headless:
                        logger.info(">>> 桌面窗口正在自动跳转 Google 登录，请在窗口中登录您的 Google 账号...")
                        try:
                            modal_btn.click(timeout=3000)
                        except Exception:
                            self.page.goto(f"https://accounts.google.com/ServiceLogin?continue={create_url}", timeout=30000)
                        time.sleep(2)
                        if not self._handle_login_redirect():
                            self.release_code_resource()
                            return False
                        self.page.goto(create_url, timeout=config.PAGE_TIMEOUT_SEC * 1000, wait_until="load")
                        continue
                    else:
                        logger.error("无头模式下无法进行人工登录确认，请在 control.json 中设置 headless: false！")
                        self.release_code_resource()
                        return False
            except Exception:
                pass

            # 检查笔记本或编辑器是否就绪 (已生成有效 Drive 实例且脱离 #create=true)
            if "colab.research.google.com/drive/" in curr_url and "#create=true" not in curr_url:
                is_ready = True
                break
            if ("Untitled" in title or self.page.locator('div.view-lines, div.monaco-editor, colab-cell').first.is_visible()) and "#create=true" not in curr_url:
                is_ready = True
                break

        if not is_ready:
            logger.error(f"❌ 等待全新笔记本就绪超时 (当前 URL: {self.page.url})！")
            self.release_code_resource()
            return False

        self.notebook_url = self.page.url
        logger.info(f"✅ 全新笔记本已成功创建并就绪！当前页面 URL: {self.notebook_url}")
        update_account_notebook_url(self.email, self.notebook_url)
        time.sleep(2)

        # 4. 【执行顺序】在注入部署代码前，优先锁定并切换至 GPU 运行时
        logger.info("⚡ [执行顺序] 先配置 GPU 硬件加速器，再写入部署代码单元格...")
        self.check_and_set_hardware_accelerator(targets=self.target_hardware_list, high_ram=self.high_ram)
        time.sleep(1)

        # 5. 向笔记本中注入各个代码单元格
        inject_ok = self._inject_cells_into_editor(cells)
        if not inject_ok:
            logger.error("❌ 向 Colab 单元格注入代码失败！")
            self.release_code_resource()
            return False

        logger.info("🎉 所有部署单元格已成功写入 Colab 笔记本！")
        return True

    def _inject_cells_into_editor(self, cells: List[Dict[str, Any]]) -> bool:
        """向 Colab 页面编辑器中填入各单元格代码，绝对防止 Monaco Editor 智能缩进累加或代码截断"""
        if not cells:
            logger.warning("单元格列表为空，无需写入。")
            return True

        logger.info(f"正在向页面注入 {len(cells)} 个执行单元格...")
        time.sleep(2)

        # 点击页面主体确保获取焦点
        try:
            self.page.click("body")
            time.sleep(1)
        except Exception:
            pass

        def set_editor_code(model_idx: int, code_str: str) -> bool:
            # 策略 1: 直接使用 Monaco Model API 赋值 (100% 原版缩进，0 延迟，0 截断)
            try:
                ok = self.page.evaluate(f"""({{idx, code}}) => {{
                    {JS_HELPERS}
                    const cellModels = getCellModels();
                    if (cellModels[idx]) {{
                        cellModels[idx].setValue(code);
                        return true;
                    }}
                    return false;
                }}""", {"idx": model_idx, "code": code_str})
                if ok:
                    return True
            except Exception:
                pass

            # 策略 2: 剪贴板写入并粘贴 (Monaco 粘贴模式不产生智能缩进累加)
            try:
                self.page.evaluate("text => navigator.clipboard.writeText(text)", code_str)
                time.sleep(0.1)
                self.page.keyboard.press("Control+a")
                time.sleep(0.1)
                self.page.keyboard.press("Control+v")
                time.sleep(0.3)
                return True
            except Exception as e:
                logger.warning(f"写入单元格异常: {e}")
                return False

        # 优先尝试多单元格依次写入
        try:
            # 1. 写入第 1 个已有单元格
            first_cell = self.page.locator('div.view-lines, div.monaco-editor, div.cell.code, colab-cell').first
            first_cell.click()
            time.sleep(0.5)

            set_editor_code(0, cells[0]["code"])
            logger.info(f"  ✓ 成功注入 [单元格 1]: {cells[0]['title']} ({len(cells[0]['code'].splitlines())} 行)")
            time.sleep(1)

            # 2. 依次添加并写入后续单元格
            for idx, c in enumerate(cells[1:], start=2):
                added = False
                add_btn = self.page.locator('colab-run-button:has-text("代码"), paper-button:has-text("代码"), button:has-text("代码"), button:has-text("Code"), #toolbar-add-code, div[id*="add-code"]').first
                if add_btn.is_visible():
                    add_btn.click()
                    added = True
                    time.sleep(1)

                if not added:
                    self.page.keyboard.press("Escape")
                    time.sleep(0.5)
                    self.page.keyboard.press("b")
                    time.sleep(1)

                set_editor_code(idx - 1, c["code"])
                logger.info(f"  ✓ 成功注入 [单元格 {idx}]: {c['title']} ({len(c['code'].splitlines())} 行)")
                time.sleep(1)

            self.page.keyboard.press("Control+s")
            time.sleep(1)
            return True

        except Exception as e:
            logger.warning(f"多单元格逐个写入遇到异常: {e}，正在切换为「合并单单元格」高容错写入模式...")
            return self._inject_combined_cells(cells)

    def _inject_combined_cells(self, cells: List[Dict[str, Any]]) -> bool:
        """兜底容错：将所有提取出的单元格合并为单个超级部署代码块并通过剪贴板无损注入"""
        try:
            combined_parts = []
            for i, c in enumerate(cells, start=1):
                header = f"\n# {'=' * 65}\n# 步骤 {i}: {c['title']}\n# {'=' * 65}\n"
                combined_parts.append(header + c["code"])

            full_script = "\n".join(combined_parts)

            # 优先通过 Monaco Model 直接赋值
            try:
                ok = self.page.evaluate(f"""(code) => {{
                    {JS_HELPERS}
                    const cellModels = getCellModels();
                    if (cellModels.length > 0) {{
                        cellModels[0].setValue(code);
                        return true;
                    }}
                    return false;
                }}""", full_script)
                if ok:
                    logger.info(f"✅ 成功通过 Monaco API 将合并脚本直接注入单元格 (共 {len(full_script.splitlines())} 行代码)！")
                    self.page.keyboard.press("Control+s")
                    time.sleep(1)
                    return True
            except Exception:
                pass

            # 剪贴板粘贴降级
            cell_loc = self.page.locator('div.view-lines, div.monaco-editor, div.cell.code, colab-cell').first
            cell_loc.click()
            time.sleep(0.5)
            self.page.evaluate("text => navigator.clipboard.writeText(text)", full_script)
            time.sleep(0.1)
            self.page.keyboard.press("Control+a")
            time.sleep(0.1)
            self.page.keyboard.press("Control+v")
            logger.info(f"✅ 成功通过剪贴板无损粘贴将所有步骤注入单元格 (共 {len(full_script.splitlines())} 行代码)！")
            time.sleep(1)
            self.page.keyboard.press("Control+s")
            time.sleep(1)
            return True
        except Exception as ex:
            logger.error(f"合并写入模式仍发生异常: {ex}")
            return False

    def ensure_colab_page(self):
        """确保 self.page 始终指向真正的 Colab 笔记本页面，防止被新开标签页 (如 ComfyUI 前端) 冲掉"""
        if self.page and not self.page.is_closed():
            try:
                if "colab.research.google.com" in (self.page.url or ""):
                    return self.page
            except Exception:
                pass
        if self.context:
            for p in self.context.pages:
                try:
                    if not p.is_closed() and "colab.research.google.com" in (p.url or ""):
                        self.page = p
                        return p
                except Exception:
                    pass
        return self.page


    def detect_actual_hardware_from_page(self) -> Dict[str, Any]:
        """
        100% 从 Colab 页面底层真实的 DOM / Shadow DOM (<colab-usage-display>, <colab-paid-resources>)
        实时提取真实的 GPU 显存、GPU 型号、系统 RAM 规格、磁盘空间以及计算单元额度状态。
        彻底杜绝依据配置文件或候选列表的盲目臆断，真实还原 Colab 运行时环境。
        """
        self.ensure_colab_page()
        for attempt in range(4):
            try:
                hw_info = self.page.evaluate("""() => {
                    const result = {
                        gpu_name: 'Unknown',
                        gpu_vram_total_gb: 0,
                        gpu_vram_used_gb: 0,
                        system_ram_total_gb: 0,
                        system_ram_used_gb: 0,
                        disk_total_gb: 0,
                        disk_used_gb: 0,
                        compute_units_status: '计算单元正常',
                        has_compute_units: true,
                        is_downgraded: false,
                        raw_hardware_label: ''
                    };

                    // 1. 检查 colab-usage-display 内部真实指标
                    const usageEl = document.querySelector('colab-usage-display');
                    if (usageEl && usageEl.shadowRoot) {
                        const labelEl = usageEl.shadowRoot.querySelector('.label');
                        if (labelEl) result.raw_hardware_label = (labelEl.innerText || labelEl.textContent || '').trim();

                        const sparks = usageEl.shadowRoot.querySelectorAll('colab-usage-sparkline');
                        sparks.forEach(s => {
                            const label = (s.getAttribute('label') || '').trim();
                            const sRoot = s.shadowRoot;
                            if (sRoot) {
                                const cur = (sRoot.querySelector('.current')?.innerText || sRoot.textContent || '').trim();
                                const match = cur.match(/([0-9.]+)\s*\/\s*([0-9.]+)\s*GB/i);
                                if (match) {
                                    const used = parseFloat(match[1]);
                                    const total = parseFloat(match[2]);
                                    if (label.includes('GPU') || s.classList.contains('gpu-ram')) {
                                        result.gpu_vram_used_gb = used;
                                        result.gpu_vram_total_gb = total;
                                    } else if (label.includes('RAM') || s.classList.contains('ram')) {
                                        result.system_ram_used_gb = used;
                                        result.system_ram_total_gb = total;
                                    } else if (label.includes('磁盘') || label.includes('Disk') || s.classList.contains('disks')) {
                                        result.disk_used_gb = used;
                                        result.disk_total_gb = total;
                                    }
                                }
                            }
                        });
                    }

                    // 2. 根据真实 GPU 显存容量或标签判定真实显卡型号
                    if (result.raw_hardware_label) {
                        const lbl = result.raw_hardware_label.toUpperCase();
                        if (lbl.includes('G4')) result.gpu_name = 'NVIDIA G4';
                        else if (lbl.includes('A100')) result.gpu_name = 'NVIDIA A100';
                        else if (lbl.includes('L4')) result.gpu_name = 'NVIDIA L4';
                        else if (lbl.includes('T4')) result.gpu_name = 'Tesla T4';
                    }
                    if (result.gpu_name === 'Unknown') {
                        const vram = result.gpu_vram_total_gb;
                        if (vram >= 75.0) {
                            result.gpu_name = 'NVIDIA A100-SXM4-80GB';
                        } else if (vram >= 38.0) {
                            result.gpu_name = 'NVIDIA A100-SXM4-40GB';
                        } else if (vram >= 20.0) {
                            result.gpu_name = 'NVIDIA L4 (24GB)';
                        } else if (vram >= 14.0) {
                            result.gpu_name = 'Tesla T4 (15GB/16GB)';
                        } else if (vram > 0) {
                            result.gpu_name = `其他 GPU (${vram} GB)`;
                        } else {
                            result.gpu_name = 'CPU 纯计算实例 (无 GPU)';
                        }
                    }

                    // 3. 检查 colab-paid-resources 及全局提示信息判定额度真实状态
                    const paidEl = document.querySelector('colab-paid-resources');
                    let paidText = '';
                    if (paidEl && paidEl.shadowRoot) {
                        paidText = (paidEl.shadowRoot.innerText || paidEl.shadowRoot.textContent || '');
                    }
                    const bodyText = document.body ? (document.body.innerText || '') : '';
                    if (paidText.includes('没有可用的计算单元') || paidText.includes('no available compute units') ||
                        bodyText.includes('您目前没有可用的计算单元') || bodyText.includes('没有可用的计算单元')) {
                        result.has_compute_units = false;
                        result.is_downgraded = true;
                        result.compute_units_status = '⚠️ 0 计算单元 (额度已耗尽，已触发 Colab 降级为免费资源)';
                    } else if (paidText.includes('Colab Pro') || bodyText.includes('您已订阅“Colab Pro”')) {
                        result.compute_units_status = '✅ 计算单元正常 (Colab Pro)';
                    }

                    return result;
                }""")
                if hw_info and (hw_info.get("gpu_vram_total_gb", 0) > 0 or hw_info.get("system_ram_total_gb", 0) > 0):
                    self.actual_hardware = hw_info
                    return hw_info
            except Exception as e:
                logger.debug(f"提取真实硬件信息略过 (尝试 {attempt+1}): {e}")
            time.sleep(1)

        return getattr(self, "actual_hardware", {})

    def check_and_set_hardware_accelerator(
        self,
        targets: Optional[Union[str, List[str]]] = None,
        high_ram: Optional[bool] = None,
        force: bool = False
    ) -> bool:
        """
        检查并配置硬件加速器 (支持多显卡候选列表优先级回退) 及 High-RAM 高内存选项。
        若指定了多个显卡 (如 ['A100', 'L4', 'T4'])，按顺序优先尝试，若前序显卡置灰/配额不足则自动回退选后序。
        若 High-RAM 存在且可选，默认自动勾选开启。
        """
        self.ensure_colab_page()
        if not force and getattr(self, "_hardware_already_set", False):
            logger.info(f"ℹ️ 硬件加速器此前已配置就绪: [{getattr(self, 'selected_hardware', self.target_hardware)} GPU]，跳过重复弹窗。")
            return True
        if targets is None:
            candidates = self.target_hardware_list
        elif isinstance(targets, list):
            candidates = [t.strip() for t in targets if t]
        elif isinstance(targets, str):
            candidates = [t.strip() for t in targets.split(",") if t.strip()]
        else:
            candidates = getattr(config, "DEFAULT_TARGET_HARDWARE", ["G4", "A100", "L4", "T4"])

        enable_high_ram = self.high_ram if high_ram is None else high_ram

        logger.info(f"正在配置运行时硬件环境 (候选 GPU 优先级: {candidates} | 期望 High-RAM: {enable_high_ram})...")

        try:
            # 1. 打开「更改运行时类型」对话框
            runtime_menu = self.page.locator('div[id="runtime-menu-button"], div.goog-inline-block:has-text("运行时"), div.goog-inline-block:has-text("Runtime")').first
            if not runtime_menu.is_visible():
                logger.info("未发现运行时菜单栏，使用当前默认运行时配置。")
                return True

            runtime_menu.click()
            time.sleep(1)

            change_type_item = self.page.locator('div.goog-menuitem-content:has-text("更改运行时类型"), div.goog-menuitem-content:has-text("Change runtime type"), [command="change-runtime-type"]').first
            if not change_type_item.is_visible():
                logger.info("未发现更改运行时类型菜单项，保持当前默认配置。")
                return True

            change_type_item.click()
            time.sleep(2)

            # 2. 真实穿透 Shadow DOM 分析「更改运行时类型」对话框中各个选项的可选性与选中状态
            eval_info = self.page.evaluate("""(candidates) => {
                // 1. 穿透定位包含硬件加速器选项的根节点 (colab-runtime-attributes-selector 的 shadowRoot)
                function findAcceleratorRoot() {
                    const selectorEl = document.querySelector('colab-runtime-attributes-selector');
                    if (selectorEl && selectorEl.shadowRoot) {
                        return selectorEl.shadowRoot;
                    }
                    // 兜底递归寻找包含 mwc-formfield 或 mwc-radio 的 ShadowRoot
                    function walk(r) {
                        if (!r) return null;
                        if (r.querySelector && r.querySelector('mwc-formfield, mwc-radio, md-radio')) return r;
                        const all = r.querySelectorAll ? r.querySelectorAll('*') : [];
                        for (const el of all) {
                            if (el.shadowRoot) {
                                const res = walk(el.shadowRoot);
                                if (res) return res;
                            }
                        }
                        return null;
                    }
                    const found = walk(document.body);
                    if (found) return found;

                    const dialog = document.querySelector('mwc-dialog, div[role="dialog"]');
                    return dialog || document.body;
                }

                const root = findAcceleratorRoot();
                if (!root) return { success: false, reason: 'dialog_not_found' };

                // 2. 提取所有加速器选项：优先 mwc-formfield，兼顾常规 radios
                const formfields = Array.from(root.querySelectorAll('mwc-formfield'));
                const options = [];

                if (formfields.length > 0) {
                    for (const ff of formfields) {
                        const labelText = (ff.getAttribute('label') || ff.innerText || ff.textContent || '').trim();
                        const radio = ff.querySelector('mwc-radio, md-radio, input[type="radio"]');
                        const value = radio ? (radio.getAttribute('value') || radio.value || '').trim() : '';
                        const fullText = `${labelText} ${value}`.trim();

                        const isSelfDisabled = ff.hasAttribute('disabled') || ff.disabled || (radio && (radio.hasAttribute('disabled') || radio.disabled || radio.getAttribute('aria-disabled') === 'true'));
                        const isChecked = !!(radio && (radio.hasAttribute('checked') || radio.checked || radio.getAttribute('aria-checked') === 'true'));

                        options.push({
                            text: fullText,
                            label: labelText,
                            value: value,
                            isDisabled: !!isSelfDisabled,
                            isChecked: isChecked
                        });
                    }
                } else {
                    const radios = Array.from(root.querySelectorAll('md-radio, [role="radio"], input[type="radio"], mwc-radio'));
                    for (const r of radios) {
                        const parentLabel = r.closest('label') || r.closest('mwc-formfield') || r.parentElement;
                        const labelText = parentLabel ? (parentLabel.getAttribute('label') || parentLabel.innerText || '').trim() : '';
                        const ariaLabel = (r.getAttribute('aria-label') || '').trim();
                        const value = (r.getAttribute('value') || r.value || '').trim();
                        const fullText = `${labelText} ${ariaLabel} ${value}`.trim();

                        const isDisabled = !!(r.disabled || r.hasAttribute('disabled') || r.getAttribute('aria-disabled') === 'true');
                        const isChecked = !!(r.checked || r.hasAttribute('checked') || r.getAttribute('aria-checked') === 'true');

                        options.push({
                            text: fullText,
                            label: labelText,
                            value: value,
                            isDisabled: isDisabled,
                            isChecked: isChecked
                        });
                    }
                }

                // 检查当前已选中的项目
                const currentlyChecked = options.find(o => o.isChecked);

                // 判定首选可用硬件
                let chosenKey = null;
                for (const cand of candidates) {
                    const match = options.find(o => 
                        o.text.toUpperCase().includes(cand.toUpperCase()) || 
                        (o.label && o.label.toUpperCase().includes(cand.toUpperCase())) ||
                        (o.value && o.value.toUpperCase().includes(cand.toUpperCase()))
                    );
                    if (match) {
                        if (match.isDisabled) {
                            continue;
                        }
                        chosenKey = cand;
                        break;
                    }
                }

                // 若候选列表显卡皆不可选，但当前已有可用 GPU 选中 (如 T4)
                if (!chosenKey && currentlyChecked && !currentlyChecked.isDisabled) {
                    for (const cand of ['G4', 'T4', 'L4', 'A100', 'CPU']) {
                        if (currentlyChecked.text.toUpperCase().includes(cand) || (currentlyChecked.label && currentlyChecked.label.toUpperCase().includes(cand))) {
                            chosenKey = cand;
                            break;
                        }
                    }
                }

                return {
                    success: true,
                    options: options,
                    chosenKey: chosenKey,
                    currentlyChecked: currentlyChecked ? (currentlyChecked.label || currentlyChecked.text) : ''
                };
            }""", candidates)

            if eval_info and eval_info.get("success"):
                options = eval_info.get("options", [])
                chosen_key = eval_info.get("chosenKey")

                # 输出各显卡在页面上的真实可选情况
                for opt in options:
                    state_desc = "已选中" if opt["isChecked"] else ("⛔ 已置灰禁用(额度不足)" if opt["isDisabled"] else "可选")
                    logger.info(f"  • [页面硬件选项] {opt['label'] or opt['text']} => {state_desc}")

                if not hasattr(self, "actual_hardware") or not self.actual_hardware:
                    self.actual_hardware = {}

                if chosen_key:
                    self.target_hardware = chosen_key
                    self.selected_hardware = chosen_key
                    # 检查是否降级
                    if candidates and chosen_key != candidates[0]:
                        msg = f"⚠️ [显卡真实性告警] 期望申请的显卡 [{candidates[0]} GPU] 已被 Colab 置灰禁用 (账户无付费算力额度)，自动按优先级回退选定: [{chosen_key} GPU]"
                        logger.warning(msg)
                        print(f"\n{msg}\n", flush=True)
                        self.actual_hardware["has_compute_units"] = False
                        self.actual_hardware["is_downgraded"] = True
                        self.actual_hardware["compute_units_status"] = "⚠️ 0 计算单元 (额度已耗尽，已触发 Colab 降级为免费 T4 资源)"
                        if chosen_key == "T4":
                            self.actual_hardware["gpu_name"] = "Tesla T4 (15GB/16GB)"
                            self.actual_hardware["gpu_vram_total_gb"] = 15.0

                    # 穿透 Shadow DOM 执行点击与状态同步
                    click_res = self.page.evaluate("""(chosenKey) => {
                        function getRoot() {
                            const sel = document.querySelector('colab-runtime-attributes-selector');
                            if (sel && sel.shadowRoot) return sel.shadowRoot;
                            return document;
                        }
                        const root = getRoot();
                        const formfields = Array.from(root.querySelectorAll('mwc-formfield'));
                        for (const ff of formfields) {
                            const label = (ff.getAttribute('label') || ff.innerText || '').toUpperCase();
                            const radio = ff.querySelector('mwc-radio');
                            const val = radio ? (radio.getAttribute('value') || '').toUpperCase() : '';
                            if (label.includes(chosenKey.toUpperCase()) || val.includes(chosenKey.toUpperCase())) {
                                if (radio) {
                                    radio.click();
                                    radio.checked = true;
                                    radio.dispatchEvent(new Event('change', { bubbles: true }));
                                }
                                ff.click();
                                return { success: true, label: ff.getAttribute('label') };
                            }
                        }
                        return { success: false };
                    }""", chosen_key)

                    time.sleep(0.5)
                    logger.info(f"  ✅ 成功在页面上选定可用硬件加速器: [{chosen_key} GPU] (点击状态: {click_res.get('success', False)})")
                else:
                    logger.warning(f"  ⚠️ 候选列表中所有显卡 {candidates} 在当前页面中均不可选或已置灰，保持 Colab 默认配置。")
                    self.actual_hardware["has_compute_units"] = False
                    self.actual_hardware["is_downgraded"] = True
                    self.actual_hardware["compute_units_status"] = "⚠️ 0 计算单元 (额度已耗尽，保持默认配置)"
                    self.actual_hardware["gpu_name"] = "CPU (未分配 GPU)"
                    self.actual_hardware["gpu_vram_total_gb"] = 0
            else:
                logger.warning("未能通过 DOM 精准解析硬件单选项，尝试基础选择器...")

            # 3. High-RAM 能选就默认选择 (支持中文「高 RAM」与英文「High-RAM」)
            if enable_high_ram:
                switch_candidates = [
                    'div:has-text("高 RAM") md-switch',
                    'div:has-text("高 RAM") [role="switch"]',
                    'div:has-text("高RAM") md-switch',
                    'label:has-text("高 RAM") md-switch',
                    'div:has-text("High-RAM") md-switch',
                    'div:has-text("High-RAM") [role="switch"]',
                    'md-switch[aria-label*="高 RAM"]',
                    'md-switch[aria-label*="High-RAM"]',
                    'mwc-dialog md-switch',
                    'div[role="dialog"] md-switch',
                    'md-switch'
                ]
                high_ram_switch = None
                for sel in switch_candidates:
                    loc = self.page.locator(sel).first
                    if loc.is_visible():
                        high_ram_switch = loc
                        break

                if high_ram_switch:
                    is_disabled = (
                        high_ram_switch.get_attribute("disabled") is not None
                        or high_ram_switch.get_attribute("aria-disabled") == "true"
                        or "disabled" in (high_ram_switch.get_attribute("class") or "").lower()
                    )
                    if is_disabled:
                        logger.info("  ℹ️ [高 RAM / High-RAM] 选项当前不可用或已置灰，跳过。")
                    else:
                        is_selected = (
                            high_ram_switch.get_attribute("selected") is not None
                            or high_ram_switch.get_attribute("checked") is not None
                            or high_ram_switch.get_attribute("aria-checked") == "true"
                            or "selected" in (high_ram_switch.get_attribute("class") or "").lower()
                            or "checked" in (high_ram_switch.get_attribute("class") or "").lower()
                        )
                        try:
                            val = high_ram_switch.evaluate("el => el.selected || el.checked || el.getAttribute('aria-checked') === 'true'")
                            if val:
                                is_selected = True
                        except Exception:
                            pass

                        if not is_selected:
                            high_ram_switch.click()
                            time.sleep(0.5)
                            try:
                                high_ram_switch.evaluate("""el => {
                                    if (!el.selected && !el.checked && el.getAttribute('aria-checked') !== 'true') {
                                        el.selected = true;
                                        el.dispatchEvent(new Event('change', {bubbles: true}));
                                        el.dispatchEvent(new Event('input', {bubbles: true}));
                                    }
                                }""")
                            except Exception:
                                pass
                            logger.info("  ✅ 成功开启 [高 RAM / High-RAM] 高内存加速！")
                            time.sleep(0.5)
                        else:
                            logger.info("  ℹ️ [高 RAM / High-RAM] 当前已处于开启状态。")
                        if not hasattr(self, "actual_hardware") or not self.actual_hardware:
                            self.actual_hardware = {}
                        self.actual_hardware["system_ram_total_gb"] = 51.0
                else:
                    logger.warning("  ⚠️ 未能在更改运行时对话框中找到 [高 RAM] 开关组件。")

            # 4. 点击 Save / 保存按钮
            save_btn = self.page.locator(
                'md-text-button#ok, '
                'md-text-button:has-text("Save"), '
                'md-text-button:has-text("保存"), '
                'button:has-text("Save"), '
                'button:has-text("保存")'
            ).first
            if save_btn.is_visible():
                save_btn.click()
                time.sleep(2)
                logger.info("已保存硬件加速器与 High-RAM 配置")

            # 处理可能出现的二次确认弹窗
            confirm_btn = self.page.locator(
                'md-text-button:has-text("确定"), '
                'md-text-button:has-text("继续"), '
                'button:has-text("确定"), '
                'button:has-text("Yes")'
            ).first
            if confirm_btn.is_visible():
                confirm_btn.click()
            self._hardware_already_set = True
            return True

        except Exception as e:
            logger.warning(f"设置运行时类型遇到非阻塞异常 (继续使用默认配置): {e}")
            return False

    def wait_for_runtime_connected(self, timeout_sec: int = 90) -> bool:
        """等待 Colab 运行时连接就绪 (确保 A100 GPU 与 High-RAM 实例已分配并连通)"""
        logger.info(f"正在等待 Colab 运行时连接就绪 (最大等待 {timeout_sec} 秒)...")
        start_time = time.time()

        # 1. 优先关闭任何残留的错误或警告弹窗（如 Failed to fetch / 未能执行单元格）
        self.handle_common_dialogs()

        # 2. 检查连接按钮状态并适时触发连接
        try:
            clicked_connect = self.page.evaluate(f"""() => {{
                {JS_HELPERS}
                return walkShadow(document, (root) => {{
                    const btn = root.querySelector('colab-connect-button');
                    if (btn) {{
                        const txt = (btn.innerText || btn.textContent || '').trim();
                        if (txt.includes('重新连接') || txt.includes('连接') || txt.includes('Connect') || txt.includes('Reconnect')) {{
                            btn.click();
                            if (btn.shadowRoot) {{
                                const sub = btn.shadowRoot.querySelector('button, [id*="connect"], md-text-button');
                                if (sub) sub.click();
                            }}
                            return true;
                        }}
                    }}
                    return null;
                }});
            }}""")
            if clicked_connect:
                logger.info("已自动触发点击 [重新连接 / 连接] 按钮，正在建立会话...")
                time.sleep(3)
        except Exception:
            pass

        while time.time() - start_time < timeout_sec:
            self.handle_common_dialogs()

            try:
                state = self.page.evaluate(f"""() => {{
                    {JS_HELPERS}
                    return walkShadow(document, (root) => {{
                        const btn = root.querySelector('colab-connect-button');
                        if (btn) {{
                            let txt = btn.innerText || btn.textContent || '';
                            if (btn.shadowRoot) {{
                                txt += ' ' + (btn.shadowRoot.innerText || btn.shadowRoot.textContent || '');
                            }}
                            if (txt.includes('RAM') || txt.includes('磁盘') || txt.includes('Disk') || btn.hasAttribute('connected') || btn.classList.contains('connected')) {{
                                return 'connected';
                            }}
                            if (txt.includes('正在') || txt.includes('Allocating') || txt.includes('Connecting')) {{
                                return 'connecting';
                            }}
                            if (txt.includes('重新连接') || txt.includes('连接') || txt.includes('Connect')) {{
                                return 'disconnected';
                            }}
                        }}
                        return null;
                    }});
                }}""")

                if state == "connected":
                    time.sleep(1)
                    # 真实获取页面底层的硬件规格与计算单元额度
                    hw = self.detect_actual_hardware_from_page()
                    real_gpu = hw.get("gpu_name", "GPU")
                    real_vram = hw.get("gpu_vram_total_gb", 0)
                    real_ram = hw.get("system_ram_total_gb", 0)
                    units_status = hw.get("compute_units_status", "正常")

                    print("\n" + "=" * 75)
                    print(f"🖥️ 【Colab 网页真实硬件与额度核验看板】(账号: {self.email}):")
                    print(f"  • 网页实际显卡 : {real_gpu} (实际显存: {real_vram} GB)")
                    print(f"  • 真实内存规格 : {real_ram} GB ({'High-RAM 高内存' if real_ram >= 30 else '标准内存'})")
                    print(f"  • 真实磁盘空间 : {hw.get('disk_used_gb', 0)} / {hw.get('disk_total_gb', 0)} GB")
                    print(f"  • 真实额度状态 : {units_status}")
                    if hw.get("is_downgraded"):
                        print(f"  ⚠️ 警告: 检测到当前账号计算单元为 0，A100/L4 无法分配，Colab 页面实际已自动降级为 [{real_gpu}]！")
                    print("=" * 75 + "\n", flush=True)

                    logger.info(f"✅ Colab 运行时已连通！实际分配硬件: [{real_gpu} / {real_vram}GB 显存 / {real_ram}GB RAM] | 额度: {units_status}")
                    time.sleep(1)
                    return True
                elif state == "disconnected":
                    try:
                        self.page.evaluate("""() => {
                            const btn = document.querySelector('colab-connect-button');
                            if (btn) btn.click();
                        }""")
                    except Exception:
                        pass
                    time.sleep(3)
                else:
                    time.sleep(2)
            except Exception:
                time.sleep(2)

        logger.warning("等待运行时连接超时，尝试继续执行...")
        return False

    def trigger_run_all(self):
        """触发全部运行 (快捷键 Ctrl+F9 或点击菜单)"""
        # 1. 确保运行时已连接并准备就绪，杜绝 Failed to fetch
        self.wait_for_runtime_connected(timeout_sec=90)

        logger.info("正在触发运行全部代码单元格 (Ctrl + F9)...")
        try:
            # 清理旧输出区域，防止历史输出干扰状态监听
            try:
                self.page.evaluate(f"""() => {{
                    {JS_HELPERS}
                    walkShadow(document, (root) => {{
                        root.querySelectorAll('colab-output-area, .output-area, .output_subarea, .output_text, pre').forEach(el => {{
                            el.innerHTML = '';
                            el.textContent = '';
                        }});
                        return null;
                    }});
                }}""")
            except Exception:
                pass

            self.page.click("body")
            time.sleep(1)
            self.page.keyboard.press("Control+F9")
            time.sleep(3)
            self.handle_common_dialogs()

            # 再次检查是否有 Failed to fetch 弹窗，若有则自动处理并重试
            time.sleep(2)
            self.handle_common_dialogs()
        except Exception as e:
            logger.warning(f"触发全部运行快捷键异常: {e}")

    def handle_common_dialogs(self):
        """统一自动处理 Colab 常见弹窗（磁盘空间用尽、RAM 警告、Drive 授权、安全确认、Failed to fetch 报错等）
        采用单次评估 + 快速前置判断策略，将轮询消耗由 6 次 CDP 交互降至 1 次亚毫秒检查。
        """
        try:
            action_taken = self.page.evaluate(f"""() => {{
                {JS_HELPERS}
                // 1. 极速前置过滤：若顶层没有任何对话框节点，快速检查是否存在独立悬浮确认按钮后直接退出
                const dialogs = Array.from(document.querySelectorAll('mwc-dialog, div[role="dialog"], md-dialog, colab-dialog, paper-dialog, .colab-dialog'));
                if (dialogs.length === 0) {{
                    const floatingBtns = Array.from(document.querySelectorAll('md-text-button, button'));
                    for (const b of floatingBtns) {{
                        const t = (b.innerText || b.textContent || '').trim();
                        if (t.includes('仍在进行会话') || t.includes('Stay connected')) {{
                            b.click();
                            return 'stay_connected';
                        }}
                        if (t.includes('仍然运行') || t.includes('Run anyway')) {{
                            b.click();
                            return 'run_anyway';
                        }}
                        if (t.includes('连接到 Google 云端硬盘') || t.includes('Connect to Google Drive')) {{
                            b.click();
                            return 'drive_mount';
                        }}
                    }}
                    return null;
                }}

                // 2. 存在对话框时，针对对话框容器进行语义匹配与精准处理 (避免误触外部无关按钮)
                for (const d of dialogs) {{
                    const text = (d.innerText || d.textContent || '');
                    if (!text) continue;

                    // A. 磁盘空间 / RAM 即将用尽警告
                    if (text.includes('磁盘空间即将用尽') || text.includes('磁盘空间') || 
                        text.includes('Disk space') || text.includes('low on disk') || text.includes('almost full') ||
                        text.includes('RAM 即将用尽') || text.includes('内存即将用尽') || text.includes('即将用尽内存') ||
                        text.includes('Running out of memory') || text.includes('High RAM usage')) {{
                        
                        // 自动勾选「不再在此会话中发出警告」
                        const cbs = d.querySelectorAll('input[type="checkbox"], md-checkbox, mwc-checkbox');
                        for (const cb of cbs) {{
                            if (!cb.checked && !cb.hasAttribute('checked')) {{
                                cb.click();
                                cb.checked = true;
                                cb.dispatchEvent(new Event('change', {{ bubbles: true }}));
                            }}
                        }}

                        // 点击忽略或关闭
                        const btns = d.querySelectorAll('button, md-text-button, mwc-button, paper-button, div[role="button"]');
                        for (const b of btns) {{
                            const bText = (b.innerText || b.textContent || '').trim();
                            if (['忽略', 'Ignore', 'Dismiss', '关闭', 'Close', '确定', 'OK'].includes(bText)) {{
                                b.click();
                                return 'disk_warning';
                            }}
                        }}
                    }}

                    // B. 会话防闲置确认 ("仍在进行会话")
                    if (text.includes('仍在进行会话') || text.includes('仍在') || text.includes('Stay connected')) {{
                        const btns = d.querySelectorAll('button, md-text-button, mwc-button, paper-button, div[role="button"]');
                        for (const b of btns) {{
                            const bText = (b.innerText || b.textContent || '').trim();
                            if (bText.includes('仍在') || bText.includes('Stay connected') || bText === 'Yes' || bText === '确定') {{
                                b.click();
                                return 'stay_connected';
                            }}
                        }}
                    }}

                    // C. 安全运行确认 ("仍然运行" / "Run anyway")
                    if (text.includes('仍然运行') || text.includes('Run anyway') || text.includes('并非由 Google 编写')) {{
                        const btns = d.querySelectorAll('button, md-text-button, mwc-button, paper-button, div[role="button"]');
                        for (const b of btns) {{
                            const bText = (b.innerText || b.textContent || '').trim();
                            if (bText.includes('仍然运行') || bText.includes('Run anyway')) {{
                                b.click();
                                return 'run_anyway';
                            }}
                        }}
                    }}

                    // D. Google 云端硬盘挂载确认
                    if (text.includes('连接到 Google 云端硬盘') || text.includes('Connect to Google Drive')) {{
                        const btns = d.querySelectorAll('button, md-text-button, mwc-button, paper-button, div[role="button"]');
                        for (const b of btns) {{
                            const bText = (b.innerText || b.textContent || '').trim();
                            if (bText.includes('连接到 Google 云端硬盘') || bText.includes('Connect to Google Drive')) {{
                                b.click();
                                return 'drive_mount';
                            }}
                        }}
                    }}

                    // E. 报错弹窗 (Failed to fetch / 未能执行单元格 / 无法连接到运行时)
                    if (text.includes('未能执行单元格') || text.includes('Failed to fetch') || text.includes('无法连接到运行时') || text.includes('Error')) {{
                        const btns = d.querySelectorAll('button, md-text-button, mwc-button, paper-button, div[role="button"]');
                        for (const b of btns) {{
                            const bText = (b.innerText || b.textContent || '').trim();
                            if (['确定', 'OK', 'Got it', '关闭', 'Close'].includes(bText)) {{
                                b.click();
                                return 'error_dismissed';
                            }}
                        }}
                    }}
                }}
                return null;
            }}""")

            if action_taken:
                if action_taken == 'disk_warning':
                    logger.info("⚠️ 检测到 [磁盘空间/内存警告] 弹窗，已自动勾选「不再在此会话中发出警告」并点击「忽略」放行！")
                    time.sleep(1)
                elif action_taken == 'stay_connected':
                    logger.info("已自动点击 [仍在进行会话] 保持连接")
                    time.sleep(1)
                elif action_taken == 'run_anyway':
                    logger.info("已自动点击 [仍然运行] 安全确认弹窗")
                    time.sleep(2)
                elif action_taken == 'drive_mount':
                    if config.AUTO_DRIVE_MOUNT:
                        logger.info("已自动授权并点击 [连接到 Google 云端硬盘]")
                        time.sleep(3)
                elif action_taken == 'error_dismissed':
                    logger.info("已自动关闭 [错误 / Failed to fetch] 报错弹窗")
                    time.sleep(1)
        except Exception as e:
            logger.debug(f"检查对话框时忽略非阻塞异常: {e}")

    def monitor_and_capture_output(self, wait_timeout_sec: int = 900) -> Dict[str, Any]:
        """循环轮询监听各单元格真实输出区域与沙盒 iframe，实时向终端流式回传输出日志，并精准识别完成状态"""
        logger.info(f"正在监视 Colab 部署进度并实时流式输出日志 (最大等待 {wait_timeout_sec} 秒)...")
        print(f"\n===========================================================================")
        print(f"📊 【实时部署监控引擎】开始跟踪 Colab 各单元格真实运行输出...")
        print(f"===========================================================================\n", flush=True)

        start_time = time.time()
        result = {"status": "running", "code": self.allocated_code, "url": self.allocated_url, "logs": [], "real_hardware": getattr(self, "actual_hardware", {})}
        last_printed_offsets = {}
        last_frame_offsets = {}
        last_status_report = 0

        while time.time() - start_time < wait_timeout_sec:
            # 确保始终在 Colab 笔记本页面上监听，防止被新开标签页 (如 ComfyUI 前端) 冲掉焦点
            self.ensure_colab_page()
            self.handle_common_dialogs()

            try:
                # 1. 抓取所有代码单元格及其在主页面中的文本输出 (支持 .cell.code 与 colab-cell)
                cell_outputs = self.page.evaluate("""() => {
                    const cells = document.querySelectorAll('colab-cell, .cell.code, .cell');
                    const results = [];
                    cells.forEach((cell, idx) => {
                        let text = '';
                        const outArea = cell.querySelector('colab-output-area, .output');
                        if (outArea) {
                            const textNodes = outArea.querySelectorAll('.output_text, .output_subarea, .stream, pre, code');
                            textNodes.forEach(tn => text += (tn.innerText || tn.textContent || '') + '\\n');
                            if (!text.trim()) {
                                text = (outArea.innerText || outArea.textContent || '');
                            }
                        }

                        let isRunning = cell.classList.contains('running') || !!cell.querySelector('.running, [role="progressbar"], md-circular-progress, .cell-execution-indicator.running');
                        let isCompleted = !!cell.querySelector('.execution-indicator.completed, [title*="completed"], [title*="成功"]');

                        results.push({
                            index: idx,
                            text: text.trim(),
                            isRunning: isRunning,
                            isCompleted: isCompleted
                        });
                    });
                    return results;
                }""") or []

                # 流式打印主页面各单元格新产生的日志行
                for c in cell_outputs:
                    idx = c["index"]
                    text = c["text"]
                    last_offset = last_printed_offsets.get(idx, 0)
                    if len(text) > last_offset:
                        new_content = text[last_offset:]
                        last_printed_offsets[idx] = len(text)
                        for line in new_content.splitlines():
                            line_str = line.strip()
                            if line_str:
                                if len(line_str) > 300:
                                    display_line = line_str[:120] + " ... " + line_str[-80:]
                                else:
                                    display_line = line_str
                                print(f"  [步骤 {idx+1} 日志] {display_line}", flush=True)
                                logger.info(f"[步骤 {idx+1}] {display_line}")

                # 2. 穿透所有沙盒跨域 iframe (通过 Playwright 引擎特权，提取包含终端流、rich output 的全部内容)
                frame_texts = []
                if self.page:
                    for fr_idx, fr in enumerate(self.page.frames):
                        try:
                            u = fr.url or ''
                            if "outputframe" in u or "googleusercontent.com" in u:
                                ftxt = fr.locator("body").inner_text(timeout=300)
                                if ftxt and ftxt.strip():
                                    frame_texts.append(ftxt.strip())
                                    fr_key = f"{fr_idx}_{u[:50]}"
                                    last_fr_offset = last_frame_offsets.get(fr_key, 0)
                                    if len(ftxt) > last_fr_offset:
                                        new_fr_content = ftxt[last_fr_offset:]
                                        last_frame_offsets[fr_key] = len(ftxt)
                                        for line in new_fr_content.splitlines():
                                            line_str = line.strip()
                                            if line_str and not line_str.startswith("━"):
                                                if len(line_str) > 300:
                                                    display_line = line_str[:120] + " ... " + line_str[-80:]
                                                else:
                                                    display_line = line_str
                                                print(f"  [云端实时输出] {display_line}", flush=True)
                                                logger.info(f"[实时输出] {display_line}")
                        except Exception:
                            pass

                # 拼接所有真实输出
                all_output_chunks = [c["text"] for c in cell_outputs if c["text"]] + frame_texts
                full_output_text = "\n".join(all_output_chunks)

                # 3. 统计当前正在执行的步骤索引
                total_steps = len(cell_outputs) if len(cell_outputs) > 0 else 3
                active_idx = 0
                for c in cell_outputs:
                    if c["isRunning"]:
                        active_idx = c["index"]
                        break
                    elif c["isCompleted"]:
                        active_idx = max(active_idx, c["index"])

                # 4. 从真实运行时输出中二次校准显卡型号与显存及系统 RAM (已校准则跳过，杜绝重复运算)
                if not getattr(self, "_hardware_calibrated_from_logs", False):
                    if "Device: cuda:" in full_output_text or "Tesla T4" in full_output_text or "A100" in full_output_text or "total RAM" in full_output_text:
                        if not hasattr(self, "actual_hardware") or not self.actual_hardware:
                            self.actual_hardware = {}
                        dev_match = re.search(r'Device:\s*cuda:\d+\s+([^\n\:]+)', full_output_text)
                        if dev_match:
                            detected_gpu_dev = dev_match.group(1).strip()
                            if "Tesla T4" in detected_gpu_dev or "T4" in detected_gpu_dev:
                                self.actual_hardware["gpu_name"] = "Tesla T4 (15GB/16GB)"
                                self.actual_hardware["gpu_vram_total_gb"] = 15.0
                            elif "A100" in detected_gpu_dev:
                                self.actual_hardware["gpu_name"] = "NVIDIA A100"
                            elif "L4" in detected_gpu_dev:
                                self.actual_hardware["gpu_name"] = "NVIDIA L4 (24GB)"

                        ram_match = re.search(r'total RAM\s+(\d+)\s*MB', full_output_text)
                        if ram_match:
                            self.actual_hardware["system_ram_total_gb"] = round(int(ram_match.group(1)) / 1024, 1)

                        if not self.actual_hardware.get("compute_units_status") or self.actual_hardware.get("compute_units_status") == "未知":
                            if self.actual_hardware.get("is_downgraded") or "Tesla T4" in self.actual_hardware.get("gpu_name", ""):
                                self.actual_hardware["compute_units_status"] = "⚠️ 0 计算单元 (额度已耗尽，已触发 Colab 降级为免费资源)"

                        if dev_match or ram_match:
                            self._hardware_calibrated_from_logs = True


                # 5. 检查致命报错
                error_keywords = ["IndentationError:", "SyntaxError:", "OutOfMemoryError:", "SystemExit:", "CUDA out of memory"]
                for err in error_keywords:
                    if err in full_output_text:
                        logger.error(f"❌ 检测到单元格出现严重错误: {err}")
                        print(f"\n❌ [执行报错] 单元格输出出现严重异常: {err}\n", flush=True)
                        for line in full_output_text.splitlines():
                            if any(ek in line for ek in error_keywords):
                                logger.error(f"   报错详情: {line.strip()}")
                                print(f"   ↳ {line.strip()}", flush=True)
                        result["status"] = "failed"
                        result["real_hardware"] = self.actual_hardware
                        return result

                # 6. 真实提取公网访问地址 (以页面实际输出为唯一标准，杜绝任何假数据)
                cf_match = re.search(r'Cloudflare 访问地址:\s*(https://[^\s\n]+)', full_output_text)
                if not cf_match:
                    cf_match = re.search(r'(https://[a-zA-Z0-9-]+\.skyai\.help[^\s\n]*)', full_output_text)
                if not cf_match:
                    cf_match = re.search(r'(https://[a-zA-Z0-9-]+\.trycloudflare\.com[^\s\n]*)', full_output_text)

                if cf_match:
                    detected_url = cf_match.group(1).strip().rstrip(").,;'\"")
                    result["url"] = detected_url
                    result["status"] = "success"
                    result["real_hardware"] = self.actual_hardware
                    print(f"\n🎉 【公网链接真实提取】成功从页面实际输出中捕获到有效访问地址: {detected_url}\n", flush=True)
                    logger.info(f"🎉 成功从页面实际输出提取到访问地址: {detected_url}")
                    return result

                # 7. 服务就绪标识 (ComfyUI 服务在 8188 端口启动并完成所有启动项)
                if "To see the GUI go to: http://0.0.0.0:8188" in full_output_text or "All startup tasks have been completed" in full_output_text:
                    if cf_match:
                        result["url"] = cf_match.group(1).strip().rstrip(").,;'\"")
                    result["status"] = "success"
                    result["real_hardware"] = self.actual_hardware
                    print(f"\n🎉 成功确认 ComfyUI 服务已在云端 8188 端口启动并完成初始化！\n", flush=True)
                    logger.info("🎉 成功确认 ComfyUI 服务已在云端 8188 端口启动！")
                    return result

                # 8. 每隔 10 秒向终端输出一次心跳和进度提示
                now = time.time()
                if now - last_status_report >= 10:
                    last_status_report = now
                    elapsed_s = int(now - start_time)
                    print(f"⏳ [部署监控] 当前正在执行步骤 {active_idx+1}/{total_steps}... (已耗时 {elapsed_s} 秒)", flush=True)
                    logger.info(f"⏳ [部署监控] 当前正在执行步骤 {active_idx+1}/{total_steps}... (已耗时 {elapsed_s} 秒)")

            except Exception as e:
                logger.debug(f"监控轮询异常: {e}")

            time.sleep(3)

        logger.warning(f"达到监视时间上限 ({wait_timeout_sec}s)，未能在页面中捕获到有效访问链接。")
        result["status"] = "timeout"
        result["url"] = "未在页面捕获到有效访问地址 (部署超时或尚未生成)"
        result["real_hardware"] = getattr(self, "actual_hardware", {})
        return result

    def inject_anti_idle_heartbeat(self):
        """
        向所有已部署的 Colab 页面执行防断心跳脚本，防止 Colab 闲置自动休眠断连。
        完全符合《部署指南》L233 要求：
        setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
        并在页面刷新或新标签打开时自动持久化保持注入。
        """
        logger.info("📡 正在向所有已部署的 Colab 页面注入浏览器防断脚本 (每 60 秒触发连接心跳)...")
        heartbeat_js = """
        (() => {
            if (window._colab_anti_idle_active) {
                return true;
            }
            window._colab_anti_idle_active = true;

            // 部署指南 L233 标准心跳触发
            const pingHeartbeat = () => {
                try {
                    // 1. 指南原生选择器点击
                    const btn = document.querySelector("colab-connect-button");
                    if (btn) {
                        btn.click();
                        // 2. 若存在 shadowRoot，穿透点击内部按钮确保百分之百触发
                        if (btn.shadowRoot) {
                            const innerBtn = btn.shadowRoot.querySelector("button, md-text-button, [id*='connect']");
                            if (innerBtn) innerBtn.click();
                        }
                    }
                    // 3. 模拟微量交互以重置 Google Colab 闲置定时器
                    window.dispatchEvent(new MouseEvent('mousemove', { bubbles: true }));
                    console.log('[Heartbeat] Colab 页面保活心跳触发: ' + new Date().toLocaleTimeString());
                } catch (e) {
                    console.error('[Heartbeat] 触发异常:', e);
                }
            };

            // 立即触发一次，并设置 60 秒定时器
            pingHeartbeat();
            window._colab_heartbeat_timer = setInterval(pingHeartbeat, 60000);
            console.log('✅ [Heartbeat] Google Colab 防断脚本已成功注入 (每 60 秒触发)！');
            return true;
        })()
        """

        # 1. 注册全局初始化脚本：无论用户何时刷新页面 (F5) 均自动重新执行
        try:
            if self.context:
                self.context.add_init_script(heartbeat_js)
        except Exception:
            pass

        # 2. 遍历所有已打开的页面，逐个执行注入
        target_pages = []
        if self.context and self.context.pages:
            for p in self.context.pages:
                try:
                    if not p.is_closed():
                        target_pages.append(p)
                except Exception:
                    pass

        if not target_pages and self.page and not self.page.is_closed():
            target_pages = [self.page]

        injected_count = 0
        for p in target_pages:
            try:
                p.evaluate(heartbeat_js)
                injected_count += 1
                curr_url = p.url or ""
                logger.info(f"  ✓ 成功向页面 [{curr_url[:60]}...] 注入防闲置保活心跳脚本")
            except Exception as e:
                logger.warning(f"  ⚠️ 向页面注入心跳脚本异常: {e}")

        logger.info(f"✅ 防闲置保活脚本已覆盖当前所有部署页面 (共 {injected_count} 个页面已启动保活心跳)！")

    def keep_alive_loop(self):
        """进入持续保活守护循环"""
        logger.info("进入守护运行状态 (按 Ctrl+C 停止脚本并自动释放 Code 资源)...")
        self.inject_anti_idle_heartbeat()
        try:
            while True:
                time.sleep(config.KEEP_ALIVE_INTERVAL_SEC)
                self.handle_common_dialogs()
        except KeyboardInterrupt:
            logger.info("收到手动中断信号，正在退出守护并释放资源...")
        finally:
            self.close()

    def open_manage_sessions_dialog(self) -> bool:
        """
        打开 Colab「正在进行的会话」管理对话框
        途径 1: 点击顶部菜单「代码执行程序 / 运行时 / Runtime」->「管理会话 / Manage sessions」
        途径 2: 降级尝试 Command Palette (Ctrl+Shift+P) 执行「Manage sessions」
        """
        if not self.page or self.page.is_closed():
            return False

        logger.info(f"正在调起账号 [{self.email}] 的 Colab「正在进行的会话」管理弹窗...")

        # 检查是否已处于打开状态
        dialog_check = self.page.locator('div[role="dialog"]:has-text("正在进行的会话"), mwc-dialog:has-text("正在进行的会话"), div[role="dialog"]:has-text("Active sessions"), mwc-dialog:has-text("Active sessions")').first
        if dialog_check.is_visible():
            return True

        # 途径 1: 点击顶部菜单栏「代码执行程序 / 运行时」
        try:
            runtime_menu = self.page.locator(
                'div[id="runtime-menu-button"], '
                'div.goog-inline-block:has-text("代码执行程序"), '
                'div.goog-inline-block:has-text("运行时"), '
                'div.goog-inline-block:has-text("Runtime")'
            ).first
            if runtime_menu.is_visible():
                runtime_menu.click()
                time.sleep(1)

                manage_item = self.page.locator(
                    'div.goog-menuitem:has-text("管理会话"), '
                    'div.goog-menuitem-content:has-text("管理会话"), '
                    'div.goog-menuitem:has-text("Manage sessions"), '
                    'div.goog-menuitem-content:has-text("Manage sessions"), '
                    '[command="manage-sessions"]'
                ).first
                if manage_item.is_visible():
                    manage_item.click()
                    time.sleep(2)
        except Exception as e:
            logger.debug(f"通过菜单打开管理会话略过: {e}")

        # 验证弹窗是否出现
        for _ in range(8):
            dialog = self.page.locator('div[role="dialog"]:has-text("正在进行的会话"), mwc-dialog:has-text("正在进行的会话"), div[role="dialog"]:has-text("Active sessions"), mwc-dialog:has-text("Active sessions")').first
            if dialog.is_visible():
                return True
            time.sleep(0.5)

        # 途径 2: 降级尝试 Command Palette (Ctrl+Shift+P)
        try:
            self.page.keyboard.press("Control+Shift+P")
            time.sleep(1)
            palette_input = self.page.locator('input[placeholder*="命令"], input[placeholder*="Command"], input.quick-input-box').first
            if palette_input.is_visible():
                palette_input.fill("Manage sessions")
                time.sleep(0.5)
                self.page.keyboard.press("Enter")
                time.sleep(2)
        except Exception:
            pass

        dialog = self.page.locator('div[role="dialog"]:has-text("正在进行的会话"), mwc-dialog:has-text("正在进行的会话"), div[role="dialog"]:has-text("Active sessions"), mwc-dialog:has-text("Active sessions")').first
        return dialog.is_visible()

    def list_active_sessions(self) -> List[Dict[str, Any]]:
        """解析并获取当前账号名下所有正在运行的会话列表"""
        if not self.open_manage_sessions_dialog():
            logger.warning(f"未能打开账号 [{self.email}] 的会话管理弹窗")
            return []

        sessions = self.page.evaluate("""() => {
            const dialog = document.querySelector('mwc-dialog, div[role="dialog"]');
            if (!dialog) return [];

            const rows = Array.from(dialog.querySelectorAll('tr, .session-row, div[role="row"], table tbody tr'));
            const results = [];
            const candidateItems = rows.length > 0 ? rows : Array.from(dialog.querySelectorAll('li, div.item, div.line, div.row'));

            for (let i = 0; i < candidateItems.length; i++) {
                const el = candidateItems[i];
                const text = (el.innerText || el.textContent || '').trim();
                if (text.includes('标题') && text.includes('上次执行时间')) continue;
                if (!text) continue;

                const delBtn = el.querySelector('button, mwc-icon-button, [role="button"], mwc-icon');
                if (!delBtn && !text.includes('ipynb') && !text.includes('会话')) continue;

                const lines = text.split('\\n').map(s => s.trim()).filter(Boolean);
                const name = lines[0] || '未知笔记本';
                const isCurrent = text.includes('当前会话') || text.includes('Current session');
                const isGpu = text.includes('GPU');
                const isTpu = text.includes('TPU');
                const hwType = isGpu ? 'GPU' : (isTpu ? 'TPU' : (text.includes('Standard') ? 'Standard' : 'CPU/默认'));

                results.push({
                    index: results.length,
                    raw_text: text.replace(/\\s+/g, ' '),
                    name: name,
                    is_current: isCurrent,
                    hardware: hwType
                });
            }
            return results;
        }""")
        return sessions

    def _confirm_termination_dialog(self) -> bool:
        """确认终止会话弹出的二次确认对话框"""
        try:
            confirm_btn = self.page.locator(
                'mwc-dialog md-text-button:has-text("终止"), '
                'mwc-dialog md-text-button:has-text("确定"), '
                'mwc-dialog button:has-text("终止"), '
                'mwc-dialog button:has-text("确定"), '
                'mwc-dialog button:has-text("Terminate"), '
                'mwc-dialog mwc-button:has-text("确定"), '
                'mwc-dialog mwc-button:has-text("终止"), '
                'mwc-dialog [dialogaction="ok"], '
                'mwc-dialog [dialogaction="confirm"], '
                'div[role="dialog"] button:has-text("终止"), '
                'div[role="dialog"] button:has-text("确定"), '
                'div[role="dialog"] button:has-text("Terminate"), '
                'button:has-text("确定"), '
                'button:has-text("断开并删除"), '
                'button:has-text("Yes")'
            ).first
            if confirm_btn.is_visible():
                confirm_btn.click()
                time.sleep(1)
                return True
        except Exception:
            pass
        return False

    def terminate_session(self, target_identifier: Union[str, int]) -> bool:
        """关闭指定的会话 (支持传入名称关键词或序号)"""
        if not self.open_manage_sessions_dialog():
            logger.warning(f"未能打开账号 [{self.email}] 的会话管理弹窗")
            return False

        logger.info(f"正在尝试关闭账号 [{self.email}] 的指定会话: [{target_identifier}]...")
        success = self.page.evaluate(f"""(target) => {{
            const dialog = document.querySelector('mwc-dialog, div[role="dialog"]');
            if (!dialog) return {{ success: false, reason: 'dialog_not_found' }};

            const rows = Array.from(dialog.querySelectorAll('tr, .session-row, div[role="row"]')).filter(r => {{
                const t = (r.innerText || r.textContent || '');
                return !t.includes('标题') && (t.includes('ipynb') || t.includes('会话') || t.includes('GPU'));
            }});

            let targetRow = null;
            if (typeof target === 'number' && rows[target]) {{
                targetRow = rows[target];
            }} else {{
                targetRow = rows.find(r => (r.innerText || r.textContent || '').includes(String(target)));
            }}

            if (!targetRow) return {{ success: false, reason: 'target_not_found' }};

            const btn = targetRow.querySelector('mwc-icon-button, button, [role="button"]');
            if (btn) {{
                btn.click();
                return {{ success: true }};
            }}
            return {{ success: false, reason: 'delete_button_not_found' }};
        }}""", target_identifier)

        if success.get("success"):
            time.sleep(1)
            self._confirm_termination_dialog()
            logger.info(f"✅ 成功关闭指定会话 [{target_identifier}]！")
            return True
        else:
            logger.warning(f"未能在管理弹窗中匹配到指定会话: {target_identifier} (原因: {success.get('reason')})")
            return False

    def terminate_all_sessions(self, include_current: bool = True) -> Dict[str, Any]:
        """
        一键释放全部正在运行的会话，彻底停止扣除账户计算额度
        1. 优先点击「终止其他会话」
        2. 依次点击剩余每一行的删除垃圾桶
        3. 若 include_current 为 True，通过菜单彻底断开当前运行时
        """
        logger.info(f"🛑 开始执行账号 [{self.email}] 正在运行会话的一键释放流程...")
        closed_count = 0
        dialog_opened = self.open_manage_sessions_dialog()

        if dialog_opened:
            # 1. 优先尝试点击「终止其他会话」按钮
            try:
                term_other_btn = self.page.locator(
                    'button:has-text("终止其他会话"), '
                    'md-text-button:has-text("终止其他会话"), '
                    'button:has-text("Terminate other sessions"), '
                    'md-text-button:has-text("Terminate other sessions")'
                ).first
                if term_other_btn.is_visible():
                    logger.info("👉 检测到 [终止其他会话] 按钮，正在执行批量终止...")
                    term_other_btn.click()
                    time.sleep(1)
                    self._confirm_termination_dialog()
                    closed_count += 1
                    time.sleep(2)
            except Exception as e:
                logger.debug(f"点击终止其他会话按钮略过: {e}")

            # 2. 依次点击弹窗内剩余行的垃圾桶图标
            try:
                delete_buttons = self.page.locator(
                    'mwc-dialog mwc-icon-button, '
                    'div[role="dialog"] mwc-icon-button, '
                    'mwc-dialog button[title*="终止"], '
                    'mwc-dialog button[aria-label*="终止"], '
                    'div[role="dialog"] button[aria-label*="终止"], '
                    'mwc-dialog [aria-label*="Terminate"], '
                    'div[role="dialog"] [aria-label*="Terminate"]'
                )
                btn_count = delete_buttons.count()
                for idx in range(btn_count):
                    try:
                        btn = delete_buttons.nth(idx)
                        if btn.is_visible():
                            btn.click()
                            time.sleep(0.8)
                            self._confirm_termination_dialog()
                            closed_count += 1
                            time.sleep(1)
                    except Exception:
                        pass
            except Exception as e:
                logger.debug(f"逐个点击终止图标略过: {e}")

            # 立即彻底关闭「正在进行的会话」弹窗 (点击关闭、按 Escape 并清理 DOM 遮罩，防止阻挡顶栏菜单)
            try:
                close_btn = self.page.locator(
                    '#sessions-dialog [dialogaction="close"], '
                    '#sessions-dialog [dialogaction="cancel"], '
                    '#sessions-dialog button:has-text("关闭"), '
                    '#sessions-dialog button:has-text("Close"), '
                    '#sessions-dialog button:has-text("取消"), '
                    '#sessions-dialog button:has-text("Cancel"), '
                    'mwc-dialog [dialogaction="close"], '
                    'mwc-dialog [dialogaction="cancel"], '
                    'mwc-dialog button:has-text("关闭"), '
                    'mwc-dialog button:has-text("Close")'
                ).first
                if close_btn.is_visible():
                    close_btn.click()
                    time.sleep(0.5)
            except Exception:
                pass

            try:
                self.page.keyboard.press("Escape")
                time.sleep(0.3)
                self.page.evaluate("""() => {
                    document.querySelectorAll('#sessions-dialog, mwc-dialog.very-wide').forEach(d => {
                        try {
                            d.open = false;
                            d.removeAttribute('open');
                            if (d.close) d.close();
                            d.remove();
                        } catch(e) {}
                    });
                    document.querySelectorAll('.modal-backdrop, .mwc-dialog-backdrop, .scrim').forEach(b => {
                        try { b.remove(); } catch(e) {}
                    });
                }""")
                time.sleep(0.5)
            except Exception:
                pass

        # 3. 彻底断开当前笔记本运行时 (兜底确保当前 GPU 额度完全停止扣费)
        if include_current:
            disconnected = self.disconnect_and_delete_runtime()
            if disconnected:
                closed_count += 1

        # 4. 同步释放该账号占用的本地 Code 资源
        self.release_code_resource()

        logger.info(f"✅ 账号 [{self.email}] 已成功完成全部会话释放 (共终止/断开 {closed_count} 个远端运行时，已停止计费)！")
        return {
            "account": self.email,
            "status": "Success",
            "terminated_count": closed_count
        }

    def disconnect_and_delete_runtime(self) -> bool:
        """通过顶部菜单「代码执行程序」->「断开连接并删除运行时」，彻底销毁当前笔记本的远端 GPU/CPU 容器"""
        if not self.page or self.page.is_closed():
            return False

        logger.info(f"正在执行账号 [{self.email}] 当前笔记本「断开连接并删除运行时」...")
        try:
            # 彻底防御清理可能残留的会话弹窗与遮罩，避免拦截指针事件
            try:
                self.page.evaluate("""() => {
                    document.querySelectorAll('#sessions-dialog, mwc-dialog.very-wide').forEach(d => {
                        try {
                            d.open = false;
                            d.removeAttribute('open');
                            if (d.close) d.close();
                            d.remove();
                        } catch(e) {}
                    });
                    document.querySelectorAll('.modal-backdrop, .mwc-dialog-backdrop, .scrim').forEach(b => {
                        try { b.remove(); } catch(e) {}
                    });
                }""")
                time.sleep(0.3)
            except Exception:
                pass

            runtime_menu = self.page.locator(
                'div[id="runtime-menu-button"], '
                'div.goog-inline-block:has-text("代码执行程序"), '
                'div.goog-inline-block:has-text("运行时"), '
                'div.goog-inline-block:has-text("Runtime")'
            ).first
            if runtime_menu.is_visible():
                runtime_menu.click(force=True, timeout=5000)
                time.sleep(1)

                disconnect_item = self.page.locator(
                    'div.goog-menuitem:has-text("断开连接并删除运行时"), '
                    'div.goog-menuitem-content:has-text("断开连接并删除运行时"), '
                    'div.goog-menuitem:has-text("Disconnect and delete runtime"), '
                    'div.goog-menuitem-content:has-text("Disconnect and delete runtime")'
                ).first
                if disconnect_item.is_visible():
                    disconnect_item.click(force=True, timeout=5000)
                    time.sleep(1.5)
                    self._confirm_termination_dialog()
                    logger.info("✅ 已成功执行「断开连接并删除运行时」！")
                    return True
        except Exception as e:
            logger.warning(f"执行断开连接并删除运行时遇到异常: {e}")
        return False

    def release_code_resource(self):
        """释放占用的 Code 回资源池"""
        if self.allocated_code:
            code_pool.release(self.allocated_code)
            logger.info(f"♻️ 已自动释放路由 Code: [{self.allocated_code}] 回资源池供其他任务复用")
            self.allocated_code = None
            self.allocated_url = None

    def close(self, keep_chrome: bool = False, release_code: bool = True):
        """安全关闭浏览器与上下文，根据需要保留桌面 Chrome 或释放 Code 资源"""
        logger.info(f"正在清理账号 [{self.email}] 控制器资源 (保留桌面窗口={keep_chrome}, 释放Code={release_code})...")
        if not keep_chrome:
            try:
                if self.page and not self.page.is_closed():
                    self.page.close()
            except Exception:
                pass
            try:
                if self.context:
                    self.context.close()
            except Exception:
                pass
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        finally:
            self.browser = None
            self.context = None
            self.page = None

        try:
            if self.playwright:
                self.playwright.stop()
        except Exception:
            pass
        finally:
            self.playwright = None

        if not keep_chrome:
            try:
                if hasattr(self, "chrome_proc") and self.chrome_proc:
                    self.chrome_proc.terminate()
                    self.chrome_proc.wait(timeout=3)
            except Exception:
                pass
            finally:
                self.chrome_proc = None

        if release_code:
            self.release_code_resource()


def deploy_single_account(
    account: str,
    notebook_url: Optional[str] = None,
    deploy_code_file: Optional[str] = None,
    target_hardware: Optional[Union[str, List[str]]] = None,
    high_ram: bool = True,
    headless: bool = True
) -> Dict[str, Any]:
    """快捷部署单个账号函数"""
    controller = ColabController(
        email=account,
        notebook_url=notebook_url,
        deploy_code_file=deploy_code_file,
        target_hardware=target_hardware,
        high_ram=high_ram,
        headless=headless
    )
    try:
        if not controller.start():
            return {"status": "error", "message": "启动或登录失败", "code": None}

        controller.check_and_set_hardware_accelerator(targets=target_hardware, high_ram=high_ram)
        controller.trigger_run_all()
        res = controller.monitor_and_capture_output(wait_timeout_sec=360)

        if config.KEEP_ALIVE:
            controller.keep_alive_loop()
        return res
    finally:
        controller.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Colab 自动化部署工具")
    parser.add_argument("--account", "-a", type=str, default="equation.2468@gmail.com", help="账号邮箱")
    parser.add_argument("--url", "-u", type=str, default=None, help="Colab 笔记本链接 (为空时从代码文件新建)")
    parser.add_argument("--code-file", "-c", type=str, default=None, help="指定部署代码文件 (Markdown/ipynb/py)")
    parser.add_argument("--gpu", "-g", type=str, default="A100", help="GPU 算力类型 (默认: A100)")
    parser.add_argument("--no-headless", action="store_true", help="以可视化窗口运行 (调试用)")
    args = parser.parse_args()

    deploy_single_account(
        account=args.account,
        notebook_url=args.url,
        deploy_code_file=args.code_file,
        target_hardware=args.gpu,
        headless=not args.no_headless
    )
