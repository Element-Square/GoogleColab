import os
import sys
import re
import json
import unicodedata
from pathlib import Path
from typing import Dict, Tuple, Any, List, Optional, Union
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

# 加载 .env 配置
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent


def _find_config_file(preferred_names: list, default_name: str) -> Path:
    """按优先级查找存在的配置文件，若均不存在则返回默认文件路径"""
    for name in preferred_names:
        f = BASE_DIR / name
        if f.exists():
            return f
    return BASE_DIR / default_name


def get_accounts_file() -> Path:
    """获取 accounts 配置路径 (优先 accounts.yml，兼顾 accounts.yaml 与 accounts.json)"""
    return _find_config_file(["accounts.yml", "accounts.yaml", "accounts.json"], "accounts.yml")


def get_control_file() -> Path:
    """获取 control 配置路径：若 accounts.yml 已合并全局控制配置则优先读取 accounts.yml，否则读取独立 control.yml/json"""
    acc_file = get_accounts_file()
    if acc_file.exists():
        try:
            content = acc_file.read_text(encoding="utf-8")
            if "global_settings:" in content:
                return acc_file
        except Exception:
            pass
    return get_accounts_file()


def get_code_pool_state_file() -> Path:
    """获取 code_pool_state 路径 (优先 code_pool_state.yml，兼顾 code_pool_state.json)"""
    return _find_config_file(["code_pool_state.yml", "code_pool_state.yaml", "code_pool_state.json"], "code_pool_state.yml")


# 常量路径兼容
ACCOUNTS_FILE = get_accounts_file()
CONTROL_FILE = get_control_file()
CODE_POOL_STATE_FILE = get_code_pool_state_file()

# Cloudflare 路由 Codes 列表文件路径 (如 codes.txt)
CODES_FILE = Path(os.getenv("CODES_FILE", str(PROJECT_ROOT / "codes.txt")))

# Google 账号 Session / Profile 持久化存储目录
PROFILES_DIR = BASE_DIR / "profiles"

# 默认目标 Colab 笔记本 URL（支持在此处修改或通过命令行传入）
DEFAULT_NOTEBOOK_URL = os.getenv("COLAB_NOTEBOOK_URL", "")

# 默认部署代码文件（当笔记本不存在时使用）
DEFAULT_DEPLOY_CODE_FILE = os.getenv(
    "DEPLOY_CODE_FILE",
    "Ai 生图 视频/google colad 部署指南/Google Colab 部署 MiniMax-H3 + Qwen2.1.md"
)

# 运行模式：服务器环境默认为 True（无头），本地登录捕获时设为 False
HEADLESS = os.getenv("HEADLESS", "true").lower() == "true"

# 目标 GPU 类型（优先尝试选择 A100）
TARGET_HARDWARE = os.getenv("TARGET_HARDWARE", "A100")

# 页面操作超时时间（秒）
PAGE_TIMEOUT_SEC = int(os.getenv("PAGE_TIMEOUT_SEC", "120"))

# 是否自动授权 Google Drive 挂载弹窗
AUTO_DRIVE_MOUNT = os.getenv("AUTO_DRIVE_MOUNT", "true").lower() == "true"

# 启动后是否保持心跳保活
KEEP_ALIVE = os.getenv("KEEP_ALIVE", "true").lower() == "true"
KEEP_ALIVE_INTERVAL_SEC = int(os.getenv("KEEP_ALIVE_INTERVAL_SEC", "60"))

# Cloudflare 根域名
DEFAULT_DOMAIN = os.getenv("DEFAULT_DOMAIN", "skyai.help")

# Cloudflare 路由 Code 分配策略（默认为 random 随机挑选空闲 Code，遇到占用自动避开动态调节）
RANDOM_CODE_ALLOCATION = os.getenv("RANDOM_CODE_ALLOCATION", "true").lower() == "true"

# 本地网络代理（如使用 v2rayN/Clash 等，留空则直连）
PROXY_SERVER = os.getenv("PROXY_SERVER", "http://127.0.0.1:10808")


import functools
import socket
import copy
import shutil

# 目标默认硬件算力梯队
DEFAULT_TARGET_HARDWARE = ["G4", "A100", "L4", "T4"]


def visual_len(s: str) -> int:
    """计算字符串在等宽字体下的视觉显示宽度 (ASCII 极速分支，全角宽字符计为 2 列)"""
    if s.isascii():
        return len(s)
    w = 0
    for ch in s:
        w += 2 if unicodedata.east_asian_width(ch) in ('F', 'W') else 1
    return w


def pad_to(code_str: str, target_col: int) -> str:
    """将代码串右侧补齐空格，使行尾注释在视觉上对齐至指定列 target_col"""
    cur = visual_len(code_str)
    pad = max(1, target_col - cur)
    return code_str + (" " * pad)


