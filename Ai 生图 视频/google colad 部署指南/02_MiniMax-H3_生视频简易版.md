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

安装视频生成专用的 KJNodes、VideoHelperSuite、YCNodes、SelfLift、rgthree、ComfyMath、ComfyUI_essentials 与 ComfyUI-Easy-Use 插件并锁死依赖（非破坏性克隆，保留已有模型）。

```python
%cd /content
import os, subprocess

if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer

# 安装视频工作流必备插件
nodes = [
    ("ComfyUI-Manager", "https://github.com/ltdrdata/ComfyUI-Manager.git", False),
    ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy.git", False),
    ("ComfyMath", "https://github.com/evanspearman/ComfyMath.git", False),
    ("ComfyUI-Easy-Use", "https://github.com/yolain/ComfyUI-Easy-Use.git", True),
    ("ComfyUI_essentials", "https://github.com/cubiq/ComfyUI_essentials.git", True),
    ("ComfyUI-VideoHelperSuite", "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git", True),
    ("ComfyUI-KJNodes", "https://github.com/kijai/ComfyUI-KJNodes.git", True),
    ("ComfyUI-YCNodes-MiniMax-H3", "https://github.com/yichengup/ComfyUI-YCNodes-MiniMax-H3.git", False),
    ("comfyui-SelfLift", "https://github.com/facok/comfyui-SelfLift.git", False),
]

for folder, url, has_req in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}
    if has_req and os.path.exists(f"{target_path}/requirements.txt"):
        !pip install -q -r {target_path}/requirements.txt "pillow<13.0"

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ ComfyUI 与视频全套插件安装完成！")
```

---

## 2. 挂载 60GB 内存盘与下载 MiniMax-H3 权重（防爆盘方案）

启用 60GB RAMDisk 内存盘：将约 18GB 的 32B 文本编码器转移至内存盘，物理磁盘占用降至 ~45GB（立省 18GB），且文本编码加载速度提升数十倍。包含断点续传保护与别名软链接。

```python
import os, shutil, subprocess
from huggingface_hub import hf_hub_download

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
COMFY = "/content/ComfyUI"
RAMDISK_DIR = "/mnt/ramdisk"
SAFE_DISK_FREE_GB = 25.0

# 1. 挂载 60GB 内存盘
if not os.path.ismount(RAMDISK_DIR):
    os.makedirs(RAMDISK_DIR, exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=60G", "tmpfs", RAMDISK_DIR], check=False)

# 2. 基础目录初始化
for folder in ("loras", "vae", "text_encoders", "diffusion_models", "latent_upscale_models"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)
    os.makedirs(os.path.join(RAMDISK_DIR, "models", folder), exist_ok=True)

# 3. 智能双存盘下载函数
def smart_download(repo_id: str, hf_filename: str) -> str:
    comfy_target = os.path.join(COMFY, "models", hf_filename)
    ram_target = os.path.join(RAMDISK_DIR, "models", hf_filename)

    free_disk_gb = shutil.disk_usage("/content").free / (1024**3)
    use_ramdisk = (free_disk_gb < SAFE_DISK_FREE_GB) or ("text_encoders" in hf_filename)

    if use_ramdisk:
        if os.path.exists(comfy_target) and not os.path.islink(comfy_target) and os.path.getsize(comfy_target) > 10_000_000:
            os.makedirs(os.path.dirname(ram_target), exist_ok=True)
            shutil.move(comfy_target, ram_target)
            os.symlink(ram_target, comfy_target)
            return comfy_target

        if os.path.exists(ram_target) and os.path.getsize(ram_target) > 10_000_000:
            if not os.path.exists(comfy_target):
                os.symlink(ram_target, comfy_target)
            return comfy_target

        os.makedirs(os.path.dirname(ram_target), exist_ok=True)
        path = hf_hub_download(repo_id=repo_id, filename=hf_filename, local_dir=os.path.join(RAMDISK_DIR, "models"))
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

        os.makedirs(os.path.dirname(comfy_target), exist_ok=True)
        path = hf_hub_download(repo_id=repo_id, filename=hf_filename, local_dir=os.path.join(COMFY, "models"))

    return comfy_target

# 4. 下载核心视频模型
files = [
    ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"),
    ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"),
    ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"),
]

for repo_id, filename in files:
    smart_download(repo_id, filename)

# 5. 下载 3D Latent 视频放大器模型并建立软链接
up_target = smart_download(
    "LBH-123-AI/Minimax_h3_latent_Upscaler",
    "minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors"
)
up_dir = os.path.join(COMFY, "models/latent_upscale_models")
real = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors")
alias = os.path.join(up_dir, "minimax_h3_latent_upscaler_3d_bf16.safetensors")
if not os.path.exists(real) and os.path.exists(up_target):
    os.symlink(up_target, real)
if not os.path.exists(alias) and os.path.exists(real):
    os.symlink(real, alias)

# 6. 建立 32B 文本编码器与 768p 别名兼容
enc_dir = os.path.join(COMFY, "models/text_encoders")
src_enc = os.path.join(enc_dir, "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
dst_enc = os.path.join(enc_dir, "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors")
if os.path.exists(src_enc) and not os.path.exists(dst_enc):
    os.symlink(src_enc, dst_enc)

t8_real = os.path.join(COMFY, "models/loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors")
t8_alias = os.path.join(COMFY, "models/loras/minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors")
if os.path.exists(t8_real) and not os.path.exists(t8_alias):
    os.symlink(t8_real, t8_alias)

# 7. 清理缓存并查看存储
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
if os.path.exists(hf_cache):
    shutil.rmtree(hf_cache, ignore_errors=True)

os.system("df -h / /mnt/ramdisk")
print("✅ MiniMax-H3 视频权重与软链接就绪！")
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
!python -u main.py --listen 0.0.0.0 --port 8188 --highvram --enable-cors-header 2>&1 | tee /content/comfy.log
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
