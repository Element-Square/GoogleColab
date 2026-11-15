# MiniMax-H3 AI 视频生成 Colab 部署指南（免 Cloudflare 简易版）

本指南专为 **MiniMax-H3 图生视频 (FL2VA)、参考视频生视频 (Ref2VA) 与 SelfLift 双采高清生成** 打造。  
相比原本合辑，已彻底剥离 Qwen 生图冗余模型，**专注于超强视频生成链路**。  
完全移除繁琐且门槛极高的 Cloudflare 命名隧道，采用 **Colab 原生直连 + Localtunnel 双通道**，零门槛一键启动！

---

## 硬件与环境需求
- **推荐 GPU**：Google Colab **NVIDIA A100-SXM4-80GB**（必须开启高显存模式 `--highvram`）。
- **磁盘需求**：约 65 GB 空间。
- **支持场景**：图生视频 (FL2VA)、参考视频 (Ref2VA)、SelfLift 双采样高清视频。

---

## 1. 克隆 ComfyUI 与视频专用插件

先清理环境，一并安装视频生成专用的 KJNodes、VideoHelperSuite、YCNodes、SelfLift 与 rgthree 插件并补齐依赖。

```python
%cd /content
!rm -rf /content/ComfyUI
!git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git
%cd /content/ComfyUI
!pip install -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer

# 安装视频工作流必备插件
%cd /content/ComfyUI/custom_nodes
!git clone --depth 1 https://github.com/ltdrdata/ComfyUI-Manager.git
!git clone --depth 1 https://github.com/kijai/ComfyUI-KJNodes.git
!git clone --depth 1 https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git
!git clone --depth 1 https://github.com/yichengup/ComfyUI-YCNodes-MiniMax-H3.git
!git clone --depth 1 https://github.com/facok/comfyui-SelfLift.git
!git clone --depth 1 https://github.com/rgthree/rgthree-comfy.git

# 安装插件专属依赖
%cd /content/ComfyUI/custom_nodes/ComfyUI-KJNodes
!pip install -q -r requirements.txt
%cd /content/ComfyUI/custom_nodes/ComfyUI-VideoHelperSuite
!pip install -q -r requirements.txt

%cd /content/ComfyUI
print("✨ ComfyUI 与视频全套插件安装完成！")
```

---

## 2. 一键高速下载 MiniMax-H3 视频权重

启用 `hf_transfer` 极速并发下载引擎，包含断点续传保护，并自动为 SelfLift 和文本编码器创建必需的别名软链接。

```python
import os
from huggingface_hub import hf_hub_download

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
COMFY = "/content/ComfyUI"

# 创建模型目录结构
for folder in ("loras", "vae", "text_encoders", "diffusion_models", "latent_upscale_models"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)

# 1. 下载 MiniMax-H3 核心视频模型
files = [
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
    ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"),
    ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"),
]

for repo_id, filename in files:
    dst = os.path.join(COMFY, "models", filename)
    if os.path.exists(dst) and os.path.getsize(dst) > 10_000_000:
        print("已存在跳过:", os.path.basename(dst))
        continue
    print(f"正在下载: {filename} ...")
    path = hf_hub_download(repo_id=repo_id, filename=filename, local_dir=os.path.join(COMFY, "models"))
    print("完成:", os.path.basename(path), f"({round(os.path.getsize(path) / 1024**3, 2)} GB)")

# 2. 下载 3D Latent 视频放大器模型并建立 SelfLift 软链接
print("正在下载 3D Latent 放大器...")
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

# 3. 建立 32B 文本编码器别名兼容
enc_dir = os.path.join(COMFY, "models/text_encoders")
src_enc = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
dst_enc = os.path.join(enc_dir, "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors")
if not os.path.exists(dst_enc):
    os.symlink(src_enc, dst_enc)

print("\n🎉 MiniMax-H3 全套视频权重与软链接配置完成！")
```

---

## 3. 免 Cloudflare 一键启动

本启动单元格集成：
1. **GPU 呼吸保活**：每隔 120 秒静默心跳，防止 A100 闲置被机房提前回收；
2. **Colab 原生直连通道**：官方原生端口代理，一键点击直达经典界面；
3. **Localtunnel 备用穿透**：全自动拉起公网隧道并获取密码 IP，免任何注册。

```python
%cd /content/ComfyUI
import os, time, socket, subprocess, threading
import urllib.request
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
time.sleep(1)

# ---------- 3. 启动 Localtunnel 备用公网隧道 ----------
subprocess.Popen(
    ["npx", "-y", "localtunnel", "--port", "8188"],
    stdout=open("/content/localtunnel.log", "w"),
    stderr=subprocess.STDOUT
)

time.sleep(4)
public_ip = "获取中"
try:
    public_ip = urllib.request.urlopen("https://ipv4.icanhazip.com", timeout=5).read().decode("utf8").strip()
except Exception:
    pass

tunnel_url = ""
if os.path.exists("/content/localtunnel.log"):
    for line in open("/content/localtunnel.log"):
        if "url is:" in line:
            tunnel_url = line.strip().split("url is:")[-1].strip()

# ---------- 4. 输出连接信息 ----------
print("=" * 65)
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("🚀【首选·原生直连】点击直接打开:")
    print("   " + colab_url + "?frontend=classic")
except Exception:
    pass

if tunnel_url:
    print("\n🌐【备用·公网直连】若原生打不开可访问:")
    print("   " + tunnel_url + "/?frontend=classic")
    print("   * 备用地址访问密码 (Tunnel Password):", public_ip)
print("=" * 65)

# ---------- 5. 启动 ComfyUI ----------
# 实时流式输出加载与推理日志，同时留存到 /content/comfy.log
!python -u main.py --listen 0.0.0.0 --port 8188 --enable-cors-header 2>&1 | tee /content/comfy.log
```

---

## 4. 浏览器防断（可选）

如需离开页面防止浏览器闲置，在 Colab 笔记本页面按下 `F12` ➜ 切换到 `Console` ➜ 粘贴运行：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

---

## 5. MiniMax-H3 工作流与参数配对速查表

在 ComfyUI 加载工作流时，请按生成类型核对对应槽位的模型：

| 视频工作流类型 | Diffusion 模型 (底模) | 专用加速 LoRA | 对应采样步数 |
| :--- | :--- | :--- | :--- |
| **FL2VA (图生视频)** | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` | `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` | 推荐 **8 步** |
| **Ref2VA (参考生视频)** | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` | `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` | 推荐 **4 步** |
| **SelfLift 双采高清放大** | 前段用 Ref2VA 底模，后段接 3D 放大器 | 搭配 4 步 Ref2V LoRA 与 Upscaler | 双阶段级联推理 |

### 核心节点注意要点：
1. **VAE 选用**：
   - 画面 VAE (`vae_name`)：必须选择 `minimax_h3_video_vae_fp16.safetensors`；
   - 伴音 VAE (`audio_vae`)：必须选择 `minimax_h3_audio_vae_fp32.safetensors`。
2. **放大器选用**：
   - `latent_upscaler` 选用 `minimax_h3_latent_upscaler_3d_bf16.safetensors`。
3. **输出路径**：
   - 生成的视频文件默认存放在 `/content/ComfyUI/output/` 目录下，会话结束前记得下载或同步至 Google Drive。

---

## 6. 快捷查看日志与排错

```python
# 1. 实时流式跟随日志（视频渲染时查看帧生成进度）
!tail -f /content/comfy.log

# 2. 检查显存与主要进程状态
!nvidia-smi
!ps aux | grep main.py | grep -v grep

# 3. 过滤关键报错与提示词接收
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```
