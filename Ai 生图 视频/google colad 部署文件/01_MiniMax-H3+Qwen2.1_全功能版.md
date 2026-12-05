# MiniMax-H3 + Qwen-Image-2.1 Colab 部署指南（全功能旗舰版 · A100 80GB）

给 A100-SXM4-80GB。包含图生视频 FL2VA、参考视频 Ref2VA、双采 SelfLift、视频人物替换 Character Swap，以及 Qwen-Image-2.1 编辑。外网用 Cloudflare 命名隧道 `skyai.help`，不要再用 ngrok。

Colab A100 拥有 **176.9GB 超大系统内存**，而本地磁盘仅约 112GB。全套模型直接存盘占用将超 84GB（逼近磁盘红线）。已集成 **RAMDisk 方案（方案 1）**：脚本自动挂载 50GB 闲置内存为内存盘，将约 27GB 的 `text_encoders` 转移至内存，本地磁盘占用降至 ~55GB，留出充裕的生成空间，且文本编码器加载速度提升数十倍。

## 1. 克隆 ComfyUI 和节点

先删旧目录，避免插件被克隆到根目录。SelfLift、Character Swap 及循环渲染工作流除了原生 H3 节点，还要 KJNodes、VideoHelperSuite、YCNodes、SelfLift、rgthree、h3-relay、ComfyMath、ComfyUI_essentials 以及 ComfyUI-Easy-Use。

```python
%cd /content
import os, subprocess

# 如果 ComfyUI 根目录不存在才克隆，保留已有模型，防止重复下载 80GB
if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer

# 节点仓库列表 (按依赖与功能分层：基础管理 -> 逻辑运算 -> 视频处理 -> H3专有)
nodes = [
    # 1. 基础管理与 UI 增强
    ("ComfyUI-Manager", "https://github.com/ltdrdata/ComfyUI-Manager.git", False),
    ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy.git", False),
    # 2. 逻辑控制与基础工具
    ("ComfyMath", "https://github.com/evanspearman/ComfyMath.git", False),
    ("ComfyUI-Easy-Use", "https://github.com/yolain/ComfyUI-Easy-Use.git", True),
    ("ComfyUI_essentials", "https://github.com/cubiq/ComfyUI_essentials.git", True),
    # 3. 视频多媒体管线
    ("ComfyUI-VideoHelperSuite", "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git", True),
    ("ComfyUI-KJNodes", "https://github.com/kijai/ComfyUI-KJNodes.git", True),
    # 4. MiniMax-H3 核心节点
    ("ComfyUI-YCNodes-MiniMax-H3", "https://github.com/yichengup/ComfyUI-YCNodes-MiniMax-H3.git", False),
    ("comfyui-SelfLift", "https://github.com/facok/comfyui-SelfLift.git", False),
    ("h3-relay", "https://github.com/akatz-ai/h3-relay.git", False),
]

for folder, url, has_req in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}
    if has_req and os.path.exists(f"{target_path}/requirements.txt"):
        !pip install -q -r {target_path}/requirements.txt "pillow<13.0"

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ 节点环境已就绪")
```

ComfyUI 0.39 已有原生 `MiniMaxH3ReferenceToVideo`。参考视频不要再装 `ComfyUI-MiniMax-H3-Turbo`。不要和 AICG3D 同时装 `ComfyUI-MiniMaxH3-Easy`，类名会撞。`h3-relay` 提供人物替换与分段渲染时间线辅助，`ComfyMath`、`ComfyUI_essentials`、`ComfyUI-Easy-Use` 提供批次与逻辑控制支持。

## 2. 挂载内存盘与下载权重（方案 1：RAMDisk 防爆盘）

这是 Python 单元格，不是 `%%bash`。中断后重跑同一格会续传。已存在且大于 10MB 的文件会跳过。

Qwen 只下 int8。`qwen_image_2.1_bf16`（14.2GB）和 `qwen3vl_8b_bf16`（17.5GB）已去掉。包含 SAM 3.1 分割权重与 Character Swap LoRA。

