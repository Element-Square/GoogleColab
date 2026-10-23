"""
Cloudflare 路由 Code 资源池管理器
--------------------------------------------------------
功能：
1. 从 codes.txt 自动读取所有预先配置的 100+ 路由子域名代码 (如 k7m2qx, p4n8wd...)
2. 线程安全与互斥分配：确保每个正在运行的 Colab 账号独占一个 Code，绝不重复冲突
3. 自动回收释放机制：任务执行完毕、异常退出或 Ctrl+C 中断时，自动释放 Code 回池
4. 状态持久化：实时保存分配状态到 code_pool_state.yml，支持监控与断电恢复
"""

import os
import json
import time
import random
import threading
from pathlib import Path
from contextlib import contextmanager
from typing import List, Dict, Optional, Tuple, Any

import config


def _build_code_pool_rows(state: Dict[str, Any], is_yaml: bool = True) -> List[Tuple[str, str]]:
    """抽离通用的 Code 状态池行级内容与注释生成逻辑 (消除 YAML 与 JSON 的冗余代码)"""
    cm = "#" if is_yaml else "//"
    lines = []
    total_codes = state.get("total_codes_count", len(state.get("all_codes", [])))

    if is_yaml:
        lines.append((f'total_codes_count: {total_codes}', f"{cm} 路由节点总数: 资源池支持的 Code 容量上限"))
        lines.append(('all_codes:', f"{cm} 路由节点清单: 全部候选 Cloudflare 穿透子域名代码列表"))
    else:
        lines.append(("{", f"{cm} 资源池状态开始: Cloudflare 穿透路由分配控制中心"))
        lines.append((f'  "total_codes_count": {total_codes},', f"{cm} 路由节点总数: 资源池支持的 Code 容量上限"))
        lines.append(('  "all_codes": [', f"{cm} 路由节点清单: 全部候选 Cloudflare 穿透子域名代码"))

    all_codes = state.get("all_codes", [])
    allocated = state.get("allocated", {})

    for i, c in enumerate(all_codes):
        if is_yaml:
            code_line = f'  - "{c}"'
        else:
            comma = "," if i < len(all_codes) - 1 else ""
            code_line = f'    "{c}"{comma}'

        if c in allocated:
            acc = allocated[c].get("account_id", "未知账号")
            comment = f"{cm} 路由候选节点: 节点 {c} (已分配至 {acc})"
        else:
            comment = f"{cm} 路由候选节点: 节点 {c} (空闲就绪待分配)"
        lines.append((code_line, comment))

    if not is_yaml:
        lines.append(("  ],", f"{cm} 路由清单结束: 全部候选子域名代码列表闭合"))

    if is_yaml:
        lines.append(('allocated:', f"{cm} 占用映射字典: 记录当前正在占用的账号与节点映射"))
    else:
        lines.append(('  "allocated": {', f"{cm} 占用映射字典: 记录当前正在占用的账号与节点映射"))

    alloc_items = list(allocated.items())
    for i, (code, info) in enumerate(alloc_items):
        if is_yaml:
            lines.append((f'  "{code}":', f"{cm} 占用实例详情: 节点 {code} 运行时分配映射"))
            lines.append((f'    account_id: "{info.get("account_id", "")}"', f"{cm} 绑定账号标识: 占用该节点的 Google 登录邮箱"))
            lines.append((f'    allocated_at: "{info.get("allocated_at", "")}"', f"{cm} 节点分配时间: 独占分配成功的时间戳记录"))
            lines.append((f'    url: "{info.get("url", "")}"', f"{cm} 节点公网地址: 经典前端 Web 访问 URL"))
            lines.append((f'    status: "{info.get("status", "in_use")}"', f"{cm} 节点占用状态: in_use 标识当前处于活跃占用中"))
        else:
            comma_block = "," if i < len(alloc_items) - 1 else ""
            lines.append((f'    "{code}": {{', f"{cm} 占用实例项开始: 节点 {code} 运行时分配详情"))
            lines.append((f'      "account_id": "{info.get("account_id", "")}",', f"{cm} 绑定账号标识: 占用该节点的 Google 登录邮箱"))
            lines.append((f'      "allocated_at": "{info.get("allocated_at", "")}",', f"{cm} 节点分配时间: 独占分配成功的时间戳记录"))
            lines.append((f'      "url": "{info.get("url", "")}",', f"{cm} 节点公网地址: 经典前端 Web 访问 URL"))
            lines.append((f'      "status": "{info.get("status", "in_use")}"', f"{cm} 节点占用状态: in_use 标识当前处于活跃占用中"))
            lines.append((f'    }}{comma_block}', f"{cm} 占用实例项结束: 节点 {code} 映射信息定义完毕"))

    if is_yaml:
        lines.append((f'last_updated: "{state.get("last_updated", "")}"', f"{cm} 状态同步时间: 状态文件最后持久化落盘时间戳"))
    else:
        lines.append(("  },", f"{cm} 占用映射结束: 全部已分配路由实例列表闭合"))
        lines.append((f'  "last_updated": "{state.get("last_updated", "")}"', f"{cm} 状态同步时间: 状态文件最后持久化落盘时间戳"))
        lines.append(("}", f"{cm} 资源池状态结束: 全部分配与候选状态配置闭合"))

    return lines


