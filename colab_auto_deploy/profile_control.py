"""
Google Colab 多账号参数化综合控制程序 (Profile Control Engine)
------------------------------------------------------------------
功能：
1. 读取 control.yml 中的参数配置（全局控制、指定账号、单账号参数重载等）
2. 支持命令行参数即时覆盖 control.yml，支持自由切换 GPU 类型、无头/有头模式、Notebook 等
3. 统一调度并执行：deploy (批量部署), login (账号授权), status (状态监控), release (释放路由)
"""

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import os
import time
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Any, Optional, Tuple, Union

import config
from code_pool import code_pool
from colab_controller import ColabController
from login_helper import get_configured_accounts, check_auth_status, open_native_chrome_login, login_and_capture


def load_control_config(file_path: Optional[Path] = None) -> Dict[str, Any]:
    """读取 accounts.yml 控制配置，若不存在则返回标准默认配置"""
    cfg_file = file_path or config.get_control_file()
    if not cfg_file.exists():
        default_cfg = {
            "global_settings": {
                "action": "deploy",
                "headless": False,
                "auto_open_browser": True,
                "target_hardware": getattr(config, "DEFAULT_TARGET_HARDWARE", ["G4", "A100", "L4", "T4"]),
                "high_ram": True,
                "code_allocation_strategy": "random",
                "random_code_allocation": True,
                "deploy_code_file": getattr(config, "DEFAULT_DEPLOY_CODE_FILE", "Ai 生图 视频/google colad 部署指南/Google Colab 部署 MiniMax-H3 + Qwen2.1.md"),
                "max_workers": 1,
                "keep_alive": True,
                "keep_alive_interval_sec": 60,
                "auto_drive_mount": True,
                "page_timeout_sec": 120,
                "monitor_timeout_sec": 900,
                "proxy_server": getattr(config, "PROXY_SERVER", "")
            },
            "target_accounts": [],
            "account_overrides": {},
            "accounts": []
        }
        try:
            import yaml
            with open(cfg_file, "w", encoding="utf-8") as f:
                yaml.dump(default_cfg, f, allow_unicode=True, sort_keys=False)
        except Exception:
            pass
        return default_cfg

    try:
        cfg = config.load_config(cfg_file)
        return cfg if cfg is not None else {}
    except Exception as e:
        print(f"[WARN] 读取控制配置文件失败: {e}，将使用内存默认参数。")
        return {}