> **智能双存盘动态溢出调度（Dynamic Spillover）**：
> - **存盘 A（本地物理磁盘 `/content`）**：存放基础环境与常规模型，设定 **25 GB 安全红线**（预留给系统运作与视频渲染帧缓冲）。
> - **存盘 B（系统内存虚拟盘 `/mnt/ramdisk`）**：挂载 60GB 极速 `tmpfs` 内存盘（充分利用 A100 闲置的 176.9GB 内存，未写入前不耗物理 RAM）。
> - **智能溢出策略**：下载时实时监控本地盘余量。核心大体积文本编码器（约 27GB）优先进内存盘；其余模型下载时，一旦本地盘低于 25GB 安全红线，**全自动溢出存入内存盘并自动建立软链接**，对 ComfyUI 100% 透明无感，从根本上防止任何爆盘！

```python
import os, shutil, subprocess, psutil
from huggingface_hub import hf_hub_download

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
COMFY = "/content/ComfyUI"
RAMDISK_DIR = "/mnt/ramdisk"
SAFE_DISK_FREE_GB = 25.0  # 本地磁盘安全红线（保留 25GB 给系统与渲染缓存，低于此值自动溢出到内存盘）

# 1. 内存安全检测：仅高内存实例 (>60GB，如 A100) 挂载 60GB 内存盘，T4/L4 直接走本地盘防 OOM 断连
has_high_ram = (psutil.virtual_memory().total / (1024**3)) > 60.0
if has_high_ram and not os.path.ismount(RAMDISK_DIR):
    os.makedirs(RAMDISK_DIR, exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=60G", "tmpfs", RAMDISK_DIR], check=False)

# 2. 基础目录初始化
for folder in ("loras", "vae", "text_encoders", "diffusion_models", "latent_upscale_models", "checkpoints"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)
    if has_high_ram:
        os.makedirs(os.path.join(RAMDISK_DIR, "models", folder), exist_ok=True)

# 3. 智能双存盘动态分配下载函数
def smart_download(repo_id: str, hf_filename: str, local_category: str = "") -> str:
    if local_category and not hf_filename.startswith(local_category + "/"):
        rel_path = f"{local_category}/{hf_filename}"
        download_sub = local_category
    else:
        rel_path = hf_filename
        download_sub = ""

    comfy_target = os.path.join(COMFY, "models", rel_path)
    ram_target = os.path.join(RAMDISK_DIR, "models", rel_path)

    free_disk_gb = shutil.disk_usage("/content").free / (1024**3)
    use_ramdisk = has_high_ram and ((free_disk_gb < SAFE_DISK_FREE_GB) or ("text_encoders" in rel_path))

    if use_ramdisk:
        # 本地存在实体大文件时自动迁移至内存盘释放空间
        if os.path.exists(comfy_target) and not os.path.islink(comfy_target) and os.path.getsize(comfy_target) > 10_000_000:
            os.makedirs(os.path.dirname(ram_target), exist_ok=True)
            shutil.move(comfy_target, ram_target)
            os.symlink(ram_target, comfy_target)
            return comfy_target

        if os.path.exists(ram_target) and os.path.getsize(ram_target) > 10_000_000:
            if not os.path.exists(comfy_target):
                os.symlink(ram_target, comfy_target)
            return comfy_target

        target_dir = os.path.join(RAMDISK_DIR, "models", download_sub) if download_sub else os.path.join(RAMDISK_DIR, "models")
        os.makedirs(os.path.dirname(ram_target), exist_ok=True)
        path = hf_hub_download(repo_id=repo_id, filename=hf_filename, local_dir=target_dir)
        os.makedirs(os.path.dirname(comfy_target), exist_ok=True)
        if os.path.islink(comfy_target) or os.path.exists(comfy_target):
            try:
                os.remove(comfy_target)
            except Exception:
                pass
        os.symlink(path, comfy_target)
    else:
        if os.path.exists(comfy_target) and os.path.getsize(comfy_target) > 10_000_000:
            return comfy_target

        target_dir = os.path.join(COMFY, "models", download_sub) if download_sub else os.path.join(COMFY, "models")
        os.makedirs(os.path.dirname(comfy_target), exist_ok=True)
        path = hf_hub_download(repo_id=repo_id, filename=hf_filename, local_dir=target_dir)

    return comfy_target

# ==============================================================================
# 按需安装配置（按需设为 True/False，只下载当前需要的模型，避免漫长等待与超额占盘）
# ==============================================================================
ENABLE_H3_VIDEO       = True   # [模块 1] MiniMax-H3 视频底座（FL2VA + Ref2VA + Turbo LoRA + VAE + 32B编码器 + 3D放大器）
ENABLE_CHARACTER_SWAP = True   # [模块 2] 视频人物替换扩展（SAM 3.1 遮罩追踪 + Character Swap LoRA + Relay画布）
ENABLE_QWEN_IMAGE     = True   # [模块 3] Qwen-Image-2.1 静态生图（Qwen INT8 + 8B编码器 + VAE + BFS换脸）
# ==============================================================================

# 4. 执行主要模型按需下载（全自动双盘动态调度）
files = []

# --- [模块 1] MiniMax-H3 视频体系 ---
if ENABLE_H3_VIDEO:
    files.extend([
        ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
        ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"),
        ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"),
        ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
        ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
        ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"),
        ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"),
    ])

# --- [模块 2] 视频人物替换与 SAM 3.1 分割追踪 ---
if ENABLE_CHARACTER_SWAP:
    files.append(("Comfy-Org/sam3.1", "checkpoints/sam3.1_multiplex_fp16.safetensors"))

# --- [模块 3] Qwen-Image-2.1 生图体系 ---
if ENABLE_QWEN_IMAGE:
    files.extend([
        ("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_int8_convrot.safetensors"),
        ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"),
        ("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors"),
    ])

for repo_id, filename in files:
    smart_download(repo_id, filename)

# 5. BFS 换脸 LoRA 下载（随 Qwen-Image 模块）
if ENABLE_QWEN_IMAGE:
    for name in ("bfs_head_v1.1_qwen_2.1.safetensors", "bfs_body_swap_v1.0_qwen_2.1.safetensors"):
        smart_download("Alissonerdx/BFS-Best-Face-Swap", name, local_category="loras")

# 6. Character Swap 专用 LoRA 与 Relay 画布工作流（随人物替换模块）
if ENABLE_CHARACTER_SWAP:
    for name in ("h3_character_swap_v1.5.safetensors", "h3_character_swap_pro4500_1000.safetensors"):
        smart_download("akatz-ai/MiniMax-H3-Character-Swap-LoRA", name, local_category="loras")

    lora_dir = os.path.join(COMFY, "models", "loras")
    relay_sub = os.path.join(lora_dir, "h3-v2-challenge-eval-20261013")
    os.makedirs(relay_sub, exist_ok=True)
    v15_real = os.path.join(lora_dir, "h3_character_swap_v1.5.safetensors")
    v15_alias = os.path.join(relay_sub, "v2-1000.safetensors")
    if os.path.exists(v15_real) and not os.path.exists(v15_alias):
        os.symlink(v15_real, v15_alias)

    wf_dir = os.path.join(COMFY, "user/default/workflows")
    os.makedirs(wf_dir, exist_ok=True)
    for wf in ("examples/H3-Character-Swap-Relay-V2.json", "examples/H3 Character Swap v1 Ref2VA.json"):
        try:
            wf_path = hf_hub_download(repo_id="akatz-ai/MiniMax-H3-Character-Swap-LoRA", filename=wf, local_dir="/content/wf_tmp")
            dst_wf = os.path.join(wf_dir, os.path.basename(wf))
            if not os.path.exists(dst_wf):
                shutil.copy(wf_path, dst_wf)
        except Exception:
            pass

# 7. 3D Latent 放大器、去油 LoRA 与别名软链接（随 H3 视频模块）
if ENABLE_H3_VIDEO:
    smart_download("fal/MiniMax-H3-Realism-People-LoRA", "h3-realism-people-t2v-i2v-r2v.safetensors", local_category="loras")
    smart_download("prithivMLmods/MiniMax-H3-Facial-Realism-CloseUp", "minimax-h3-facial-realism-closeup-cp2000.safetensors", local_category="loras")

    t8_real = os.path.join(COMFY, "models/loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors")
    t8_alias = os.path.join(COMFY, "models/loras/minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors")
    if os.path.exists(t8_real) and not os.path.exists(t8_alias):
        os.symlink(t8_real, t8_alias)

    up_target = smart_download(
        "LBH-123-AI/Minimax_h3_latent_Upscaler",
        "minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors"
    )
    up_dir = os.path.join(COMFY, "models/latent_upscale_models")
    real_up = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors")
    alias_up = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_bf16.safetensors")
    if not os.path.exists(real_up) and os.path.exists(up_target):
        os.symlink(up_target, real_up)
    if not os.path.exists(alias_up) and os.path.exists(real_up):
        os.symlink(real_up, alias_up)

# 8. 32B 文本编码器兼容软链接（随 H3 视频体系）
if ENABLE_H3_VIDEO:
    enc = os.path.join(COMFY, "models/text_encoders")
    src = os.path.join(enc, "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
    dst = os.path.join(enc, "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors")
    if os.path.exists(src) and not os.path.exists(dst):
        os.symlink(src, dst)

# 9. 清理 Hugging Face 临时下载缓存
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
if os.path.exists(hf_cache):
    shutil.rmtree(hf_cache, ignore_errors=True)

# 10. 打印当前存储状态
os.system("df -h / /mnt/ramdisk" if has_high_ram else "df -h /")
print("✅ 模型就绪")
```

