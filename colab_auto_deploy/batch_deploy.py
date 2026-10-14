"""
多账号 / 批量 Colab 自动化部署调度器 (兼容入口，底层复用 profile_control 引擎)
---------------------------------------------------------------------------------
功能：
1. 自动从 accounts.json 与 control.json 读取配置
2. 动态互斥分配 codes.txt 中的转发流量路由 (保证每个实例独享独立子域名，绝不冲突)
3. 顺序或多线程并发调度执行自动化 A100 部署与在线检测
4. 部署结束、服务停止或手动中断时，自动释放占用的 Code 回池
5. 实时输出状态监控并汇总到 deployed_instances.tsv
"""

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import argparse
from pathlib import Path

import config
from code_pool import code_pool
from login_helper import get_configured_accounts
from profile_control import (
    load_control_config,
    execute_deploy,
    execute_status,
    execute_release,
    run_worker_task
)

# 向下兼容别名
load_configured_accounts = get_configured_accounts
deploy_worker = lambda acc, headless=True: run_worker_task(acc, {"headless": headless})


def run_batch_deploy(max_workers: int = 2, headless: bool = True):
    """批量并发调度入口"""
    cfg = load_control_config()
    cli_overrides = {
        "max_workers": max_workers,
        "headless": headless
    }
    execute_deploy(cfg, cli_overrides)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="多账号批量自动化部署与流量路由调度器")
    parser.add_argument("--workers", "-w", type=int, default=2, help="并发线程数 (默认: 2)")
    parser.add_argument("--no-headless", action="store_true", help="显示浏览器窗口 (调试模式)")
    parser.add_argument("--status", "-s", action="store_true", help="查看当前 accounts 与 code 资源池占用状态")
    parser.add_argument("--release-all", action="store_true", help="强制释放并重置所有已分配的 Codes")
    args = parser.parse_args()

    cfg = load_control_config()

    if args.status:
        execute_status(cfg)
    elif args.release_all:
        execute_release(cfg)
    else:
        run_batch_deploy(max_workers=args.workers, headless=not args.no_headless)
