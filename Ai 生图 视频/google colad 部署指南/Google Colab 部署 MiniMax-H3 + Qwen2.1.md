# MiniMax-H3 + Qwen-Image-2.1 Colab 安装（A100 80GB）

给 A100-SXM4-80GB。包含图生视频 FL2VA、参考视频 Ref2VA、双采 SelfLift，以及 Qwen-Image-2.1 编辑。外网用 Cloudflare 命名隧道 `skyai.help`，不要再用 ngrok。

磁盘大约 80GB。两个 H3 INT8 底模、文本编码器、两个 VAE、放大器，加上 Qwen 2.1 的 int8 主干和文本编码器。不再下 Qwen 的 bf16。

## 1. 克隆 ComfyUI 和节点

先删旧目录，避免插件被克隆到根目录。SelfLift 工作流除了原生 H3 节点，还要 KJNodes、VideoHelperSuite、YCNodes、SelfLift、rgthree。

```python
%cd /content
!rm -rf /content/ComfyUI
!git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git
%cd /content/ComfyUI
!pip install -r requirements.txt
!pip install -q huggingface_hub hf_transfer

%cd /content/ComfyUI/custom_nodes
!git clone --depth 1 https://github.com/ltdrdata/ComfyUI-Manager.git
!git clone --depth 1 https://github.com/kijai/ComfyUI-KJNodes.git
!git clone --depth 1 https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git
!git clone --depth 1 https://github.com/yichengup/ComfyUI-YCNodes-MiniMax-H3.git
!git clone --depth 1 https://github.com/facok/comfyui-SelfLift.git
!git clone --depth 1 https://github.com/rgthree/rgthree-comfy.git

%cd /content/ComfyUI/custom_nodes/ComfyUI-KJNodes
!pip install -q -r requirements.txt
%cd /content/ComfyUI/custom_nodes/ComfyUI-VideoHelperSuite
!pip install -q -r requirements.txt
%cd /content/ComfyUI
```

ComfyUI 0.39 已有原生 `MiniMaxH3ReferenceToVideo`。参考视频不要再装 `ComfyUI-MiniMax-H3-Turbo`。不要和 AICG3D 同时装 `ComfyUI-MiniMaxH3-Easy`，类名会撞。

## 2. 下载权重

这是 Python 单元格，不是 `%%bash`。中断后重跑同一格会续传。已存在且大于 10MB 的文件会跳过。

Qwen 只下 int8。`qwen_image_2.1_bf16`（14.2GB）和 `qwen3vl_8b_bf16`（17.5GB）已去掉。

```python
import os
from huggingface_hub import hf_hub_download

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
COMFY = "/content/ComfyUI"
for folder in ("loras", "vae", "text_encoders", "diffusion_models", "latent_upscale_models"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)

files = [
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
    ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"),
    ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"),
    ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"),
    ("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_int8_convrot.safetensors"),
    ("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors"),
]

for repo_id, filename in files:
    dst = os.path.join(COMFY, "models", filename)
    if os.path.exists(dst) and os.path.getsize(dst) > 10_000_000:
        print("skip", os.path.basename(dst))
        continue
    path = hf_hub_download(repo_id=repo_id, filename=filename, local_dir=os.path.join(COMFY, "models"))
    print(os.path.basename(path), round(os.path.getsize(path) / 1024**3, 2), "GB")

lora_dir = os.path.join(COMFY, "models", "loras")
for name in (
    "bfs_head_v1.1_qwen_2.1.safetensors",
    "bfs_body_swap_v1.0_qwen_2.1.safetensors",
):
    path = hf_hub_download(
        repo_id="Alissonerdx/BFS-Best-Face-Swap",
        filename=name,
        local_dir=lora_dir,
    )
    print(os.path.basename(path), round(os.path.getsize(path) / 1024**2, 1), "MB")

up_repo = "minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors"
up_src = hf_hub_download(
    repo_id="LBH-123-AI/Minimax_h3_latent_Upscaler",
    filename=up_repo,
    local_dir=os.path.join(COMFY, "models"),
)
up_dir = os.path.join(COMFY, "models/latent_upscale_models")
real = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors")
alias = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_bf16.safetensors")
if not os.path.exists(real):
    os.symlink(os.path.abspath(up_src), real)
if not os.path.exists(alias):
    os.symlink(real, alias)
print("upscaler", os.listdir(up_dir))

enc = os.path.join(COMFY, "models/text_encoders")
src = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
dst = os.path.join(enc, "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors")
if not os.path.exists(dst):
    os.symlink(src, dst)
print("ready")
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

A100 80GB 用 `--highvram`。`--no-autoupdate` 和 `--protocol http2` 必须放在 `run` 前面。Colab 上 QUIC 缓冲不够，不用 HTTP/2 时 WebSocket 会被掐断。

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
!python -u main.py --listen 0.0.0.0 --port 8188 --highvram --enable-cors-header 2>&1 | tee /content/comfy.log
```

打印出地址后再开。用无痕窗口。白屏或停在标志，用带 `?frontend=classic` 的这个。Colab 断了重跑这一格，域名不用改。不要执行 `killall python`。

> **日志输出说明**：
> - 运行上述命令后，单元格会保持运行并**实时流式输出日志**（包括节点加载、接收 Prompt、采样进度与报错详情）。
> - 若需要将其转入后台静默运行，可将最后一行替换为：
>   ```python
>   subprocess.Popen(["python", "main.py", "--listen", "0.0.0.0", "--port", "8188", "--highvram", "--enable-cors-header"], stdout=open("/content/comfy.log", "w"), stderr=subprocess.STDOUT)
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

放大器选 `minimax_h3_latent_upscaler_3d_bf16.safetensors`。`vae_name` 必须是 video VAE，`audio_vae` 必须是 audio VAE。

## 6. Qwen-Image-2.1 编辑

`vae_name` 选 `qwen_image_2.1_vae_bf16.safetensors`。不要选 MiniMax 的 video / audio VAE，也不要选 `pixel_space`。

| 用途 | unet | clip | vae |
|---|---|---|---|
| 出图 | `qwen_image_2.1_int8_convrot.safetensors` | `qwen3vl_8b_int8_convrot.safetensors` | `qwen_image_2.1_vae_bf16.safetensors` |

`cfg 1`、`euler`、`simple`。`resolution 0` 沿用原图尺寸。整张重画用 16～30 步。2048 比 1024 慢很多，试图用 1024。`cfg` 为 1 时负向提示词不起作用。