仓库要求登录时，先在 Colab 密钥里加 `HF_TOKEN`，再在这一格前面加：

```python
import os
from google.colab import userdata
os.environ["HF_TOKEN"] = userdata.get("HF_TOKEN")
```

放大器真实文件名是 `minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors`。SelfLift 只扫描 `models/latent_upscale_models/` 这一层。上面把它链到这个目录，并再链一个短名 `minimax_h3_latent_upscaler_3d_bf16.safetensors`。

## 3. Cloudflare

隧道 `colab-comfy`，ID `004ed548-3e9a-43f3-a9f7-ac3c12ba2430`。

DNS：`skyai.help` 的 `@` 是 CNAME，目标 `004ed548-3e9a-43f3-a9f7-ac3c12ba2430.cfargotunnel.com`，已代理。

已发布应用程序，不要用私有主机名：

- 子域名留空，完整主机名 `skyai.help`
- 路径留空，不要留 `^/blog`
- 服务 URL：`http://127.0.0.1:8188`

域名页（不是 Zero Trust）→ **网络** → **WebSockets** 打开。不开的话页面停在 Comfy 标志，控制台是 `ERR_CONNECTION_CLOSED`。

令牌失效时日志是 `Unauthorized: Invalid tunnel secret`。回隧道页右侧轮换令牌，换掉下面格子里的旧串。不要在 Colab 里跑 `sudo cloudflared service install`。

