# Cloudflare 单隧道多路由批量配置

本工程用于在指定的单个 Cloudflare Zero Trust 隧道（如 `colab-comfy`）下，自动化批量配置**已发布应用程序路由 (Public Hostnames / Ingress 规则)**，并自动同步域名 DNS CNAME 解析。

---

## 包含文件

- [create_tunnels.py](file:///c:/Users/eleme/Desktop/colab/create_tunnels.py)：标准 Python 脚本，支持 Colab 与本地环境（`.env` / 系统环境变量）。
- [create_tunnels.ipynb](file:///c:/Users/eleme/Desktop/colab/create_tunnels.ipynb)：Jupyter Notebook 文件，可直接上传并在 Google Colab 中运行。
- [.env.example](file:///c:/Users/eleme/Desktop/colab/.env.example)：本地环境配置模板。
- [tunnels_output.tsv](file:///c:/Users/eleme/Desktop/colab/tunnels_output.tsv)：生成的运行结果记录与访问链接。

---

## 架构优势（单隧道多路由）

- **统一客户端**：无需为每个代码单独运行不同的 cloudflared 实例，仅需在 Colab / 本地运行一次命令：
  ```bash
  cloudflared tunnel run --token <主隧道Token>
  ```
- **多路由共享**：所有子域名（如 `k7m2qx.skyai.help`、`p4n8wd.skyai.help` 等）均挂载在主隧道（`colab-comfy`）的“已发布应用程序路由”下，同时映射至本地 `http://127.0.0.1:8188`。

---

## 凭证配置

| 变量名 | 说明 |
| :--- | :--- |
| `CF_API_TOKEN` | Cloudflare API 令牌（需具备 Account - Cloudflare Tunnel 与 Zone - DNS 编辑权限） |
| `CF_ACCOUNT_ID` | Cloudflare 账户 ID |
| `CF_ZONE_ID` | 域名 `skyai.help` 对应的区域 ID |
| `CF_TUNNEL_NAME` | 主隧道名称（可选，默认为 `colab-comfy`） |

---

## 使用方式

### 方式 1：在 Google Colab 中运行（推荐）

1. 在 Colab 界面左侧点击 **钥匙（Secrets）** 图标。
2. 添加 `CF_API_TOKEN`、`CF_ACCOUNT_ID`、`CF_ZONE_ID` 并开启权限。
3. 打开并运行 [create_tunnels.ipynb](file:///c:/Users/eleme/Desktop/colab/create_tunnels.ipynb) 或执行 `!python create_tunnels.py`。

### 方式 2：在本地运行

```bash
python create_tunnels.py
```
如需自动清理之前误创建的独立隧道，可加上 `--clean-old`：
```bash
python create_tunnels.py --clean-old
```
