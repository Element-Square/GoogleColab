# MOSS-Image-Edit 指令改图 Colab 部署指南（Cloudflare 直连版）

本指南专为 **[chinoll/Moss-Image-Edit](https://huggingface.co/chinoll/Moss-Image-Edit)**（基于 `MOSS-Image-SFT` 底座的指令改图 LoRA 补丁）与 **[ComfyUI-Moss-Image-Edit](https://github.com/Chenkin-x/ComfyUI-Moss-Image-Edit)** 打造。  
支持单图参考与最多 4 张多图参考指令改图（换装、改颜色、换光影、换季节与风格迁移）。  
已集成 **Cloudflare 隧道（`skyai.help`）+ Colab 原生直连双通道**，零门槛一键启动！

---

## 硬件与环境需求
- **推荐 GPU**：Google Colab **T4 (16GB) / L4 (24GB) / A100 (40GB/80GB)**（INT8 量化版对显存非常友好）。
- **磁盘需求**：约 25 GB 物理空间。
- **核心模型组件**：
  - 底模：`moss_image_sft_int8_convrot.safetensors`（SFT INT8 量化版，官方推荐与 Edit 补丁配对）
  - 文本编码器：`qwen3.5_9b_int8_convrot.safetensors`
  - VAE：`flux2-vae.safetensors`
  - Edit 补丁：`moss_image_edit.safetensors`（来自 `chinoll/Moss-Image-Edit` 的 `adapter_model.safetensors`）

---

## 1. 克隆 ComfyUI 与 MOSS-Image-Edit 插件

安装最新版 ComfyUI（原生支持 MOSS-Image & Qwen3.5 TE）、ComfyUI-Manager、rgthree 与 `ComfyUI-Moss-Image-Edit`，并将示例工作流自动复制到 ComfyUI 菜单（非破坏性克隆，保留已有模型）。

```python
%cd /content
import os, shutil

# 1. 克隆 ComfyUI 最新核心（原生支持 MOSS Image）
if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer

# 2. 安装必备节点插件
nodes = [
    ("ComfyUI-Manager", "https://github.com/ltdrdata/ComfyUI-Manager.git"),
    ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy.git"),
    ("ComfyUI-Moss-Image-Edit", "https://github.com/Chenkin-x/ComfyUI-Moss-Image-Edit.git"),
]

for folder, url in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}

# 3. 自动将官方示例工作流复制到 ComfyUI 菜单（排除 .api.json）
wf_src = "/content/ComfyUI/custom_nodes/ComfyUI-Moss-Image-Edit/workflows"
wf_dst = "/content/ComfyUI/user/default/workflows"
os.makedirs(wf_dst, exist_ok=True)
if os.path.exists(wf_src):
    for f in os.listdir(wf_src):
        if f.endswith(".json") and not f.endswith(".api.json"):
            shutil.copy2(os.path.join(wf_src, f), os.path.join(wf_dst, f))

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ ComfyUI 环境、MOSS-Image-Edit 插件与示例工作流已就绪！")
```

---

## 2. 挂载内存盘与高速下载四类模型权重（防爆盘/防 OOM）

自动检测系统内存（仅 A100 高内存实例开启 RAMDisk，T4/L4 直接走本地盘防内存溢出断连），下载 SFT INT8 底模、Qwen3.5-9B 编码器、FLUX.2 VAE 及 `chinoll/Moss-Image-Edit` 补丁并建立兼容软链接。

```python
import os, shutil, subprocess, psutil, time
os.environ["HF_HUB_DISABLE_XET"] = "1"
os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
from huggingface_hub import hf_hub_download

COMFY = "/content/ComfyUI"
RAMDISK_DIR = "/mnt/ramdisk"
SAFE_DISK_FREE_GB = 20.0

# 1. 内存安全检测：仅高内存实例 (>60GB，如 A100) 挂载内存盘，T4/L4 直接走本地磁盘防 OOM 断连
has_high_ram = (psutil.virtual_memory().total / (1024**3)) > 60.0
if has_high_ram and not os.path.ismount(RAMDISK_DIR):
    os.makedirs(RAMDISK_DIR, exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=40G", "tmpfs", RAMDISK_DIR], check=False)

# 2. 基础目录初始化
for folder in ("diffusion_models", "text_encoders", "vae", "model_patches", "loras"):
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
            print(f"⚠️ 下载遇到限流/波动 ({e})，切换单线程断点续传重试...")
            time.sleep(3 * (attempt + 1))
    # 终极兜底：使用 curl 直连断点续传，彻底避开 Xet 429 并发限流
    os.makedirs(os.path.dirname(final_dest), exist_ok=True)
    url = f"https://huggingface.co/{repo_id}/resolve/main/{hf_filename}"
    subprocess.run(["curl", "-L", "-C", "-", "--retry", "5", "--retry-delay", "3", "-o", final_dest, url], check=True)
    return final_dest

# 3. 智能双存盘下载函数
def smart_download(repo_id: str, hf_filename: str, local_category: str = "", target_name: str = "") -> str:
    base_name = target_name if target_name else os.path.basename(hf_filename)
    if local_category:
        rel_path = f"{local_category}/{base_name}"
        download_sub = local_category
    else:
        rel_path = f"{os.path.dirname(hf_filename)}/{base_name}" if os.path.dirname(hf_filename) else base_name
        download_sub = os.path.dirname(hf_filename)

    comfy_target = os.path.join(COMFY, "models", rel_path)
    ram_target = os.path.join(RAMDISK_DIR, "models", rel_path)

    free_disk_gb = shutil.disk_usage("/content").free / (1024**3)
    use_ramdisk = has_high_ram and ((free_disk_gb < SAFE_DISK_FREE_GB) or ("text_encoders" in rel_path))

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

        target_dir = os.path.join(RAMDISK_DIR, "models", download_sub) if download_sub else os.path.join(RAMDISK_DIR, "models")
        path = _robust_hf_download(repo_id, hf_filename, target_dir, ram_target)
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
        _robust_hf_download(repo_id, hf_filename, target_dir, comfy_target)

    return comfy_target

# 4. 下载 MOSS-Image SFT 核心三件套（INT8 量化主干 + 9B 编码器 + FLUX.2 VAE）
smart_download("Comfy-Org/MOSS-Image", "diffusion_models/moss_image_sft_int8_convrot.safetensors", local_category="diffusion_models")
smart_download("Comfy-Org/MOSS-Image", "text_encoders/qwen3.5_9b_int8_convrot.safetensors", local_category="text_encoders")
smart_download("Comfy-Org/MOSS-Image", "vae/flux2-vae.safetensors", local_category="vae")

# 5. 下载 chinoll/Moss-Image-Edit 编辑补丁并放入 models/model_patches/
patch_path = smart_download("chinoll/Moss-Image-Edit", "adapter_model.safetensors", local_category="model_patches", target_name="moss_image_edit.safetensors")

# 6. 建立别名与子目录兼容软链接
patch_dir = os.path.join(COMFY, "models/model_patches")
src_p = os.path.join(patch_dir, "moss_image_edit.safetensors")
dst_p = os.path.join(patch_dir, "adapter_model.safetensors")
if os.path.exists(src_p) and not os.path.exists(dst_p):
    os.symlink(src_p, dst_p)

# 兼容部分工作流放在 loras/ 或 diffusion_models/moss/ 子目录的情况
lora_p = os.path.join(COMFY, "models/loras/moss_image_edit.safetensors")
if os.path.exists(src_p) and not os.path.exists(lora_p):
    os.symlink(src_p, lora_p)

moss_sub = os.path.join(COMFY, "models/diffusion_models/moss")
os.makedirs(moss_sub, exist_ok=True)
src_sft = os.path.join(COMFY, "models/diffusion_models/moss_image_sft_int8_convrot.safetensors")
dst_sft = os.path.join(moss_sub, "moss_image_sft_int8_convrot.safetensors")
if os.path.exists(src_sft) and not os.path.exists(dst_sft):
    os.symlink(src_sft, dst_sft)

# 7. 清理临时缓存并打印存储状态
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
if os.path.exists(hf_cache):
    shutil.rmtree(hf_cache, ignore_errors=True)

os.system("df -h / /mnt/ramdisk" if has_high_ram else "df -h /")
print("✅ MOSS-Image-Edit 全部模型与补丁就绪！")
```

---

## 3. 一键启动并输出 Cloudflare + 直连访问链接

本启动单元格集成：
1. **GPU 呼吸保活**：每隔 120 秒静默心跳，防止闲置被机房提前回收；
2. **Cloudflare 隧道访问地址**：自动连接 `skyai.help` 命名隧道；
3. **Colab 原生直连通道**：毫秒级立即可用，一键点击直达经典界面；
4. **安全显存调度**：自动启用 `--reserve-vram 4.0` 防爆显存。

```python
%cd /content/ComfyUI
import os, time, shutil, subprocess, threading, torch
from google.colab.output import eval_js

# 1. GPU 呼吸保活守护（后台静默运行）
def gpu_breathe(seconds=120):
    while True:
        try:
            x = torch.randn(256, 256, device="cuda")
            _ = (x @ x).sum()
            torch.cuda.synchronize()
            del x
        except Exception:
            pass
        time.sleep(seconds)

threading.Thread(target=gpu_breathe, daemon=True).start()
print("⚡ GPU 呼吸守护线程已开启")

# 2. 清理旧进程与端口占用
!fuser -k 8188/tcp > /dev/null 2>&1
!killall cloudflared > /dev/null 2>&1
time.sleep(2)

# 3. 启动 Cloudflare 命名隧道 (skyai.help)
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

# 4. 打印 Cloudflare + Colab 原生双访问地址
print("=" * 65)
print("🌐 Cloudflare 访问地址:", "https://skyai.help/?frontend=classic" if ok else "还没连上 (隧道注册中...)")
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("🚀 Colab 原生直连地址:", colab_url)
    print("🚀 Colab 原生直连 (经典前端):", colab_url + "?frontend=classic")
except Exception as e:
    print("   原生直连获取失败:", e)
print("=" * 65)

# 5. 启动 ComfyUI
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 --enable-cors-header 2>&1 | tee /content/comfy.log
```

---

## 4. 浏览器防断（可选）

如需离开页面防止浏览器闲置，在 Colab 笔记本页面按下 `F12` ➜ 切换到 `Console` ➜ 粘贴运行：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

---

## 5. 工作流加载与模型配对指南

启动进入 ComfyUI 页面后：

1. **打开官方预设工作流**：
   - 点击顶部菜单 **Workflow (工作流) ➜ Open (打开)**；
   - 选择 **`moss_edit_single_reference.json`**（单图编辑，推荐起点）或 **`moss_edit_multi_reference.json`**（多图编辑）。

2. **核对四类模型槽位**：
   | 节点 | 填入的模型文件名 | 注意事项 |
   | :--- | :--- | :--- |
   | **Load Diffusion Model** | `moss_image_sft_int8_convrot.safetensors` | 优先使用 SFT 版底模 |
   | **Load CLIP** | `qwen3.5_9b_int8_convrot.safetensors` | **type 必须选择 `moss_image`**（T4 显存紧张时 device 可选 `cpu`） |
   | **Load VAE** | `flux2-vae.safetensors` | 对应的 FLUX.2 VAE |
   | **Load Model Patch** | `moss_image_edit.safetensors` | 来自 `chinoll/Moss-Image-Edit` 的补丁 |

3. **推荐参数（官方起点设置）**：
   - **参考长边上限 (`reference_max_edge`)**：`512`（默认，保持比例缩放到 16 的倍数）
   - **输出分辨率**：约 `1MP`（1024×1024，或显存不足时降为 `0.25MP`）
   - **采样步数 (Steps)**：`30` 步
   - **CFG**：`4.0`
   - **采样器 / 调度器**：`euler` / `normal`
   - **补丁强度 (`strength`)**：`1.0`
   - **SLG 跳过层引导**：`single_layers=22`，`double_layers` 留空

---

## 6. 快捷查看日志与排错

```python
# 实时跟随出图进度日志（按停止键退出）
!tail -f /content/comfy.log

# 快速检索报错或执行成功信息
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```