## 4. 启动

A100 80GB 去掉 `--highvram`，改用默认智能显存卸载 + `--reserve-vram 4.0`（预留 4GB 防爆显存）。`--no-autoupdate` 和 `--protocol http2` 必须放在 `run` 前面。Colab 上 QUIC 缓冲不够，不用 HTTP/2 时 WebSocket 会被掐断。

```python
%cd /content/ComfyUI
from google.colab.output import eval_js
import shutil, socket, time, subprocess, os, threading

# ---------- GPU 空闲回收防护（自动启动）----------
def gpu_breathe(seconds=120):
    while True:
        try:
            import torch
            x = torch.randn(256, 256, device="cuda")
            _ = (x @ x).sum()
            torch.cuda.synchronize()
            del x
        except Exception as e:
            print("breathe", e)
        time.sleep(seconds)

threading.Thread(target=gpu_breathe, daemon=True).start()
print("GPU breathe started")
# ------------------------------------------------

!fuser -k 8188/tcp > /dev/null 2>&1
!killall cloudflared > /dev/null 2>&1
!sleep 2

if not shutil.which("cloudflared"):
    !wget -q https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -O /usr/local/bin/cloudflared
    !chmod +x /usr/local/bin/cloudflared

token = "eyJhIjoiNWVkZTQ5NWI5MGIzYzUzZDQzNzQ5M2U1YzhjOTA3MjIiLCJ0IjoiMDA0ZWQ1NDgtM2U5YS00M2YzLWE5ZjctYWMzYzEyYmEyNDMwIiwicyI6Ik1qUm1NREZoTmpndFptRTBOQzAwTm1ReExXSmpaalV0WWpSaVptUmhZMkl5WmpNNFptVmxNak16WlRVdE56VTVNaTAwTkdFMExUa3pNMlV0WldReU0ySmtNemc1WW1NMSJ9"
subprocess.Popen(
    ["cloudflared", "tunnel", "--no-autoupdate", "--protocol", "http2", "run", "--token", token],
    stdout=open("/content/cloudflared.log", "w"),
    stderr=subprocess.STDOUT,
)

ok = False
for _ in range(40):
    time.sleep(1)
    if os.path.exists("/content/cloudflared.log"):
        log = open("/content/cloudflared.log").read()
        if "Registered tunnel connection" in log:
            ok = True
            break
        if "ERR" in log or "Unauthorized" in log or "Incorrect Usage" in log:
            print(log[-800:])
            break

print("=" * 60)
print("Cloudflare 访问地址:", "https://skyai.help/?frontend=classic" if ok else "还没连上 (隧道注册中...)")
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("Colab 原生直连地址:", colab_url)
    print("Colab 原生直连 (经典前端):", colab_url + "?frontend=classic")
except Exception:
    pass
print("=" * 60)

# 启动 ComfyUI 并实时输出日志（日志直接实时打印在下方，同时写入 /content/comfy.log）
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 --enable-cors-header 2>&1 | tee /content/comfy.log
```

