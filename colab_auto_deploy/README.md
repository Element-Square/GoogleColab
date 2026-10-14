# Google Colab A100 多账号自动化部署与流量路由调度系统

本系统专为**在 Linux 服务器环境下自动化登录、调度多个 Google 账号，批量部署 Colab A100 实例，并动态分配与释放 Cloudflare 流量路由 (`codes.txt`)** 而构建。

---

## 核心设计与解决痛点

1. **多账号信息统一管理 (`accounts.json`)**：
   - 集中配置海量 Google 账号、对应的 Colab 笔记本 URL、启用/禁用开关及备注；
2. **流量路由互斥分配，绝不重复冲突 (`codes.txt`)**：
   - 从 `codes.txt`（包含 `k7m2qx`, `p4n8wd` 等 100+ 个已配置在 Cloudflare 单隧道下的子域 Code）中按需独占分配；
   - 每一个正在运行的实例分配唯一的子域名 (`https://<code >.skyai.help/?frontend=classic`)，彻底避免多台实例流量串台或冲突；
3. **生命周期自动释放 (`code_pool.py`)**：
   - 任务运行完毕、实例关闭或异常中断（包括 Ctrl+C）时，**系统自动将占用的 Code 回收释放回空闲池**，供其他账号循环复用；
4. **绕过 Google 自动化风控 (`login_helper.py`)**：
   - 采用持久化会话复用（Session/Profile Reuse）方案，本地人工扫码/密码登录一次，生成独立 Profile，服务器无头免密永久复用。

---

## 项目结构清单

```text
colab_auto_deploy/
├── quick_start.py         # ★ 一键交互式控制中心面板 (安装/登录/部署/监控)
├── control.json           # ★ 核心任务与运行参数配置文件 (指定代码文件/GPU类型/心跳等)
├── profile_control.py     # ★ 参数化综合控制调度引擎 (按 control.json 执行与监控)
├── code_extractor.py      # ★ 代码提取与 Jupyter 笔记本自动编译生成器 (支持 Markdown/ipynb/py)
├── setup_env.py           # ★ 跨平台 Playwright 浏览器与运行依赖一键自动安装器
├── setup.sh               # Linux 服务器端一键安装脚本 (bash setup.sh)
├── setup.bat              # Windows 端一键安装脚本 (双击运行)
├── accounts.json          # ★ 核心账户配置文件（在此填写您的众多账号与密码）
├── code_pool.py           # ★ Code 资源池管理器（负责互斥分配与自动释放）
├── code_pool_state.json   # 资源池实时分配状态（自动生成与同步）
├── config.py              # 全局配置参数
├── requirements.txt       # Python 依赖清单
├── login_helper.py        # 账号登录态自动捕获辅助器（支持查看各账号授权状态）
├── colab_controller.py    # 单账号核心执行器（无笔记本时自动新建并注入代码、选A100、跑全格）
├── batch_deploy.py        # 批量并发调度器（读 accounts.json，多线程拉起实例）
├── generated_notebooks/   # 自动编译导出的 .ipynb 规范笔记本备份目录
└── profiles/              # 存放各账号持久化 Session 凭据的目录 (<email>/)
```

---

## 🚀 极速上手：交互式控制面板

进入目录直接执行：
```bash
python quick_start.py
```
或直接调用快捷指令：
* `python quick_start.py setup`   # 自动安装 Playwright 浏览器与环境
* `python quick_start.py login`   # 自动登录 accounts.json 中所有账号
* `python quick_start.py deploy`  # 启动 A100 批量自动化部署
* `python quick_start.py status`  # 查看资源池与账号状态
* `python quick_start.py release` # 强制重置释放所有路由 Codes

## 1. 配置账户信息 (`accounts.json`)

在 `colab_auto_deploy/accounts.json` 中配置您的账户信息与登录密码：

```json
[
  {
    "email": "user1@gmail.com",
    "password": "YourPassword123",
    "recovery_email": "recovery_user1@example.com",
    "totp_secret": "",
    "notebook_url": "https://colab.research.google.com/drive/你的笔记本ID_1",
    "enabled": true,
    "notes": "主号 A100 实例 1"
  },
  {
    "email": "user2@gmail.com",
    "password": "YourPassword456",
    "recovery_email": "recovery_user2@example.com",
    "totp_secret": "",
    "notebook_url": "https://colab.research.google.com/drive/你的笔记本ID_2",
    "enabled": true,
    "notes": "账号 A100 实例 2"
  }
]
```

