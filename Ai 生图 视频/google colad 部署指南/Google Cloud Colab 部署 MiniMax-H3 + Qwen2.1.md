# MiniMax-H3 + Qwen-Image-2.1 Colab 安装

A100 80GB。权重放 Google Drive 的 `ComfyModels`，外网用 Cloudflare。断线后只跑最后一格。

## 1. 主号：权重下到 Drive

只在下载过模型的那个谷歌号跑一次。使用号不要跑。

```python
from google.colab import drive
drive.mount("/content/drive")

import os
from huggingface_hub import hf_hub_download

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
!pip install -q hf_transfer huggingface_hub

ROOT = "/content/drive/MyDrive/ComfyModels"
for folder in ("loras", "vae", "text_encoders", "diffusion_models", "latent_upscale_models"):
    os.makedirs(os.path.join(ROOT, folder), exist_ok=True)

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
    dst = os.path.join(ROOT, filename)
    if os.path.exists(dst) and os.path.getsize(dst) > 10_000_000:
        print("skip", filename)
        continue
    hf_hub_download(repo_id, filename, local_dir=ROOT)
    print("got", filename)

lora_dir = os.path.join(ROOT, "loras")
for name in ("bfs_head_v1.1_qwen_2.1.safetensors", "bfs_body_swap_v1.0_qwen_2.1.safetensors"):
    dst = os.path.join(lora_dir, name)
    if not (os.path.exists(dst) and os.path.getsize(dst) > 10_000_000):
        hf_hub_download("Alissonerdx/BFS-Best-Face-Swap", name, local_dir=lora_dir)
    print("lora", name)

import shutil
up_src = hf_hub_download(
    "LBH-123-AI/Minimax_h3_latent_Upscaler",
    "minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors",
    local_dir=ROOT,
)
up_dir = os.path.join(ROOT, "latent_upscale_models")
os.makedirs(up_dir, exist_ok=True)
real = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors")
alias = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_bf16.safetensors")
if not os.path.exists(real):
    shutil.copy2(up_src, real)
if not os.path.exists(alias):
    shutil.copy2(real, alias)
print("done", os.listdir(ROOT))
```

下完后，主号 Drive 里右键 `ComfyModels` → 共享给其他号，权限查看者即可。

使用号：Drive → 与我共享 → 右键 `ComfyModels` → 整理 → 添加快捷方式 → 放到我的云端硬盘根目录。这样路径才是 `/content/drive/MyDrive/ComfyModels`。

Drive 上不要建软链，会报 `Operation not supported`。软链只在 Colab 本地做。

## 2. 断线后只跑这一格

已克隆跳过，已挂盘跳过，已软链跳过，然后启动。第一次会克隆，并弹一次挂盘授权。

`token` 和最后的地址换成这一台的。下面这串是现有 `colab-comfy` 的，`k7m2qx` 必须已加在这条隧道的已发布应用程序里。