打印出地址后再开。用无痕窗口。白屏或停在标志，用带 `?frontend=classic` 的这个。Colab 断了重跑这一格，域名不用改。不要执行 `killall python`。

> **日志输出说明**：
> - 运行上述命令后，单元格会保持运行并**实时流式输出日志**（包括节点加载、接收 Prompt、采样进度与报错详情）。
> - 若需要将其转入后台静默运行，可将最后一行替换为：
>   ```python
>   subprocess.Popen(["python", "main.py", "--listen", "0.0.0.0", "--port", "8188", "--reserve-vram", "4.0", "--enable-cors-header"], stdout=open("/content/comfy.log", "w"), stderr=subprocess.STDOUT)
>   ```

排错与日志查看：

```python
# 1. 实时流式跟随日志（执行生图/生视频时可在此实时查看进度与节点日志，按停止按钮退出）
!tail -f /content/comfy.log

# 2. 查看最新日志切片与进程
!ps aux | grep -E "main.py|cloudflared" | grep -v grep
!tail -n 40 /content/comfy.log
!tail -n 30 /content/cloudflared.log

# 3. 检索日志中的关键事件（提示词接收、节点执行、错误与异常）
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log

# 4. 查看磁盘与 RAMDisk 内存盘实时状态
!df -h / /mnt/ramdisk
!free -h
```

### 浏览器防断（手动）

GPU 空闲回收已在启动格中自动后台运行。页面闲置防断开需要在 Colab 笔记本页面（非 ComfyUI 页面）的浏览器控制台执行：

