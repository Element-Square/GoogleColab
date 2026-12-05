# MiniMax-H3-Image AI 图像生成与编辑 Colab 部署指南（Cloudflare 直连版）

本指南专为 **MiniMax-H3-Image（33.1B DiT 原生 1600 万像素超高清生图与多参考改图）** 单独打造。  
相比综合大合辑，已彻底剥离视频模型（FL2VA/Ref2VA/3D放大器）与 Qwen 冗余权重，**开箱即用，极速部署**。  
已集成 **Cloudflare 隧道（`skyai.help`）+ Colab 原生直连双通道**，一键启动！

---

## 硬件与环境需求
- **推荐 GPU**：Google Colab **NVIDIA A100-SXM4-80GB**（必须开启高显存模式 `--reserve-vram 4.0`，出图速度最快）。
- **磁盘需求**：约 38 GB 物理空间（已启用 60GB 内存盘动态承载 32B 文本编码器，物理磁盘立省 ~15GB）。
- **支持场景**：原生超高清文生图（最高 4096×4096）、图生图、`<Picture 1>` / `<Picture 2>` 多参考角色与主体指令编辑。

---

## 1. 克隆 ComfyUI 与核心插件

安装 ComfyUI 基础环境、ComfyUI-Manager、rgthree 快捷控制、ComfyUI-Easy-Use 与 ComfyUI_essentials 节点，并锁定 `"pillow<13.0"` 杜绝依赖冲突（非破坏性克隆，保留已有模型）。

```python
%cd /content
import os, subprocess

if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer

# 安装必备插件
nodes = [
    ("ComfyUI-Manager", "https://github.com/ltdrdata/ComfyUI-Manager.git", False),
    ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy.git", False),
    ("ComfyUI-Easy-Use", "https://github.com/yolain/ComfyUI-Easy-Use.git", True),
    ("ComfyUI_essentials", "https://github.com/cubiq/ComfyUI_essentials.git", True),
]

for folder, url, has_req in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}
    if has_req and os.path.exists(f"{target_path}/requirements.txt"):
        !pip install -q -r {target_path}/requirements.txt "pillow<13.0"

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ ComfyUI 基础环境与图像插件安装完成！")
```

---

## 2. 挂载 60GB 内存盘与下载 MiniMax-H3-Image 权重（防爆盘方案）

启用 60GB RAMDisk 内存盘：将约 15GB 的 32B Qwen3-VL 文本编码器转移至内存盘，物理磁盘占用降至 ~25GB，且编码器加载速度提升数十倍。包含断点续传保护与别名软链接。

```python
import os, shutil, subprocess, psutil, time
os.environ["HF_HUB_DISABLE_XET"] = "1"
os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
from huggingface_hub import hf_hub_download

COMFY = "/content/ComfyUI"
RAMDISK_DIR = "/mnt/ramdisk"
SAFE_DISK_FREE_GB = 25.0

# 1. 内存安全检测：仅高内存实例 (>60GB，如 A100) 挂载 60GB 内存盘，T4/L4 直接走本地盘防 OOM 断连
has_high_ram = (psutil.virtual_memory().total / (1024**3)) > 60.0
if has_high_ram and not os.path.ismount(RAMDISK_DIR):
    os.makedirs(RAMDISK_DIR, exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=60G", "tmpfs", RAMDISK_DIR], check=False)

# 2. 基础目录初始化
for folder in ("loras", "vae", "text_encoders", "diffusion_models"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)
    if has_high_ram:
        os.makedirs(os.path.join(RAMDISK_DIR, "models", folder), exist_ok=True)

def _robust_hf_download(repo_id: str, hf_filename: str, local_dir: str, final_dest: str) -> str:
    for attempt in range(3):
        try:
            path = hf_hub_download(repo_id=repo_id, filename=hf_filename, local_dir=local_dir)
            if os.path.abspath(path) != os.path.abspath(final_dest):
                os.makedirs(os.path.dirname(final_dest), exist_ok=True)
                shutil.move(path, final_dest)
            return final_dest
        except Exception as e:
            print(f"⚠️ 下载遇到限流/波动 ({e})，切换重试...")
            time.sleep(3 * (attempt + 1))
    os.makedirs(os.path.dirname(final_dest), exist_ok=True)
    url = f"https://huggingface.co/{repo_id}/resolve/main/{hf_filename}"
    subprocess.run(["curl", "-L", "-C", "-", "--retry", "5", "--retry-delay", "3", "-o", final_dest, url], check=True)
    return final_dest

# 3. 智能双存盘下载函数
def smart_download(repo_id: str, hf_filename: str) -> str:
    comfy_target = os.path.join(COMFY, "models", hf_filename)
    ram_target = os.path.join(RAMDISK_DIR, "models", hf_filename)

    free_disk_gb = shutil.disk_usage("/content").free / (1024**3)
    use_ramdisk = has_high_ram and ((free_disk_gb < SAFE_DISK_FREE_GB) or ("text_encoders" in hf_filename))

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

        path = _robust_hf_download(repo_id, hf_filename, os.path.join(RAMDISK_DIR, "models"), ram_target)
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

        _robust_hf_download(repo_id, hf_filename, os.path.join(COMFY, "models"), comfy_target)

    return comfy_target

# 4. 下载 MiniMax-H3-Image 核心生图体系
files = [
    # 共享 32B Qwen3-VL 文本/视觉条件编码器
    ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    # MiniMax-H3-Image 33.1B 核心图像扩散底模 (INT8 量化加速版)
    ("Comfy-Org/MiniMax-H3-Image", "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors"),
    # MiniMax-H3-Image 专用 16 通道图像 VAE (切勿混用视频 VAE)
    ("Comfy-Org/MiniMax-H3-Image", "vae/minimax_h3_image_vae_fp16.safetensors"),
]

for repo_id, filename in files:
    smart_download(repo_id, filename)

# 5. 建立 32B 文本编码器兼容软链接
enc_dir = os.path.join(COMFY, "models/text_encoders")
src_enc = os.path.join(enc_dir, "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
dst_enc = os.path.join(enc_dir, "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors")
if os.path.exists(src_enc) and not os.path.exists(dst_enc):
    os.symlink(src_enc, dst_enc)

# 6. 清理临时下载缓存并打印存储状态
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
if os.path.exists(hf_cache):
    shutil.rmtree(hf_cache, ignore_errors=True)

os.system("df -h / /mnt/ramdisk" if has_high_ram else "df -h /")
print("✅ MiniMax-H3-Image 核心模型全部就绪！")
```