def get_merged_account_settings(cfg: Dict[str, Any], email: str, cli_overrides: Dict[str, Any], account_dict: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """合并四层配置：全局基线 (global_settings) -> 账号实体属性 (accounts) -> 独立覆盖区 (account_overrides) -> 命令行临时最高优先级覆盖"""
    settings = dict(cfg.get("global_settings", {}))
    clean_email = email.strip().lower()

    # 1. 若未显式传入 account_dict，尝试从 cfg["accounts"] 中检索匹配的账号对象 (忽略大小写与首尾空格)
    if account_dict is None:
        raw_accounts = cfg.get("accounts", [])
        if isinstance(raw_accounts, list):
            for acc in raw_accounts:
                if isinstance(acc, dict) and str(acc.get("email", "")).strip().lower() == clean_email:
                    account_dict = acc
                    break

    account_level_overrides = {}
    # 2. 将账号自身内联定义的调度控制属性（如 headless, auto_open_browser, deploy_code_file 等）合并进 settings
    if account_dict and isinstance(account_dict, dict):
        credential_keys = {"email", "password", "recovery_email", "totp_secret", "notes"}
        for k, v in account_dict.items():
            if k not in credential_keys and v is not None:
                # 若属性为字符串且留空 (如 deploy_code_file: "")，说明意图继承全局配置，不冲掉已有全局值
                if isinstance(v, str) and not v.strip() and k in settings and str(settings[k]).strip():
                    continue
                # 若属性为列表且为空 (如 target_hardware: [])，保留全局算力候选
                if isinstance(v, list) and not v and k in settings and settings[k]:
                    continue
                settings[k] = v
                account_level_overrides[k] = v

    # 3. 兼容传统独立的 account_overrides 覆盖区 (若存在且有匹配项，支持大小写容错)
    raw_overrides = cfg.get("account_overrides", {})
    if isinstance(raw_overrides, dict):
        matched_overrides = {}
        for ok, ov in raw_overrides.items():
            if str(ok).strip().lower() == clean_email and isinstance(ov, dict):
                matched_overrides = ov
                break
        for k, v in matched_overrides.items():
            if v is not None:
                if isinstance(v, str) and not v.strip() and k in settings and str(settings[k]).strip():
                    continue
                if isinstance(v, list) and not v and k in settings and settings[k]:
                    continue
                settings[k] = v
                account_level_overrides[k] = v

    # 4. 命令行临时覆盖（非 None 的项，最高优先级）
    for k, v in cli_overrides.items():
        if v is not None:
            settings[k] = v

    # 规范化 headless 与 auto_open_browser 优先级关系
    # 优先级顺序：CLI 显式参数 > 账号专属覆盖项 > 全局默认值
    if cli_overrides.get("headless") is not None:
        settings["headless"] = bool(cli_overrides["headless"])
        settings["auto_open_browser"] = not settings["headless"]
    elif cli_overrides.get("auto_open_browser") is not None:
        settings["auto_open_browser"] = bool(cli_overrides["auto_open_browser"])
        settings["headless"] = not settings["auto_open_browser"]
    elif "headless" in account_level_overrides and account_level_overrides["headless"] is not None:
        settings["headless"] = bool(account_level_overrides["headless"])
        settings["auto_open_browser"] = not settings["headless"]
    elif "auto_open_browser" in account_level_overrides and account_level_overrides["auto_open_browser"] is not None:
        settings["auto_open_browser"] = bool(account_level_overrides["auto_open_browser"])
        settings["headless"] = not settings["auto_open_browser"]
    elif "auto_open_browser" in settings:
        settings["headless"] = not bool(settings["auto_open_browser"])
    elif "headless" in settings:
        settings["auto_open_browser"] = not bool(settings["headless"])

    return settings


def execute_status(cfg: Dict[str, Any]):
    """展示当前系统配置、账号授权情况及 Code 资源池分配状态"""
    print("\n" + "=" * 75)
    print("⚙️  【参数控制程序】实时状态监控看板")
    print("=" * 75)
    g = cfg.get("global_settings", {})
    auto_open = g.get('auto_open_browser', not g.get('headless', True))
    cfg_name = config.get_control_file().name
    acc_name = config.get_accounts_file().name
    print(f"📌 全局统一控制参数 ({cfg_name}):")
    print(f"  • 默认执行动作 (Action)  : {g.get('action', 'deploy')}")
    print(f"  • 自动打开浏览器窗口     : {'✅ 开启 (真实系统 Chrome 窗口直接弹出)' if auto_open else '❌ 关闭 (无头静默运行)'}")
    print(f"  • 目标硬件算力 (GPU)     : {g.get('target_hardware', getattr(config, 'DEFAULT_TARGET_HARDWARE', ['G4', 'A100', 'L4', 'T4']))} (支持多选回退)")
    print(f"  • 默认高内存 (High-RAM)  : {'开启 (能选即选)' if g.get('high_ram', True) else '关闭'}")
    strat = g.get('code_allocation_strategy', 'random')
    print(f"  • 路由分配策略 (Strategy): {'🎲 随机动态挑选 (已占用绝不重复)' if strat == 'random' else '按序挑选 (避开已占用)'}")
    print(f"  • 部署代码文件 (CodeFile): {g.get('deploy_code_file', '未配置')}")
    print(f"  • 最大并发数 (Workers)   : {g.get('max_workers', 1)}")
    print(f"  • 保活心跳状态 (KeepAlive): {'开启' if g.get('keep_alive', True) else '关闭'}")
    print(f"  • 本地代理 (ProxyServer) : {g.get('proxy_server', '未配置')}")

    target_accs = cfg.get("target_accounts", [])
    if target_accs:
        print(f"  • 过滤器限定目标账号     : {', '.join(target_accs)}")
    else:
        print(f"  • 过滤器限定目标账号     : 全部已启用账号 ({acc_name})")

    # 打印账号状态 (复用已加载的 accounts 列表，避免二次读盘)
    check_auth_status(cfg.get("accounts"))

    # 打印 Code 资源池状态
    st = code_pool.get_status()
    print("📡 Cloudflare 路由资源池状态:")
    print(f"  • 总 Codes: {st['total']} | 已分配: {st['in_use_count']} | 空闲可用: {st['available_count']}")
    if st["allocated_details"]:
        print("  当前分配详情:")
        for c, inf in st["allocated_details"].items():
            print(f"    - {inf.get('account_id', 'Unknown')} => [{c}] {inf['url']}")
    print("=" * 75 + "\n")


def execute_release(cfg: Dict[str, Any]):
    """强制释放重置所有 Codes"""
    print("\n♻️  正在重置并释放所有已占用的 Cloudflare 路由 Codes...")
    code_pool.reset_all()
    print("[SUCCESS] 已重置并释放所有 Codes！\n")


def _worker_terminate_single(acc: Dict[str, Any], target_session: Optional[str] = None) -> Dict[str, Any]:
    """单账号会话终止工作子任务 (在独立线程中运行)"""
    email = acc.get("email")
    nb_url = acc.get("notebook_url", "").strip()
    controller = ColabController(
        email=email,
        notebook_url=nb_url,
        headless=False
    )
    try:
        print(f"🚀 [{email}] 并发线程启动: 正在调起会话管理...")
        started = controller.start()
        if not started:
            print(f"❌ [{email}] 启动浏览器或登录态校验失败，无法连接会话！")
            return {"account": email, "status": "Failed", "closed": 0, "msg": "连接失败"}

        if target_session:
            ok = controller.terminate_session(target_session)
            return {
                "account": email,
                "status": "Success" if ok else "Failed",
                "closed": 1 if ok else 0,
                "msg": f"指定关闭 [{target_session}]"
            }
        else:
            res = controller.terminate_all_sessions(include_current=True)
            return {
                "account": email,
                "status": "Success",
                "closed": res.get("terminated_count", 0),
                "msg": "所有会话已释放"
            }
    except Exception as e:
        print(f"❌ [{email}] 释放会话异常: {e}")
        return {"account": email, "status": "Error", "closed": 0, "msg": str(e)}
    finally:
        controller.close(keep_chrome=False, release_code=True)


def execute_terminate(
    cfg: Dict[str, Any],
    target_emails: Optional[List[str]] = None,
    target_session: Optional[str] = None,
    workers: Optional[int] = None
):
    """
    多账号并发快速释放/关闭 Colab 远端会话，彻底停止消耗 Google 计算额度
    - 若 target_session 指定: 仅关闭匹配该名称或序号的特定会话
    - 若 target_session 未指定: 一键释放目标账号名下的所有会话 (清空 GPU/CPU 算力占用并释放 Code)
    """
    all_accounts = cfg.get("accounts") or get_configured_accounts()
    if not all_accounts:
        print(f"[!] 未在 {config.get_accounts_file().name} 中找到任何账号配置！")
        return

    active_accounts = config.filter_accounts(all_accounts, target_emails=target_emails, only_enabled=True)
    if not active_accounts:
        print("[!] 没有符合条件的已启用账号！")
        return

    max_workers = workers or len(active_accounts) or 1
    max_workers = max(1, min(len(active_accounts), max_workers))

    print("\n" + "=" * 75)
    print("🛑 【会话释放引擎】正在快速并发终止 Colab 远端运行中会话，停止账户计费...")
    print(f"📋 目标账号清单: {[a['email'] for a in active_accounts]}")
    print(f"⚡ 并发加速线程: {max_workers} (多账号同时并行处理)")
    if target_session:
        print(f"🎯 指定终止会话: {target_session}")
    else:
        print("⚡ 释放模式: 一键清空所有远端活跃会话 (含后台其他占用)")
    print("=" * 75 + "\n")

    summary = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(_worker_terminate_single, acc, target_session): acc.get("email")
            for acc in active_accounts
        }
        for future in as_completed(future_map):
            acc_email = future_map[future]
            try:
                res = future.result()
                summary.append(res)
                print(f"✨ [{acc_email}] 释放完成: 状态={res['status']} | 终止数={res['closed']} | 详情={res['msg']}")
            except Exception as e:
                print(f"❌ [{acc_email}] 线程异常: {e}")
                summary.append({"account": acc_email, "status": "Exception", "closed": 0, "msg": str(e)})

    print("\n" + "=" * 75)
    print("🎉 并发会话释放全部执行完毕！汇总统计:")
    for s in summary:
        print(f"  • [{s['account']}] => 状态: {s['status']} | 已终止会话数: {s['closed']} | 详情: {s['msg']}")
    print("=" * 75 + "\n")