1. 打开 Colab 笔记本标签页。
2. 按 F12 打开开发者工具 → Console。
3. 粘贴并回车：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

刷新页面后需重新执行。到点强制断开挡不住。断了重跑启动格。

## 5. 双采工作流配对

| 用途 | diffusion_model | LoRA |
|---|---|---|
| 图生视频 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` | `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` |
| 参考视频 / 双采 | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` |
| 视频人物替换 (Character Swap) | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `h3_character_swap_v1.5.safetensors` (1.0) + `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` (1.0) |

放大器选 `minimax_h3_latent_upscaler_3d_bf16.safetensors`。`vae_name` 必须是 video VAE，`audio_vae` 必须是 audio VAE。  
*去油 / 写实增强（可选）*：可在 Turbo LoRA 后串联 `h3-realism-people-t2v-i2v-r2v.safetensors`（通用人像去油）或 `minimax-h3-facial-realism-closeup-cp2000.safetensors`（面部特写），推荐强度 `0.4 ~ 0.7`。

## 6. Qwen-Image-2.1 编辑

`vae_name` 选 `qwen_image_2.1_vae_bf16.safetensors`。不要选 MiniMax 的 video / audio VAE，也不要选 `pixel_space`。

| 用途 | unet | clip | vae |
|---|---|---|---|
| 出图 | `qwen_image_2.1_int8_convrot.safetensors` | `qwen3vl_8b_int8_convrot.safetensors` | `qwen_image_2.1_vae_bf16.safetensors` |

`cfg 1`、`euler`、`simple`。`resolution 0` 沿用原图尺寸。整张重画用 16～30 步。2048 比 1024 慢很多，试图用 1024。`cfg` 为 1 时负向提示词不起作用。

## 7. 视频人物替换（Character Swap LoRA）

基于 [`akatz-ai/MiniMax-H3-Character-Swap-LoRA`](https://huggingface.co/akatz-ai/MiniMax-H3-Character-Swap-LoRA)，实现将源视频 `<Video 1>` 中的指定人物替换为参考图像 `<Picture 1>` 的角色形象，同时保留源视频的摄影机运动、运镜节奏、表情神态、背景与光影。

### 核心配置与参数

- **工作流文件**：下载脚本已自动将官方画布工作流保存至 ComfyUI 工作流列表（`H3-Character-Swap-Relay-V2.json`），可在界面直接打开。
- **底模与组件**：
  - `diffusion_model`: `minimax_h3_ref2va_pruned_int8_convrot.safetensors`（Ref2VA INT8 底模）
  - `text_encoder`: `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`
  - `vae`: `minimax_h3_video_vae_fp16.safetensors`
  - `audio_vae`: `minimax_h3_audio_vae_fp32.safetensors`
  - `sam_checkpoint`: `sam3.1_multiplex_fp16.safetensors`（用于自动检测追踪并分割目标人物遮罩）
- **双 LoRA 级联加载（Model-Only LoRA Loader）**：
  1. `h3_character_swap_v1.5.safetensors`（推荐 V1.5，强度 `1.0`；脚本已软链接别名 `h3-v2-challenge-eval-20261013/v2-1000.safetensors`）
  2. `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`（Turbo 8 步加速，强度 `1.0`）
- **采样设置**：
  - 步数：`8` 步
  - CFG：`1.0`
  - 调度器（Scheduler）：`normal`
  - 采样器（Sampler）：`er_sde`
- **输入准备**：
  - 源视频 `<Video 1>`：推荐 24 fps 的平稳连续镜头，长宽必须是 32 的整数倍。
  - 角色参考图 `<Picture 1>`：单人半身或全身清晰立绘，包含明确的面部特征、发型与服饰。
- **提示词编写格式（Prompt）**：
  在原生参考节点中明确指示替换对象与目标角色：
  > Replace the selected person in <Video 1> with the character in <Picture 1>. Keep the reference character's face, hair and clothing. Follow the source performance's pose, gaze, expression and movement. Preserve the scene and the other people.

