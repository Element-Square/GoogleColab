"""
Cloudflare Tunnel 单隧道多路由批量自动化配置脚本
支持在本地 Python 环境（.env / 环境变量）与 Google Colab（userdata）中无缝运行。

功能说明：
1. 在指定的主隧道（默认 'colab-comfy'）中，批量添加/更新已发布应用程序路由 (Public Hostname Ingress 规则)
2. 支持快速批量配置 100 个或更多 codes，自动从 codes.txt 读取或按需随机补全生成
3. 自动分页获取 DNS 记录并使用多线程并发同步 DNS CNAME，确保高速完成
4. 仅需运行单个 cloudflared 实例，即可同时对外提供这 100 个子域名的反代访问
"""

import os
import sys
import time
import json
import string
import random
import socket
import argparse
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple, Any

# 设置底层全局超时，防止代理网络抖动卡死
socket.setdefaulttimeout(20)

# 默认基础配置
DEFAULT_TUNNEL_NAME = "colab-comfy"
DEFAULT_DOMAIN = "skyai.help"
DEFAULT_SERVICE = "http://127.0.0.1:8188"
DEFAULT_COUNT = 100

INITIAL_10_CODES = [
    "k7m2qx", "p4n8wd", "r3t6yb", "h9c5vf", "m2x7kq",
    "w8d4jn", "b6s1lp", "q5v9zc", "t3g7hr", "n1y8mw"
]


