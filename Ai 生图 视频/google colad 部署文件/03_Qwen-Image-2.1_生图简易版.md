# Qwen-Image-2.1 AI 生图与编辑 Colab 部署指南（Cloudflare 直连版）

本指南专为 **Qwen-Image-2.1 图像生成、精准编辑与 BFS 换脸/换装** 打造。  
相比原本合辑，已剥离所有视频模型与冗余插件，**磁盘占用从 80GB 骤降至约 20GB**。  
已集成 **Cloudflare 隧道（`skyai.help`）+ Colab 原生直连双通道**，开箱即用！

---

## 硬件与环境建议
- **推荐 GPU**：NVIDIA T4 (免费版即可运行) 或 L4 / A100 (出图速度更快)。
- **磁盘需求**：约 20 GB 空间。
- **核心特性**：INT8 量化主干、低显存占用、免配置公网直连。

---

## 1. 克隆 ComfyUI 与核心插件

安装 ComfyUI 基础环境、ComfyUI-Manager 与 rgthree 快捷控制插件（非破坏性克隆，保留已有模型）。

```python
%cd /content
import os, subprocess

if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer

# 安装必备节点：ComfyUI-Manager 与 rgthree 便捷控制节点
nodes = [
    ("ComfyUI-Manager", "https://github.com/ltdrdata/ComfyUI-Manager.git"),
    ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy.git"),
]

for folder, url in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ 基础环境与插件准备就绪！")
```

---

## 2. 一键高速下载模型权重

本单元格启用 `hf_transfer` 极速下载引擎，支持中断续传（已存在大文件自动跳过）。  
仅下载 Qwen 2.1 INT8 量化主干、8B 文本编码器、图像专用 VAE 以及 BFS 换脸/换装 LoRA。

```python
import os, shutil
from huggingface_hub import hf_hub_download

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
COMFY = "/content/ComfyUI"

# 创建模型目录结构
for folder in ("loras", "vae", "text_encoders", "diffusion_models"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)

# 1. 下载 Qwen-Image-2.1 核心生图三件套
files = [
    ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"),
    ("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_int8_convrot.safetensors"),
    ("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors"),
]

for repo_id, filename in files:
    dst = os.path.join(COMFY, "models", filename)
    if os.path.exists(dst) and os.path.getsize(dst) > 10_000_000:
        continue
    hf_hub_download(repo_id=repo_id, filename=filename, local_dir=os.path.join(COMFY, "models"))

# 2. 下载 BFS 高保真人脸替换与身体替换 LoRA
lora_dir = os.path.join(COMFY, "models", "loras")
for name in (
    "bfs_head_v1.1_qwen_2.1.safetensors",
    "bfs_body_swap_v1.0_qwen_2.1.safetensors",
):
    dst = os.path.join(lora_dir, name)
    if os.path.exists(dst) and os.path.getsize(dst) > 10_000_000:
        continue
    hf_hub_download(repo_id="Alissonerdx/BFS-Best-Face-Swap", filename=name, local_dir=lora_dir)

# 3. 清理缓存并查看存储
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
if os.path.exists(hf_cache):
    shutil.rmtree(hf_cache, ignore_errors=True)

os.system("df -h /")
print("✅ Qwen-Image-2.1 生图权重就绪！")
```

> 💡 **提示**：若下载时遇到权限提示，可先在 Colab 侧边栏「密钥 (Secrets)」中添加 `HF_TOKEN`，并在上方代码最前加上：
> ```python
> from google.colab import userdata
> os.environ["HF_TOKEN"] = userdata.get("HF_TOKEN")
> ```

---

## 3. Cloudflare 一键启动

本启动单元格已集成：
1. **GPU 呼吸保活**：后台低功耗脉冲防机房空闲回收；
2. **Cloudflare 访问地址**：自动连接 `skyai.help` 命名隧道，直接点击公网访问；
3. **Colab 原生直连地址**：官方原生代理通道备用。

```python
%cd /content/ComfyUI
import os, time, shutil, subprocess, threading
from google.colab.output import eval_js

# ---------- 1. GPU 空闲回收防护（后台静默运行）----------
def gpu_breathe(seconds=120):
    while True:
        try:
            import torch
            x = torch.randn(256, 256, device="cuda")
            _ = (x @ x).sum()
            torch.cuda.synchronize()
            del x
        except Exception:
            pass
        time.sleep(seconds)

threading.Thread(target=gpu_breathe, daemon=True).start()
print("⚡ GPU 呼吸守护线程已开启")

# ---------- 2. 清理旧进程与端口占用 ----------
!fuser -k 8188/tcp > /dev/null 2>&1
!killall cloudflared > /dev/null 2>&1
time.sleep(2)

# ---------- 3. 启动 Cloudflare 命名隧道 (skyai.help) ----------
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

# ---------- 4. 打印 Cloudflare + Colab 原生双访问地址 ----------
print("=" * 65)
print("🌐 Cloudflare 访问地址:", "https://skyai.help/?frontend=classic" if ok else "还没连上 (隧道注册中...)")
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("🚀 Colab 原生直连地址:", colab_url)
    print("🚀 Colab 原生直连 (经典前端):", colab_url + "?frontend=classic")
except Exception as e:
    print("   原生直连获取失败:", e)
print("=" * 65)

# ---------- 5. 启动 ComfyUI 主程序 ----------
# 实时流式输出加载与推理日志，同时留存到 /content/comfy.log
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 --enable-cors-header 2>&1 | tee /content/comfy.log
```

---

## 4. 浏览器防断（可选）

如需离开页面防止浏览器闲置，在 Colab 笔记本页面按下 `F12` ➜ 切换到 `Console` ➜ 粘贴运行：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

---

## 5. Qwen-Image-2.1 出图与编辑参数配对指南

加载工作流时，请按如下配置填入对应槽位：

| 节点槽位 | 推荐填入的模型文件名 | 说明 |
| :--- | :--- | :--- |
| **UNET / Diffusion** | `qwen_image_2.1_int8_convrot.safetensors` | INT8 量化主干，显存友好 |
| **CLIP / Text Encoder** | `qwen3vl_8b_int8_convrot.safetensors` | 8B 视觉语言文本编码器 |
| **VAE** | `qwen_image_2.1_vae_bf16.safetensors` | **必须选图像专用 VAE**，勿选视频 VAE |
| **LoRA (人脸替换)** | `bfs_head_v1.1_qwen_2.1.safetensors` | 头部/五官精准置换 |
| **LoRA (身体替换)** | `bfs_body_swap_v1.0_qwen_2.1.safetensors` | 姿态与服饰置换 |

### 推荐推理参数设置：
- **CFG Scale**：设为 `1.0`（注意：CFG 为 1 时无需负向提示词，生图速度最快）。
- **Sampler（采样器）**：`euler`
- **Scheduler（调度器）**：`simple`
- **采样步数 (Steps)**：
  - 快速预览：`16 ~ 20` 步
  - 精细整张重画 / 高清出图：`24 ~ 30` 步
- **分辨率建议**：优先使用 `1024x1024`，出图速度与质量最佳（2048 耗时会大幅增加）。

---

## 6. 快捷查看日志与排错

```python
# 实时跟随生图进度日志（按停止键退出）
!tail -f /content/comfy.log

# 快速检索报错或执行成功信息
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```
