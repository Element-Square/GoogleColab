import os
import sys
import re
import json
import unicodedata
from pathlib import Path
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
    """获取 control 配置路径 (优先 control.yml，兼顾 control.yaml 与 control.json)"""
    return _find_config_file(["control.yml", "control.yaml", "control.json"], "control.yml")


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


def visual_len(s: str) -> int:
    """计算字符串在等宽字体下的视觉显示宽度 (全角宽字符计为 2 列，半角字符计为 1 列)"""
    w = 0
    for ch in s:
        if unicodedata.east_asian_width(ch) in ('F', 'W'):
            w += 2
        else:
            w += 1
    return w


def pad_to(code_str: str, target_col: int) -> str:
    """将代码串右侧补齐空格，使行尾注释在视觉上对齐至指定列 target_col"""
    cur = visual_len(code_str)
    pad = max(1, target_col - cur)
    return code_str + (" " * pad)


def load_config(file_path):
    """
    通用配置加载器：支持 YAML (.yml, .yaml) 与 JSON/JSONC (.json)
    原生支持 # 注释与 // 注释，保证表格式对齐的配置文件流畅解析。
    """
    path = Path(file_path)
    if not path.exists():
        return None
    content = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()

    if suffix in [".yml", ".yaml"]:
        try:
            import yaml
            return yaml.safe_load(content)
        except Exception:
            pass

    # JSON / JSONC 预处理模式
    pattern = r'("(?:\\.|[^"\\])*")|//.*?$|/\*.*?\*/'
    def _replacer(m):
        return m.group(1) if m.group(1) else ""
    cleaned = re.sub(pattern, _replacer, content, flags=re.MULTILINE | re.DOTALL)
    cleaned = re.sub(r',\s*([\]}])', r'\1', cleaned)
    return json.loads(cleaned)

load_json_config = load_config