```python
import os, shutil, socket, time, subprocess, threading

COMFY = "/content/ComfyUI"
ROOT = "/content/drive/MyDrive/ComfyModels"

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

if not os.path.exists(f"{COMFY}/main.py"):
    print("clone")
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI
    !pip install -q -r /content/ComfyUI/requirements.txt huggingface_hub
    %cd /content/ComfyUI/custom_nodes
    !git clone --depth 1 https://github.com/ltdrdata/ComfyUI-Manager.git
    !git clone --depth 1 https://github.com/kijai/ComfyUI-KJNodes.git
    !git clone --depth 1 https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git
    !git clone --depth 1 https://github.com/yichengup/ComfyUI-YCNodes-MiniMax-H3.git
    !git clone --depth 1 https://github.com/facok/comfyui-SelfLift.git
    !git clone --depth 1 https://github.com/rgthree/rgthree-comfy.git
    !pip install -q -r /content/ComfyUI/custom_nodes/ComfyUI-KJNodes/requirements.txt
    !pip install -q -r /content/ComfyUI/custom_nodes/ComfyUI-VideoHelperSuite/requirements.txt
else:
    print("comfy ok")

if not os.path.isdir("/content/drive/MyDrive"):
    from google.colab import drive
    drive.mount("/content/drive")
else:
    print("drive ok")

if not os.path.isdir(ROOT):
    raise SystemExit("Drive 里没有 ComfyModels，先加快捷方式到我的云端硬盘")

for folder in ("loras", "vae", "text_encoders", "diffusion_models", "latent_upscale_models"):
    os.makedirs(f"{COMFY}/models/{folder}", exist_ok=True)
    src_dir = os.path.join(ROOT, folder)
    if not os.path.isdir(src_dir):
        print("missing", folder)
        continue
    for name in os.listdir(src_dir):
        if name.startswith("."):
            continue
        src = os.path.join(src_dir, name)
        dst = f"{COMFY}/models/{folder}/{name}"
        if not os.path.exists(dst):
            os.symlink(src, dst)
print("models ok")

%cd /content/ComfyUI
from google.colab.output import eval_js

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

print("=" * 60)
print("Cloudflare 访问地址:", "https://k7m2qx.skyai.help/?frontend=classic" if ok else open("/content/cloudflared.log").read()[-800:])
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("Colab 原生直连地址:", colab_url)
    print("Colab 原生直连 (经典前端):", colab_url + "?frontend=classic")
except Exception:
    pass
print("=" * 60)

# 启动 ComfyUI 并实时输出日志（日志直接打印在下方，同时写入 /content/comfy.log）
!python -u main.py --listen 0.0.0.0 --port 8188 --highvram --enable-cors-header 2>&1 | tee /content/comfy.log
```

打出地址再用无痕窗口开。白屏用带 `?frontend=classic` 的这个。

> **日志输出说明**：
> - 运行上述命令后，单元格会保持运行并**实时流式输出日志**（包括节点加载、接收 Prompt、采样进度与报错详情）。
> - 若需要将其转入后台静默运行，可将最后一行替换为：
>   ```python
>   subprocess.Popen(["python", "main.py", "--listen", "0.0.0.0", "--port", "8188", "--highvram", "--enable-cors-header"], stdout=open("/content/comfy.log", "a"), stderr=subprocess.STDOUT, cwd=COMFY)
>   ```

## 3. 浏览器防断（手动）

GPU 空闲回收已在第 2 格自动启动。页面闲置断开需要在 Colab 笔记本页面（不是 ComfyUI 页面）的浏览器控制台执行：

1. 打开 Colab 笔记本标签页。
2. 按 F12 打开开发者工具 → Console。
3. 粘贴并回车：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

刷新页面后需重新执行。到点强制断开挡不住。断了重跑第 2 格。

## 4. 配对

| 用途 | diffusion_model | LoRA |
|---|---|---|
| 图生视频 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` | `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` |
| 参考视频 / 双采 | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` |

放大器选 `minimax_h3_latent_upscaler_3d_bf16.safetensors`。`vae_name` 用 video VAE，`audio_vae` 用 audio VAE。

Qwen 编辑的 `vae_name` 选 `qwen_image_2.1_vae_bf16.safetensors`。不要选 MiniMax 的 VAE，也不要选 `pixel_space`。

## 5. 排错与日志查看

```python
# 1. 实时流式跟随日志（执行生图/生视频时可在此实时查看进度与节点日志，按停止按钮退出）
!tail -f /content/comfy.log
```

```python
# 2. 查看文件状态与最新日志切片
!ls -l /content/ComfyUI/main.py
!tail -n 50 /content/comfy.log
!tail -n 30 /content/cloudflared.log

# 3. 检索日志中的关键事件（提示词接收、节点执行、错误与异常）
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```

| 现象 | 处理 |
|---|---|
| `mount failed` | 弹窗选当前这个号，允许弹窗，不要加 `force_remount` |
| `Read-only file system` | 使用号在往共享盘写。不要跑下载格 |
| `Operation not supported` | 在 Drive 上建了软链。软链只在 `/content/ComfyUI/models` |
| `没有 ComfyModels` | 使用号没把快捷方式加到我的云端硬盘 |
| `Invalid tunnel secret` | 轮换令牌，换格子里的串 |
| 停在 Comfy 标志 | 确认有 `--protocol http2`，域名页 WebSockets 已开 |