def load_dotenv(dotenv_path: str = ".env") -> None:
    """加载本地 .env 文件注入系统环境变量"""
    if not os.path.exists(dotenv_path):
        return
    try:
        with open(dotenv_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip()
                    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                        val = val[1:-1]
                    os.environ.setdefault(key, val)
    except Exception as e:
        print(f"[Warn] 加载 {dotenv_path} 失败: {e}", file=sys.stderr)


def get_secret(key: str, default: Optional[str] = None) -> Optional[str]:
    """优先从 Google Colab userdata 获取，不存在时降级到环境变量"""
    try:
        from google.colab import userdata
        val = userdata.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    except Exception:
        pass
    
    env_val = os.environ.get(key, default)
    if env_val is not None:
        return str(env_val).strip()
    return default


def call_cf_api(api_token: str, method: str, url: str, body: Optional[Dict[str, Any]] = None, max_retries: int = 3) -> Dict[str, Any]:
    """统一调用 Cloudflare REST API，包含超时重试与错误提示"""
    data = None if body is None else json.dumps(body).encode("utf-8")
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {api_token}")
        req.add_header("Content-Type", "application/json")

        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            error_details = ""
            try:
                raw_err = e.read().decode("utf-8")
                err_json = json.loads(raw_err)
                errors = err_json.get("errors", [])
                messages = [f"[{err.get('code', 'N/A')}] {err.get('message', '')}" for err in errors]
                error_details = " | ".join(messages) if messages else raw_err
            except Exception:
                error_details = str(e)
            raise RuntimeError(f"Cloudflare API 请求失败 [{e.code}] {url}: {error_details}") from e
        except (urllib.error.URLError, TimeoutError, socket.timeout) as e:
            if attempt < max_retries:
                time.sleep(1.5)
                continue
            raise RuntimeError(f"网络连接错误: {e}") from e


def load_or_generate_codes(filepath: str = "codes.txt", target_count: int = DEFAULT_COUNT) -> List[str]:
    """读取或补充生成指定数量的 6 位随机代码"""
    codes: List[str] = []
    seen = set()

    # 1. 尝试从 codes.txt 读取
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                for line in f:
                    c = line.strip().lower()
                    if c and c not in seen and not c.startswith("#"):
                        seen.add(c)
                        codes.append(c)
        except Exception as e:
            print(f"[Warn] 读取 {filepath} 失败: {e}", file=sys.stderr)

    # 2. 如果不足，优先填入初始的 10 个代码
    for c in INITIAL_10_CODES:
        if c not in seen:
            seen.add(c)
            codes.append(c)

    # 3. 随机补全直到达到 target_count
    chars = string.ascii_lowercase + string.digits
    while len(codes) < target_count:
        rand_code = "".join(random.choices(chars, k=6))
        if rand_code not in seen:
            seen.add(rand_code)
            codes.append(rand_code)

    # 4. 保存回 codes.txt，保持确定性
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            for c in codes:
                f.write(f"{c}\n")
    except Exception as e:
        print(f"[Warn] 保存 {filepath} 失败: {e}", file=sys.stderr)

    return codes[:target_count]


def get_or_create_main_tunnel(api_token: str, account_id: str, tunnel_name: str) -> Tuple[str, str]:
    """获取或创建主隧道（如 colab-comfy），并返回其 (tunnel_id, token)"""
    list_url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/cfd_tunnel?name={tunnel_name}&is_deleted=false"
    res = call_cf_api(api_token, "GET", list_url)
    tunnels = res.get("result", [])
    if tunnels:
        tid = tunnels[0]["id"]
        token_res = call_cf_api(api_token, "GET", f"https://api.cloudflare.com/client/v4/accounts/{account_id}/cfd_tunnel/{tid}/token")
        return tid, token_res["result"]

    # 不存在则创建
    create_url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/cfd_tunnel"
    create_res = call_cf_api(api_token, "POST", create_url, {
        "name": tunnel_name,
        "config_src": "cloudflare"
    })
    tid = create_res["result"]["id"]
    token = create_res["result"].get("token", "")
    if not token:
        token_res = call_cf_api(api_token, "GET", f"https://api.cloudflare.com/client/v4/accounts/{account_id}/cfd_tunnel/{tid}/token")
        token = token_res["result"]
    return tid, token


def update_tunnel_ingress_routes(
    api_token: str,
    account_id: str,
    tunnel_id: str,
    codes: List[str],
    domain: str,
    service_url: str
) -> List[Dict[str, Any]]:
    """批量更新隧道的所有 Ingress 路由（已发布应用程序路由）"""
    config_url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations"
    existing_res = call_cf_api(api_token, "GET", config_url)
    current_ingress = existing_res.get("result", {}).get("config", {}).get("ingress", [])

    ingress_map: Dict[str, Dict[str, Any]] = {}
    for rule in current_ingress:
        hostname = rule.get("hostname")
        if hostname:
            ingress_map[hostname] = rule

    # 根域名保留
    if domain not in ingress_map:
        ingress_map[domain] = {
            "hostname": domain,
            "service": service_url
        }

    # 批量添加所有 codes 的子域名路由
    for code in codes:
        host = f"{code}.{domain}"
        ingress_map[host] = {
            "hostname": host,
            "service": service_url,
            "originRequest": {}
        }

    # 兜底规则 404
    final_ingress: List[Dict[str, Any]] = list(ingress_map.values())
    final_ingress.append({"service": "http_status:404"})

    # 一次性提交全部路由配置
    call_cf_api(api_token, "PUT", config_url, {
        "config": {
            "ingress": final_ingress
        }
    })
    return final_ingress


def get_all_zone_cname_records(api_token: str, zone_id: str) -> Dict[str, Dict[str, Any]]:
    """分页完整获取 Zone 下所有 CNAME 解析记录"""
    records: Dict[str, Dict[str, Any]] = {}
    page = 1
    while True:
        url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records?type=CNAME&per_page=100&page={page}"
        res = call_cf_api(api_token, "GET", url)
        items = res.get("result", [])
        for r in items:
            records[r["name"]] = {
                "id": r["id"],
                "content": r["content"],
                "proxied": r.get("proxied", False)
            }
        if len(items) < 100:
            break
        page += 1
    return records


def sync_single_dns_record(
    api_token: str,
    zone_id: str,
    code: str,
    domain: str,
    target_cname: str,
    existing_record: Optional[Dict[str, Any]]
) -> str:
    """同步单条 DNS 记录：新增或更新"""
    dns_base = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records"
    full_host = f"{code}.{domain}"
    payload = {
        "type": "CNAME",
        "name": code,
        "content": target_cname,
        "proxied": True
    }

    if existing_record:
        if existing_record.get("content") == target_cname and existing_record.get("proxied"):
            return f"[跳过] {full_host} 解析已正确"
        # 更新
        call_cf_api(api_token, "PUT", f"{dns_base}/{existing_record['id']}", payload)
        return f"[更新] {full_host} -> {target_cname}"
    else:
        # 新增
        call_cf_api(api_token, "POST", dns_base, payload)
        return f"[新增] {full_host} -> {target_cname}"


def batch_sync_dns_records_concurrent(
    api_token: str,
    zone_id: str,
    codes: List[str],
    domain: str,
    target_cname: str,
    max_workers: int = 5
) -> None:
    """多线程并发同步所有 codes 的 DNS 解析"""
    print("[*] 正在拉取 Cloudflare 现有 DNS 记录列表...")
    existing_dns = get_all_zone_cname_records(api_token, zone_id)
    print(f"[*] 现有 CNAME 记录拉取完成，共 {len(existing_dns)} 条。")

    total = len(codes)
    print(f"[*] 启动 {max_workers} 个线程并发同步 {total} 条 DNS 解析...")

    completed_count = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(
                sync_single_dns_record,
                api_token,
                zone_id,
                code,
                domain,
                target_cname,
                existing_dns.get(f"{code}.{domain}")
            ): code for code in codes
        }

        for future in as_completed(future_map):
            completed_count += 1
            code = future_map[future]
            try:
                res_msg = future.result()
                if completed_count % 10 == 0 or completed_count == total:
                    print(f"  [{completed_count}/{total}] {res_msg}")
            except Exception as e:
                print(f"  [{completed_count}/{total}] [错误] {code}: {e}", file=sys.stderr)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Cloudflare 单隧道多路由批量配置 (支持100+数量)")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help=f"配置实例数量 (默认 {DEFAULT_COUNT})")
    args, _ = parser.parse_known_args()

    # 1. 加载配置
    load_dotenv(".env")
    load_dotenv(".env.example")

    api_token = get_secret("CF_API_TOKEN")
    account_id = get_secret("CF_ACCOUNT_ID")
    zone_id = get_secret("CF_ZONE_ID")

    missing_keys = []
    if not api_token: missing_keys.append("CF_API_TOKEN")
    if not account_id: missing_keys.append("CF_ACCOUNT_ID")
    if not zone_id: missing_keys.append("CF_ZONE_ID")

    if missing_keys:
        print("[Error] 缺少必需配置:", file=sys.stderr)
        for k in missing_keys: print(f"  - {k}", file=sys.stderr)
        sys.exit(1)

    tunnel_name = get_secret("CF_TUNNEL_NAME", DEFAULT_TUNNEL_NAME)
    domain = get_secret("CF_DOMAIN", DEFAULT_DOMAIN)
    service_url = get_secret("CF_SERVICE_URL", DEFAULT_SERVICE)
    req_count = int(get_secret("CF_COUNT", str(args.count)))

    # 自动探测纠正反向 ID
    try:
        check_res = call_cf_api(api_token, "GET", f"https://api.cloudflare.com/client/v4/zones?name={domain}")
        matched = check_res.get("result", [])
        if matched:
            real_zid = matched[0]["id"]
            real_aid = matched[0].get("account", {}).get("id")
            if real_zid and real_aid:
                if account_id == real_zid and zone_id == real_aid:
                    print("[提示] 自动校对 CF_ACCOUNT_ID 与 CF_ZONE_ID！")
                account_id, zone_id = real_aid, real_zid
    except Exception:
        pass

    # 读取或补全 100 个 codes
    codes = load_or_generate_codes("codes.txt", req_count)

    print("=" * 65)
    print(f"目标主隧道: '{tunnel_name}'")
    print(f"目标主域名: {domain}")
    print(f"映射本地服务: {service_url}")
    print(f"批量配置数量: {len(codes)} 个 (来源: codes.txt)")
    print("=" * 65)

    # 1. 获取主隧道
    print(f"[*] 正在获取主隧道 '{tunnel_name}'...")
    main_tid, main_token = get_or_create_main_tunnel(api_token, account_id, tunnel_name)
    target_cname = f"{main_tid}.cfargotunnel.com"
    print(f"[*] 主隧道已就绪: ID = {main_tid}")
    print(f"[*] 统一目标 CNAME: {target_cname}")

    # 2. 一次性更新所有 Ingress 规则 (全部 100 个路由)
    print(f"\n[*] 正在批量写入 {len(codes)} 条应用程序路由 (Public Hostnames)...")
    final_ingress = update_tunnel_ingress_routes(api_token, account_id, main_tid, codes, domain, service_url)
    print(f"[*] 应用程序路由批量写入成功！隧道当前总生效路由: {len(final_ingress) - 1} 条。")

    # 3. 多线程快速同步全部 DNS CNAME 记录
    print(f"\n[*] 正在批量同步 {len(codes)} 条 DNS CNAME 解析记录...")
    batch_sync_dns_records_concurrent(api_token, zone_id, codes, domain, target_cname, max_workers=5)
    print("[*] 全部 DNS 解析记录同步完成！")

    # 4. 输出运行结果
    print("\n" + "=" * 65)
    print(f"【配置完成】共计 {len(codes)} 个子域名已全部挂载至隧道: {tunnel_name}")
    print(f"【客户端统一运行命令】:")
    print(f"  cloudflared tunnel run --token {main_token}")
    print("=" * 65)

    tsv_file = "tunnels_output.tsv"
    try:
        with open(tsv_file, "w", encoding="utf-8") as f:
            f.write("code\ttunnel_name\ttunnel_id\turl\ttoken\n")
            for code in codes:
                f.write(f"{code}\t{tunnel_name}\t{main_tid}\thttps://{code}.{domain}/?frontend=classic\t{main_token}\n")
        print(f"\n[Info] 完整 100 个实例清单已保存至: {tsv_file}")
    except Exception as e:
        print(f"[Warn] 保存结果文件失败: {e}", file=sys.stderr)

    # 打印前 5 个与后 5 个样例
    print("\n[示例访问链接 (前5个)]:")
    for code in codes[:5]:
        print(f"  https://{code}.{domain}/?frontend=classic")
    print("  ...")
    print("[示例访问链接 (后5个)]:")
    for code in codes[-5:]:
        print(f"  https://{code}.{domain}/?frontend=classic")


if __name__ == "__main__":
    main()