def _format_code_pool_state(state: Dict[str, Any], is_yaml: bool = True) -> str:
    """生成带表格式垂直对齐注释的 code_pool_state 格式化内容 (统一复用底层逻辑)"""
    rows = _build_code_pool_rows(state, is_yaml=is_yaml)
    max_len = max(config.visual_len(c) for c, _ in rows)
    target_col = max(68, max_len + 4)
    return "\n".join(config.pad_to(c, target_col) + comment for c, comment in rows) + "\n"


def format_code_pool_state_yml(state: Dict[str, Any]) -> str:
    """生成带表格式垂直对齐 # 注释的 code_pool_state.yml 格式化内容"""
    return _format_code_pool_state(state, is_yaml=True)


def format_code_pool_state_json(state: Dict[str, Any]) -> str:
    """生成带表格式垂直对齐 // 注释的 code_pool_state.json 格式化内容"""
    return _format_code_pool_state(state, is_yaml=False)



class CodePoolManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(CodePoolManager, cls).__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self.codes_file = Path(config.CODES_FILE)
        self.state_file = Path(config.get_code_pool_state_file())
        self.file_lock = threading.Lock()
        self._ensure_initialized()
        self._initialized = True

    def _read_raw_codes(self) -> List[str]:
        """从 codes.txt 读取所有合法 code 清单"""
        if not self.codes_file.exists():
            raise FileNotFoundError(f"未找到 codes.txt 文件: {self.codes_file.resolve()}")
        codes = []
        with open(self.codes_file, "r", encoding="utf-8") as f:
            for line in f:
                c = line.strip()
                if c and not c.startswith("#"):
                    codes.append(c)
        return codes

    def _ensure_initialized(self):
        """确保状态文件已初始化"""
        with self.file_lock:
            raw_codes = self._read_raw_codes()
            if not self.state_file.exists():
                init_state = {
                    "total_codes_count": len(raw_codes),
                    "all_codes": raw_codes,
                    "allocated": {},
                    "last_updated": time.strftime("%Y-%m-%d %H:%M:%S")
                }
                self._save_state_unlocked(init_state)
            else:
                state = self._load_state_unlocked()
                current_all = set(state.get("all_codes", []))
                for c in raw_codes:
                    if c not in current_all:
                        state.setdefault("all_codes", []).append(c)
                state["total_codes_count"] = len(state["all_codes"])
                self._save_state_unlocked(state)

    def _load_state_unlocked(self) -> Dict[str, Any]:
        """读取持久化状态文件 (优先 YAML，兼容 JSONC)"""
        try:
            res = config.load_config(self.state_file)
            if isinstance(res, dict) and "all_codes" in res:
                return res
            return {"all_codes": self._read_raw_codes(), "allocated": {}}
        except Exception:
            return {"all_codes": self._read_raw_codes(), "allocated": {}}

    def _save_state_unlocked(self, state: Dict[str, Any]):
        """保存持久化状态文件，优先保存为 code_pool_state.yml 并保持表格式对齐注释格式与统一缩进"""
        state["last_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        tmp_file = self.state_file.with_suffix(".tmp")
        try:
            if self.state_file.suffix.lower() in [".yml", ".yaml"]:
                content = format_code_pool_state_yml(state)
            else:
                content = format_code_pool_state_json(state)
            with open(tmp_file, "w", encoding="utf-8") as f:
                f.write(content)
        except Exception:
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=False)
        tmp_file.replace(self.state_file)

    def allocate(
        self,
        account_id: str,
        strategy: str = "random",
        preferred_code: Optional[str] = None
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        为指定账号独占分配一个空闲的 Cloudflare 路由 Code。
        核心规则:
            1. 正在被占用的 Code (occupied) 绝不重复使用！
            2. 仅从空闲可用 Code 集合 (available_codes) 中动态调节分配。
            3. 若账号已有合法占用中的 Code，保持独占复用。
        """
        with self.file_lock:
            state = self._load_state_unlocked()
            allocated: Dict[str, Any] = state.get("allocated") or {}
            all_codes: List[str] = state.get("all_codes") or []

            # 1. 检查该账号是否已经持有一个正在使用的 Code (复用避免冲突)
            for c, info in allocated.items():
                if info.get("account_id") == account_id:
                    url = info.get("url")
                    return c, url

            # 2. 动态调节：计算当前所有未被占用的空闲 Codes
            occupied_codes = set(allocated.keys())
            available_codes = [c for c in all_codes if c not in occupied_codes]

            if not available_codes:
                return None, None

            target_code = None

            # 3. 若账号有指定 Code，检查是否已被占用
            if preferred_code and preferred_code in all_codes:
                if preferred_code not in occupied_codes:
                    target_code = preferred_code

            # 4. 根据策略动态挑选 Code (精准判断 strategy 优先级)
            if not target_code:
                if strategy and strategy.strip():
                    is_random = (strategy.strip().lower() == "random")
                else:
                    is_random = getattr(config, "RANDOM_CODE_ALLOCATION", True)

                if is_random:
                    target_code = random.choice(available_codes)
                else:
                    target_code = available_codes[0]

            # 5. 锁定并持久化分配
            access_url = f"https://{target_code}.{config.DEFAULT_DOMAIN}/?frontend=classic"
            allocated[target_code] = {
                "account_id": account_id,
                "allocated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "url": access_url,
                "status": "in_use"
            }
            state["allocated"] = allocated
            self._save_state_unlocked(state)
            return target_code, access_url

    def release(self, code_or_account_id: str) -> bool:
        """释放指定的 Code 或该账号名下持有的 Code，安全归还到空闲资源池"""
        with self.file_lock:
            state = self._load_state_unlocked()
            allocated: Dict[str, Any] = state.get("allocated") or {}

            codes_to_delete = []
            if code_or_account_id in allocated:
                codes_to_delete.append(code_or_account_id)
            for c, info in list(allocated.items()):
                if info.get("account_id") == code_or_account_id and c not in codes_to_delete:
                    codes_to_delete.append(c)

            if not codes_to_delete:
                return False

            for c in codes_to_delete:
                allocated.pop(c, None)

            state["allocated"] = allocated
            self._save_state_unlocked(state)
            return True

    def reset_all(self):
        """重置所有分配，释放所有 code"""
        with self.file_lock:
            state = self._load_state_unlocked()
            state["allocated"] = {}
            self._save_state_unlocked(state)

    def get_status(self) -> Dict[str, Any]:
        """获取当前资源池实时使用状态"""
        with self.file_lock:
            state = self._load_state_unlocked()
            all_codes = state.get("all_codes") or []
            allocated = state.get("allocated") or {}
            return {
                "total": len(all_codes),
                "in_use_count": len(allocated),
                "available_count": len(all_codes) - len(allocated),
                "allocated_details": allocated
            }

    @contextmanager
    def acquire(self, account_id: str):
        """上下文管理器：在 with 代码块中独占 code，退出时自动释放"""
        code, url = self.allocate(account_id)
        if not code:
            raise RuntimeError("Code 资源池已耗尽！无可用的空闲路由 Code (当前已全部分配)。")
        try:
            yield code, url
        finally:
            self.release(code)


# 单例导出
code_pool = CodePoolManager()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Code 资源池管理工具")
    parser.add_argument("--status", "-s", action="store_true", help="查看资源池当前分配状态")
    parser.add_argument("--reset", action="store_true", help="强制重置并释放所有已占用的 Codes")
    parser.add_argument("--allocate", type=str, metavar="ACCOUNT", help="为指定账号测试分配一个 Code")
    parser.add_argument("--release", type=str, metavar="CODE_OR_ACCOUNT", help="释放指定 Code 或账号")
    args = parser.parse_args()

    if args.status:
        st = code_pool.get_status()
        print("=" * 60)
        print("📊 Cloudflare 路由 Code 资源池状态:")
        print(f"  • 总 Codes 数量:  {st['total']}")
        print(f"  • 当前使用中:      {st['in_use_count']}")
        print(f"  • 当前空闲可用:    {st['available_count']}")
        print("=" * 60)
        if st["allocated_details"]:
            print("正在使用的路由列表:")
            for c, info in st["allocated_details"].items():
                print(f"  - [{c}] 账号: {info['account_id']} | 访问: {info['url']} (分配于 {info['allocated_at']})")
        else:
            print("所有 Codes 均处于空闲状态，随时可分配。")
        print("=" * 60)
    elif args.reset:
        code_pool.reset_all()
        print("[SUCCESS] 已重置并释放所有 Codes！")
    elif args.allocate:
        c, u = code_pool.allocate(args.allocate)
        if c:
            print(f"[SUCCESS] 成功为账号 [{args.allocate}] 分配 Code: {c} | 访问地址: {u}")
        else:
            print("[ERROR] 资源池已耗尽，无法分配！")
    elif args.release:
        ok = code_pool.release(args.release)
        if ok:
            print(f"[SUCCESS] 成功释放: {args.release}")
        else:
            print(f"[WARN] 未找到占用中的 Code 或账号: {args.release}")
    else:
        parser.print_help()