# 内存级配置文件修改时间缓存表: {resolved_path_str: (st_mtime, parsed_data)}
_CONFIG_CACHE: Dict[str, Tuple[float, Any]] = {}


def load_config(file_path):
    """
    通用配置加载器：支持 YAML (.yml, .yaml) 与 JSON/JSONC (.json)
    自带基于文件修改时间 (st_mtime) 的高性能轻量级缓存，消灭高频重复读盘与重度 YAML 解析。
    """
    path = Path(file_path)
    if not path.exists():
        return None

    try:
        mtime = path.stat().st_mtime
    except Exception:
        mtime = 0

    resolved = str(path.resolve())
    if resolved in _CONFIG_CACHE:
        cached_mtime, cached_data = _CONFIG_CACHE[resolved]
        if cached_mtime == mtime:
            return copy.deepcopy(cached_data)

    content = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    data = None

    if suffix in [".yml", ".yaml"]:
        try:
            import yaml
            data = yaml.safe_load(content)
        except Exception:
            pass

    if data is None:
        pattern = r'("(?:\\.|[^"\\])*")|//.*?$|/\*.*?\*/'
        def _replacer(m):
            return m.group(1) if m.group(1) else ""
        cleaned = re.sub(pattern, _replacer, content, flags=re.MULTILINE | re.DOTALL)
        cleaned = re.sub(r',\s*([\]}])', r'\1', cleaned)
        data = json.loads(cleaned)

    _CONFIG_CACHE[resolved] = (mtime, data)
    return copy.deepcopy(data)

load_json_config = load_config


def get_configured_accounts(file_path: Optional[Union[str, Path]] = None) -> List[Dict[str, Any]]:
    """读取 accounts.yml / accounts.json 中的所有账号列表 (优先 YAML，带 mtime 内存缓存)"""
    acc_file = Path(file_path) if file_path else get_accounts_file()
    if not acc_file.exists():
        return []
    try:
        data = load_config(acc_file)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("accounts", [])
        return []
    except Exception:
        return []



@functools.lru_cache(maxsize=1)
def find_chrome_executable() -> Optional[str]:
    """智能查找系统可用的真实 Google Chrome 可执行文件路径 (带全局单例缓存，避免重复扫描磁盘)"""
    chrome_candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome"),
        shutil.which("google-chrome"),
    ]
    for p in chrome_candidates:
        if p and Path(p).is_file():
            return str(Path(p).resolve())
    return None


def get_free_port(host: str = "127.0.0.1") -> int:
    """高效获取本地一个空闲可用的 TCP 调试端口号"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def filter_accounts(
    accounts: List[Dict[str, Any]], 
    target_emails: Optional[Union[str, List[str]]] = None, 
    only_enabled: bool = True
) -> List[Dict[str, Any]]:
    """
    统一账号列表筛选通用核心逻辑：
    1. 自动去空格、忽略大小写匹配；
    2. 若指定 target_emails，优先满足目标列表并保留指定账号；
    3. 若未指定 target_emails，按 only_enabled 规则过滤出启用账号。
    """
    if not accounts:
        return []
    
    if target_emails:
        if isinstance(target_emails, str):
            targets = {target_emails.strip().lower()}
        else:
            targets = {t.strip().lower() for t in target_emails if t and str(t).strip()}
        return [a for a in accounts if isinstance(a, dict) and str(a.get("email", "")).strip().lower() in targets]
    
    if only_enabled:
        return [a for a in accounts if isinstance(a, dict) and a.get("enabled", True)]
    
    return [a for a in accounts if isinstance(a, dict)]


def is_account_authenticated(email: str) -> bool:
    """真实检测 Google 账号是否已具备有效登录凭据 (通过检索 Cookies 中的 SID/SSID 核心凭据)"""
    if not email:
        return False
    cookie_file = PROFILES_DIR / email / "Default" / "Network" / "Cookies"
    if not cookie_file.exists():
        return False
    import sqlite3
    import shutil
    import tempfile
    tmp_path = None
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".db")
        os.close(tmp_fd)
        shutil.copy2(cookie_file, tmp_path)
        conn = sqlite3.connect(tmp_path)
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM cookies WHERE host_key LIKE '%.google.com' AND name IN ('SID', 'SSID', 'SAPISID')")
        row = cur.fetchone()
        conn.close()
        return bool(row and row[0] > 0)
    except Exception:
        return False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def clean_unauthenticated_profile(email: str) -> bool:
    """如果账号尚未成功授权，安全重置其 profile 目录，防止残留的被拦截状态/污染指纹阻碍下一次登录"""
    if not email:
        return False
    if is_account_authenticated(email):
        return False
    pdir = PROFILES_DIR / email
    if pdir.exists():
        import shutil
        try:
            shutil.rmtree(pdir, ignore_errors=True)
            return True
        except Exception:
            return False
    return False