- `email` & `password`：**必填**，Google 账号邮箱与登录密码（直接以邮箱名作为唯一标识与 `profiles/<email>` 目录名）；
- `recovery_email`：**选填**，如果 Google 登录时触发「确认辅助邮箱」挑战，脚本会自动填入通过；
- `totp_secret`：**选填**，如果账号开启了两步验证（Google Authenticator 密钥），脚本会自动计算并填入 6 位验证码；
- `notebook_url`：该账号要执行的 Colab 笔记本链接；
- `enabled`：设为 `true` 参与自动部署，设为 `false` 暂时跳过。

---

## 2. 账号自动登录与授权

查看当前配置账号的授权与密码状态：
```bash
python login_helper.py --list
```

### 方式 A：批量全自动登录（推荐）
系统会自动按顺序读取 `accounts.json` 中的邮箱和密码，在浏览器中自动输入账号、密码并处理辅助邮箱/2FA挑战，自动将登录态保存至 `profiles/`：
```bash
python login_helper.py --all
```

### 方式 B：指定单个账号登录
```bash
python login_helper.py -a account_1
```
> **提示**：若某个账号在异地首次登录时遭遇 Google 强行人机验证（选图片验证码）或手机短信验证，脚本会保持浏览器打开等待人工辅助通过一次，随后自动永久保存该 Session，未来在服务器上完全免密免验证。

---

## 3. 运行批量部署与流量调度

### 查看当前 Code 资源池与账号占用状态
```bash
python batch_deploy.py --status
```
输出示例：
```text
📊 Code 路由资源池状态:
  • 总 Codes: 100 | 使用中: 2 | 空闲可用: 98
  正在使用的路由映射:
    - account_1 => [k7m2qx] https://k7m2qx.skyai.help/?frontend=classic
    - account_2 => [p4n8wd] https://p4n8wd.skyai.help/?frontend=classic
```

### 启动批量自动化部署（服务器无头模式）
```bash
# 启动 2 个并发线程，自动按 accounts.json 顺序拉起已启用的账号
python batch_deploy.py --workers 2
```

**自动执行流程：**
1. **自动分配 Code**：从 `codes.txt` 选取一个未被占用的 Code（如 `k7m2qx`）；
2. **分配绑定公网 URL**：分配 `https://k7m2qx.skyai.help/?frontend=classic`；
3. **Colab 自动化执行**：加载账号会话 → 打开 Notebook → 切换 A100 显卡 → 运行全部单元格 (Ctrl+F9) → 自动点击 Google Drive 授权；
4. **监听上线**：提取控制台状态，生成汇总报表 `deployed_instances.tsv`；
5. **结束自动释放**：当任务完成、退出或按下 `Ctrl+C` 停止时，**占用的 Code 会自动回收回资源池**，供下一个任务继续使用！

### 强制释放所有 Codes（应急重置）
如果之前因为断电或异常强制杀进程导致有未释放的 Code，可随时一键重置：
```bash
python batch_deploy.py --release-all
```

---

## 4. 笔记本不存在时的全自动新建部署机制

当 `control.json` 或 `accounts.json` 中的 `notebook_url` 留空、未指定、或页面提示 404/不存在时：
系统将自动进入**根据代码文件自动新建部署**流程：

1. **指定代码文件**：在 [control.json](file:///d:/Code_Data/Google%20Colab/colab_auto_deploy/control.json) 中通过 `"deploy_code_file"` 配置路径，例如：
   ```json
   "deploy_code_file": "Ai 生图 视频/google colad 部署指南/Google Colab 部署 MiniMax-H3 + Qwen2.1.md"
   ```
2. **多格式代码提取 (`code_extractor.py`)**：
   - 支持 `.md` (Markdown)、`.ipynb` (Jupyter 笔记本) 和 `.py` (Python 脚本)；
   - 自动解析克隆、下载权重、启动 ComfyUI 与隧道等步骤；
   - 自动注入 GPU 空闲呼吸防护机制与 HF 密钥安全保护；
   - 同步编译并导出规范的 `.ipynb` 存储于 `generated_notebooks/` 目录。
3. **Colab 全自动化新建与执行**：
   - 自动导航至 `https://colab.research.google.com/#create=true` 创建空白笔记本；
   - 自动聚焦 Monaco Editor 并将各执行步骤单元格依次写入页面；
   - 自动将运行时切换为目标硬件算力 (如 `A100`)；
   - 触发全部运行 (`Ctrl+F9`)、自动放行警告并注入心跳保活。