---

## 3. Cloudflare 一键启动

本启动单元格集成：
1. **GPU 呼吸保活**：每隔 120 秒静默心跳，防止 A100 闲置被机房提前回收；
2. **Cloudflare 隧道访问地址**：自动连接 `skyai.help` 命名隧道；
3. **Colab 原生直连通道**：官方原生端口代理，一键点击直达经典界面。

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
# 采用 --reserve-vram 4.0 高显存模式与实时流式日志
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 --enable-cors-header 2>&1 | tee /content/comfy.log
```

---

## 4. 浏览器防断（可选）

如需离开页面防止浏览器闲置，在 Colab 笔记本页面按下 `F12` ➜ 切换到 `Console` ➜ 粘贴运行：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

---

## 5. MiniMax-H3-Image 节点配置与参数配对指南

在工作流中配置 MiniMax-H3-Image 节点时，请严格对应以下模型与参数：

| 节点槽位 | 必须选择的模型文件名 | 关键注意事项 |
| :--- | :--- | :--- |
| **UNET / Diffusion** | `minimax_h3_image_pruned_int8_convrot.safetensors` | 33.1B 核心图像模型，INT8 加速 |
| **CLIP / Text Encoder** | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | **「类型」必须选 `minimax`**，勿留空 |
| **VAE Loader** | `minimax_h3_image_vae_fp16.safetensors` | **必须选专用图像 VAE**（勿选 video_vae） |

### 推荐推理参数设置：
- **采样步数 (Steps)**：固定为 **`6`** 步（蒸馏 Turbo 架构，6 步即可极速高质量收敛）。
- **CFG Scale**：固定为 **`1.0`**（蒸馏底模切勿调高 CFG，否则画面易过曝撕裂；CFG 设为 1 时无需负向提示词）。
- **Sampler（采样器）**：`euler` 或 `dpmpp_2m`
- **Scheduler（调度器）**：`simple` 或 `normal`
- **分辨率推荐**：
  - 标准：`1024x1024` / `1344x768` / `768x1344`
  - 超高清：支持原生直出 `2048x2048` 乃至 `4096x4096`（1600 万像素极细腻画质）。
- **多图参考指令编辑语法**：
  在文本提示词中引用输入图片槽位，例如：
  > *`<Picture 1> 中的女孩换上古典汉服，发髻盘起，站在漫天飞雪的故宫红墙前，保持人物五官一致。`*

---

## 6. 快捷查看日志与排错

```python
# 实时跟随生图进度日志（按停止键退出）
!tail -f /content/comfy.log

# 快速检索报错或执行成功信息
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```