def _worker_list_sessions_single(acc: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    email = acc.get("email")
    nb_url = acc.get("notebook_url", "").strip()
    controller = ColabController(
        email=email,
        notebook_url=nb_url,
        headless=False
    )
    try:
        started = controller.start()
        if not started:
            return email, []
        return email, controller.list_active_sessions()
    except Exception as e:
        logger.debug(f"[{email}] 查询会话异常: {e}")
        return email, []
    finally:
        controller.close(keep_chrome=True, release_code=False)


def execute_list_sessions(
    cfg: Dict[str, Any],
    target_emails: Optional[List[str]] = None,
    workers: Optional[int] = None
):
    """并发查询并列出各账号下当前所有正在进行的会话"""
    all_accounts = cfg.get("accounts") or get_configured_accounts()
    active_accounts = config.filter_accounts(all_accounts, target_emails=target_emails, only_enabled=True)

    max_workers = workers or len(active_accounts) or 1
    print("\n" + "=" * 75)
    print(f"🔍 正在并发查询 Colab 活跃会话列表 (并发数: {max_workers})...")
    print("=" * 75)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(_worker_list_sessions_single, acc): acc.get("email")
            for acc in active_accounts
        }
        for future in as_completed(future_map):
            acc_email = future_map[future]
            try:
                email, sessions = future.result()
                print(f"\n📋 账号: [{email}]")
                if not sessions:
                    print("  ℹ️ 暂无正在进行的会话 (当前未消耗算力点数)")
                else:
                    for s in sessions:
                        cur_tag = " [当前会话]" if s.get("is_current") else ""
                        print(f"  • [{s.get('index')}] {s.get('name')}{cur_tag} | 算力: {s.get('hardware')} | 详情: {s.get('raw_text')}")
            except Exception as e:
                print(f"\n❌ [{acc_email}] 查询会话异常: {e}")

    print("\n" + "=" * 75 + "\n")


def execute_login(cfg: Dict[str, Any], target_emails: Optional[List[str]] = None, native: bool = True):
    """为指定账号执行登录授权捕获"""
    all_accounts = cfg.get("accounts") or get_configured_accounts()
    if not all_accounts:
        print(f"[!] {config.get_accounts_file().name} 中未发现任何账号，请先配置。")
        return

    to_login = config.filter_accounts(all_accounts, target_emails=target_emails, only_enabled=True)
    if not to_login:
        print(f"[!] 未找到匹配的登录账号 (指定过滤: {target_emails})！")
        return

    print(f"\n🔑 开始执行账号登录流程 (账号数: {len(to_login)}, 模式: {'原生Chrome安全模式' if native else 'Playwright自动化'})...")
    for acc in to_login:
        if native:
            open_native_chrome_login(acc)
        else:
            login_and_capture(acc, headless=False)


def run_worker_task(acc_info: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    """单账号调度部署任务"""
    email = acc_info.get("email", "")
    controller = None
    success = False
    nb_url = acc_info.get("notebook_url", "").strip() or settings.get("notebook_url", "").strip()
    headless = settings.get("headless", True)
    
    gpu_target = acc_info.get("target_hardware") or settings.get("target_hardware", getattr(config, "DEFAULT_TARGET_HARDWARE", ["G4", "A100", "L4", "T4"]))
    high_ram = acc_info.get("high_ram") if "high_ram" in acc_info else settings.get("high_ram", True)
    monitor_timeout = settings.get("monitor_timeout_sec", 900)
    keep_alive = settings.get("keep_alive", True)

    code_file = (
        (acc_info.get("deploy_code_file") or "").strip()
        or (settings.get("deploy_code_file") or "").strip()
        or getattr(config, "DEFAULT_DEPLOY_CODE_FILE", None)
    )
    if nb_url:
        nb_disp = f"账号专属笔记本: {nb_url[:40]}..."
    else:
        nb_disp = f"未指定笔记本 -> 将自动从代码文件新建部署 ({Path(code_file).name if code_file else '默认'})"

    code_strategy = settings.get("code_allocation_strategy", "random")
    preferred_code = settings.get("assigned_code")

    hw_disp = gpu_target if isinstance(gpu_target, list) else [gpu_target]
    print(f"\n🚀 [{email}] 调度启动: GPU候选={hw_disp} | High-RAM={high_ram} | 路由策略={code_strategy} | Headless={headless} | 目标={nb_disp}")

    # 前置安全认证拦截：严防在未登录时调起带 CDP 的自动化控制器导致触发 Google「此浏览器或应用可能不安全」
    if not config.is_account_authenticated(email):
        print(f"\n⚠️ 账号 [{email}] 尚未授权登录 (未检测到有效 Google 核心会话凭据)！")
        print(f"🚀 正在为您自动调起桌面原生 Chrome 进行安全登录 (防拦截安全模式)...")
        from login_helper import open_native_chrome_login
        open_native_chrome_login(acc_info, and_deploy=False)
        if not config.is_account_authenticated(email):
            print(f"❌ 账号 [{email}] 未完成安全登录授权，已跳过本次部署任务！")
            return {
                "account": email,
                "status": "Unauthenticated",
                "code": "N/A",
                "url": "N/A",
                "real_gpu": "N/A",
                "real_vram": 0,
                "real_ram": 0,
                "units_status": "未授权",
                "error": "账号未登录 Google"
            }

    controller = ColabController(
        email=email,
        notebook_url=nb_url,
        deploy_code_file=code_file,
        target_hardware=gpu_target,
        high_ram=high_ram,
        code_strategy=code_strategy,
        preferred_code=preferred_code,
        headless=headless
    )
    try:
        start_ok = controller.start()
        if not start_ok:
            controller.close()
            return {
                "account": email,
                "status": "Failed",
                "code": "N/A",
                "url": "N/A",
                "error": "启动浏览器或登录态校验失败"
            }

        code = controller.allocated_code
        url = controller.allocated_url
        print(f"📡 [{email}] 成功分配到独占路由: [{code}] -> {url}")

        # 设置 GPU 算力 (多选回退) 与 High-RAM
        controller.check_and_set_hardware_accelerator(targets=gpu_target, high_ram=high_ram)
        
        # 触发运行全部
        controller.trigger_run_all()

        # 监控输出状态
        res = controller.monitor_and_capture_output(wait_timeout_sec=monitor_timeout)

        terminate_after_deploy = settings.get("terminate_after_deploy", False)
        if terminate_after_deploy:
            print(f"\n🛑 [{email}] 部署与日志检测已确认完成！按策略自动执行「断开连接并删除运行时」，彻底停止账户计费...")
            controller.terminate_all_sessions(include_current=True)
            success = True
        elif keep_alive:
            controller.inject_anti_idle_heartbeat()
            success = True
        else:
            success = True

        real_hw = res.get("real_hardware", {}) or getattr(controller, "actual_hardware", {})
        return {
            "account": email,
            "status": res.get("status", "Success"),
            "code": code,
            "url": res.get("url") or url,
            "real_gpu": real_hw.get("gpu_name", "未知显卡"),
            "real_vram": real_hw.get("gpu_vram_total_gb", 0),
            "real_ram": real_hw.get("system_ram_total_gb", 0),
            "units_status": real_hw.get("compute_units_status", "未知"),
            "error": res.get("message", "")
        }
    except Exception as e:
        success = False
        print(f"\n❌ [{email}] 执行异常: {e}")
        return {
            "account": email,
            "status": "Error",
            "code": getattr(controller, "allocated_code", "N/A"),
            "url": getattr(controller, "allocated_url", "N/A"),
            "real_gpu": "N/A",
            "real_vram": 0,
            "real_ram": 0,
            "units_status": "异常",
            "error": str(e)
        }
    finally:
        if controller is not None:
            terminate_after_deploy = settings.get("terminate_after_deploy", False)
            if success and keep_alive and not terminate_after_deploy:
                # 成功且保活：保持真实桌面 Chrome 窗口与页面内心跳运行，断开 Playwright 释放线程环境，确保后续账号顺畅调度
                controller.close(keep_chrome=True, release_code=False)
            else:
                # 释放会话完成、失败或无需保活：清理窗口并释放 Code 资源
                controller.close(keep_chrome=False, release_code=True)



def execute_deploy(cfg: Dict[str, Any], cli_overrides: Dict[str, Any]):
    """执行批量并发/单账号部署调度"""
    all_accounts = cfg.get("accounts") or get_configured_accounts()
    if not all_accounts:
        print(f"[!] 未在 {config.get_accounts_file().name} 中找到任何账号配置！")
        return

    # 1. 过滤要执行的账号
    target_filter = cli_overrides.get("target_accounts") or cfg.get("target_accounts", [])
    active_accounts = config.filter_accounts(all_accounts, target_emails=target_filter, only_enabled=True)

    if not active_accounts:
        print(f"[!] 没有符合调度条件的已启用账号 (筛选器: {target_filter})！")
        return

    max_workers = cli_overrides.get("max_workers") or cfg.get("global_settings", {}).get("max_workers", 1)
    pool_status = code_pool.get_status()

    print("\n" + "=" * 75)
    print(f"🚀 【参数控制引擎】启动 Colab 自动化部署")
    print(f"📋 待部署账号清单: {[a['email'] for a in active_accounts]}")
    print(f"⚡ 最大并发并发数: {max_workers} | 剩余可用路由 Codes: {pool_status['available_count']}")
    print("=" * 75)

    if pool_status['available_count'] < len(active_accounts):
        print(f"[WARN] 警告：当前可用路由 Code ({pool_status['available_count']}) 少于调度账号数 ({len(active_accounts)})！")

    # 提前为所有未认证账号引导安全登录（单线程依次完成，防并发冲突与 Google 拦截）
    unauth_accs = [a for a in active_accounts if not config.is_account_authenticated(a.get("email"))]
    if unauth_accs:
        print(f"\n⚠️ 检测到有 {len(unauth_accs)} 个待部署账号尚未完成安全登录授权:")
        for ua in unauth_accs:
            print(f"   • {ua.get('email')}")
        print("🚀 正在为您调起原生 Chrome 窗口进行安全登录 (防拦截模式)...")
        from login_helper import open_native_chrome_login
        for ua in unauth_accs:
            open_native_chrome_login(ua, and_deploy=False)

    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_acc = {}
        for acc in active_accounts:
            email = acc.get("email")
            merged_settings = get_merged_account_settings(cfg, email, cli_overrides, acc)
            future = executor.submit(run_worker_task, acc, merged_settings)
            future_to_acc[future] = email

        for future in as_completed(future_to_acc):
            acc_email = future_to_acc[future]
            try:
                res = future.result()
                results.append(res)
                print(f"\n✨ [{acc_email}] 运行结果: 状态={res['status']} | 真实硬件={res.get('real_gpu','未知')} ({res.get('real_vram',0)}GB 显存 / {res.get('real_ram',0)}GB 内存) | 额度={res.get('units_status','未知')} | 实际访问地址={res['url']}")
            except Exception as e:
                print(f"\n❌ [{acc_email}] 异常错误: {e}")
                results.append({"account": acc_email, "status": "Exception", "code": "N/A", "url": "N/A", "real_gpu": "N/A", "real_vram": 0, "real_ram": 0, "units_status": "异常", "error": str(e)})

    # 输出汇总报表
    out_file = config.BASE_DIR / "deployed_instances.tsv"
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("Account_Email\tActual_GPU\tActual_RAM\tCompute_Units\tCode\tStatus\tAccess_URL\tTimestamp\n")
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        for r in results:
            f.write(f"{r['account']}\t{r.get('real_gpu','N/A')}\t{r.get('real_ram','N/A')}GB\t{r.get('units_status','N/A')}\t{r.get('code','N/A')}\t{r['status']}\t{r.get('url','N/A')}\t{now_str}\n")

    print("\n" + "=" * 75)
    print(f"🎉 调度执行完毕！真实硬件与访问报表已保存: {out_file.resolve()}")
    print("=" * 75 + "\n")

    terminate_after_deploy = cli_overrides.get("terminate_after_deploy")
    if terminate_after_deploy is None:
        terminate_after_deploy = cfg.get("global_settings", {}).get("terminate_after_deploy", False)

    if terminate_after_deploy:
        print("🛑 【全流程检测完毕】所有账号的远端 Colab 会话与运行时已安全断开并释放，已彻底停止计费！")
        return
    elif cfg.get("global_settings", {}).get("keep_alive", True):
        print("🟢 所有部署实例已上线并保持运行状态！(浏览器窗口将保持开启，按 Ctrl+C 退出)")
        try:
            while True:
                time.sleep(10)
        except KeyboardInterrupt:
            print("\n[!] 收到退出信号，正在安全关闭...")


def main():
    parser = argparse.ArgumentParser(description="Google Colab 参数化综合调度控制程序 (Profile Control)")
    parser.add_argument("--config", "-c", type=str, default=str(config.get_control_file()), help="指定控制参数文件路径 (默认: accounts.yml)")
    parser.add_argument("--action", "-a", type=str, choices=["deploy", "login", "status", "release", "terminate", "list-sessions"], help="覆盖执行动作: deploy | login | status | release | terminate | list-sessions")
    parser.add_argument("--account", "-u", type=str, action="append", default=None, help="限定执行的目标账号邮箱 (可多次指定)")
    parser.add_argument("--session", "-s", type=str, default=None, help="若为 terminate 动作，指定要关闭的特定会话名称或序号 (未指定则一键释放全部会话)")
    parser.add_argument("--gpu", "-g", type=str, default=None, help="覆盖目标硬件算力 (如 A100, L4, T4)")
    parser.add_argument("--url", type=str, default=None, help="覆盖目标 Colab 笔记本 URL")
    parser.add_argument("--code-file", "-f", type=str, default=None, help="覆盖代码部署文件 (Markdown/ipynb/py)")
    parser.add_argument("--random-code", action="store_true", default=None, help="强制启用随机分配 Cloudflare 路由 Code")
    parser.add_argument("--code", type=str, default=None, help="指定优先分配的 Code (若被占用则动态调节回退到随机)")
    parser.add_argument("--workers", "-w", type=int, default=None, help="覆盖并发线程数 (如 1, 2, 4)")
    parser.add_argument("--headless", action="store_true", default=None, help="强制启用无头模式")
    parser.add_argument("--gui", action="store_true", default=None, help="强制显示可视化浏览器窗口 (非无头模式)")
    parser.add_argument("--auto-open", action="store_true", default=None, help="强制自动打开桌面真实 Chrome 窗口")
    parser.add_argument("--native", "-n", action="store_true", help="若为 login 动作，使用原生 Chrome 安全模式登录")
    parser.add_argument("--terminate-after-deploy", action="store_true", default=None, help="部署与监控检测完成后，自动释放远端会话并断开运行时，停止扣除额度")
    args = parser.parse_args()

    cfg_path = Path(args.config)
    cfg = load_control_config(cfg_path)

    # 确定命令行无头模式最高优先级覆盖
    cli_headless = None
    if args.gui or args.auto_open:
        cli_headless = False
    elif args.headless:
        cli_headless = True

    cli_overrides = {
        "target_hardware": args.gpu,
        "notebook_url": args.url,
        "deploy_code_file": args.code_file,
        "code_allocation_strategy": "random" if args.random_code else None,
        "assigned_code": args.code,
        "max_workers": args.workers,
        "headless": cli_headless,
        "target_accounts": args.account,
        "terminate_after_deploy": True if args.terminate_after_deploy else None
    }

    # 确定最终动作
    action = args.action or cfg.get("global_settings", {}).get("action", "deploy")

    if action == "status":
        execute_status(cfg)
    elif action == "release":
        execute_release(cfg)
    elif action == "terminate":
        execute_terminate(cfg, target_emails=args.account, target_session=args.session, workers=args.workers)
    elif action == "list-sessions":
        execute_list_sessions(cfg, target_emails=args.account, workers=args.workers)
    elif action == "login":
        execute_login(cfg, target_emails=args.account, native=args.native)
    elif action == "deploy":
        execute_deploy(cfg, cli_overrides)
    else:
        print(f"[!] 未知动作: {action}，支持 deploy | login | status | release | terminate | list-sessions")


if __name__ == "__main__":
    main()
