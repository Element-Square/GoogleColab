# 三合一 AI 生图与改图全功能部署指南（Qwen-Image-2.1 + MiniMax-H3-Image + MOSS-Image-Edit）

本指南将以下 **三大图像生成与指令编辑模型** 整合进同一个 ComfyUI 实例，一次部署即可在画布里自由切换调用，无需重启换环境：
1. **Qwen-Image-2.1**：精准文生图、多图编辑、BFS 高保真换脸（`bfs_head`）与换姿/换装（`bfs_body_swap`）。
2. **MiniMax-H3-Image（33.1B DiT）**：6 步极速超高清文生图（原生最高 4096×4096）及 `<Picture 1>` / `<Picture 2>` 多参考角色一致编辑。
3. **MOSS-Image-Edit**：基于 `MOSS-Image-SFT` 底座 + `chinoll/Moss-Image-Edit` 编辑补丁，支持单图及最多 4 图参考的换装、换色、换光影与风格迁移。

---

## 硬件与磁盘规划

- **推荐 GPU**：Google Colab **A100 (40GB / 80GB)** 或 **L4 (24GB)**（三套模型均默认使用 **INT8 / NVFP4** 量化权重，24GB~80GB 显存均可流畅切换运行）。
- **磁盘与自适应内存盘**：
  - 三套默认全装合计约 **78 GB**。
  - **A100 80GB（约 112GB 盘 + 176.9GB 内存）**：自动挂载 **80GB RAMDisk**，将三套共 ~34GB 的编码器全部存入内存盘，物理磁盘仅占约 **44 GB**，彻底防爆盘且编码秒加载；
  - **A100 40GB / L4（约 235GB 大硬盘 + 53~83GB 内存）**：自动跳过 RAMDisk 直写大硬盘，保留全部系统内存给 ComfyUI 切换模型卸载缓冲，杜绝 RAM OOM。

---

## 1. 克隆 ComfyUI 与三合一必备插件

安装最新 ComfyUI（原生支持 Qwen 2.1、MiniMax-H3-Image 与 MOSS-Image + Qwen3.5 TE），以及全套控制/缩放节点和 `ComfyUI-Moss-Image-Edit` 官方示例工作流。

```python
%cd /content
import os, shutil, subprocess

os.environ["HF_TOKEN"] = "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"

if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer
!pip install -q sageattention==1.0.6 || true

# 节点仓库列表（基础控制 + 逻辑缩放 + MOSS-Image-Edit）
nodes = [
    ("ComfyUI-Manager", "https://github.com/ltdrdata/ComfyUI-Manager.git", False),
    ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy.git", False),
    ("ComfyUI-Easy-Use", "https://github.com/yolain/ComfyUI-Easy-Use.git", True),
    ("ComfyUI_essentials", "https://github.com/cubiq/ComfyUI_essentials.git", True),
    ("ComfyUI-KJNodes", "https://github.com/kijai/ComfyUI-KJNodes.git", True),
    ("ComfyUI-Moss-Image-Edit", "https://github.com/Chenkin-x/ComfyUI-Moss-Image-Edit.git", False),
]

for folder, url, has_req in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}
    if has_req and os.path.exists(f"{target_path}/requirements.txt"):
        !pip install -q -r {target_path}/requirements.txt "pillow<13.0"

# 自动复制 MOSS-Image-Edit 官方示例工作流到 ComfyUI 工作流菜单
wf_src = "/content/ComfyUI/custom_nodes/ComfyUI-Moss-Image-Edit/workflows"
wf_dst = "/content/ComfyUI/user/default/workflows"
os.makedirs(wf_dst, exist_ok=True)
if os.path.exists(wf_src):
    for f in os.listdir(wf_src):
        if f.endswith(".json") and not f.endswith(".api.json"):
            shutil.copy2(os.path.join(wf_src, f), os.path.join(wf_dst, f))

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ ComfyUI 与三大生图/改图插件环境全部就绪！")
```

---

## 2. 挂载自适应内存盘与下载三大模型权重

支持按需开关：默认同时下载 **Qwen-Image-2.1 (INT8)** + **MiniMax-H3-Image (INT8 + 32B NVFP4)** + **MOSS-Image-Edit (SFT INT8 + 9B)**，并内置 `curl` 断点续传兜底（绕过 HuggingFace Xet 429 限流）。

```python
import os, shutil, subprocess, psutil, time
os.environ["HF_TOKEN"] = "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"
os.environ["HF_HUB_DISABLE_XET"] = "1"
os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
from huggingface_hub import hf_hub_download, list_repo_files

COMFY = "/content/ComfyUI"
RAMDISK_DIR = "/mnt/ramdisk"
SAFE_DISK_FREE_GB = 22.0

# 1. 智能内存盘判断：仅当本地盘较小 (<150GB) 且系统内存极大 (>120GB，如 A100 80G) 时启用 RAMDisk；
#    若为 L4 / A100-40G (235GB 大硬盘 + 53~83GB 内存)，直写本地盘以保留全部系统内存防 OOM！
total_ram_gb = psutil.virtual_memory().total / (1024**3)
total_disk_gb = shutil.disk_usage("/content").total / (1024**3)
has_high_ram = (total_disk_gb < 150.0) and (total_ram_gb > 120.0)
ramdisk_gb = int(min(96, max(45, total_ram_gb * 0.55)))

if has_high_ram and not os.path.ismount(RAMDISK_DIR):
    os.makedirs(RAMDISK_DIR, exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", f"size={ramdisk_gb}G", "tmpfs", RAMDISK_DIR], check=False)
    print(f"🚀 已挂载 {ramdisk_gb}G RAMDisk (内存 {total_ram_gb:.1f} GB / 磁盘 {total_disk_gb:.1f} GB)")
else:
    print(f"💾 本地盘充裕 ({total_disk_gb:.1f} GB) 或内存为 {total_ram_gb:.1f} GB，直写本地盘防 RAM OOM")

# 2. 模型目录初始化
MODEL_CATS = ("diffusion_models", "text_encoders", "vae", "loras", "model_patches")
for folder in MODEL_CATS:
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)
    if has_high_ram:
        os.makedirs(os.path.join(RAMDISK_DIR, "models", folder), exist_ok=True)

def _clear_hf_tmp(local_dir: str = ""):
    for p in (
        os.path.expanduser("~/.cache/huggingface/hub"),
        os.path.expanduser("~/.cache/huggingface/xet"),
        os.path.join(local_dir, ".cache") if local_dir else "",
    ):
        if p and os.path.exists(p):
            shutil.rmtree(p, ignore_errors=True)

def _robust_hf_download(repo_id: str, hf_filename: str, local_dir: str, final_dest: str) -> str:
    for attempt in range(3):
        try:
            path = hf_hub_download(repo_id=repo_id, filename=hf_filename, local_dir=local_dir)
            if os.path.abspath(path) != os.path.abspath(final_dest):
                os.makedirs(os.path.dirname(final_dest), exist_ok=True)
                shutil.move(path, final_dest)
            return final_dest
        except Exception as e:
            print(f"⚠️ 下载波动 ({e})，重试 {attempt + 1}/3...")
            time.sleep(3 * (attempt + 1))

    # 终极兜底：curl 断点续传直链下载
    os.makedirs(os.path.dirname(final_dest), exist_ok=True)
    url = f"https://huggingface.co/{repo_id}/resolve/main/{hf_filename}"
    cmd = ["curl", "-L", "-C", "-", "--retry", "5", "--retry-delay", "5", "-o", final_dest]
    hf_tok = os.environ.get("HF_TOKEN", "")
    if hf_tok:
        cmd += ["-H", f"Authorization: Bearer {hf_tok}"]
    cmd.append(url)
    subprocess.run(cmd, check=True)
    return final_dest

# 3. 智能双存盘动态分配下载函数（双向余量检测）
def smart_download(repo_id: str, hf_filename: str, local_category: str = "", target_name: str = "", force_ram: bool = False) -> str:
    base_name = target_name if target_name else os.path.basename(hf_filename)
    if local_category:
        rel_path = f"{local_category}/{base_name}"
        download_sub = local_category
    else:
        sub = os.path.dirname(hf_filename)
        rel_path = f"{sub}/{base_name}" if sub else base_name
        download_sub = sub

    comfy_target = os.path.join(COMFY, "models", rel_path)
    ram_target = os.path.join(RAMDISK_DIR, "models", rel_path)

    if os.path.exists(comfy_target) and os.path.getsize(comfy_target) > 10_000_000:
        return comfy_target
    if has_high_ram and os.path.exists(ram_target) and os.path.getsize(ram_target) > 10_000_000:
        os.makedirs(os.path.dirname(comfy_target), exist_ok=True)
        if os.path.islink(comfy_target) or os.path.exists(comfy_target):
            os.remove(comfy_target)
        os.symlink(ram_target, comfy_target)
        return comfy_target

    free_disk_gb = shutil.disk_usage("/content").free / (1024**3)
    free_ram_gb = shutil.disk_usage(RAMDISK_DIR).free / (1024**3) if has_high_ram and os.path.ismount(RAMDISK_DIR) else 0.0

    want_ram = has_high_ram and (force_ram or (free_disk_gb < SAFE_DISK_FREE_GB) or ("text_encoders" in rel_path))
    use_ramdisk = want_ram and (free_ram_gb >= 20.0 or free_ram_gb >= free_disk_gb)

    if use_ramdisk:
        target_dir = os.path.join(RAMDISK_DIR, "models", download_sub) if download_sub else os.path.join(RAMDISK_DIR, "models")
        path = _robust_hf_download(repo_id, hf_filename, target_dir, ram_target)
        os.makedirs(os.path.dirname(comfy_target), exist_ok=True)
        if os.path.islink(comfy_target) or os.path.exists(comfy_target):
            try:
                os.remove(comfy_target)
            except Exception:
                pass
        os.symlink(path, comfy_target)
        _clear_hf_tmp(target_dir)
    else:
        target_dir = os.path.join(COMFY, "models", download_sub) if download_sub else os.path.join(COMFY, "models")
        _robust_hf_download(repo_id, hf_filename, target_dir, comfy_target)
        _clear_hf_tmp(target_dir)

    return comfy_target

# ==============================================================================
# 按需开关配置（默认三套全部启用）
# ==============================================================================
ENABLE_QWEN_IMAGE_21    = True   # [模型 1] Qwen-Image-2.1 生图/编辑 + BFS 换脸换装 LoRA
QWEN21_FULL_BF16        = False  #   False = INT8 轻量极速版 (~19GB，推荐)；True = 满血 BF16 版 (~32GB，仅A100推荐)
ENABLE_MINIMAX_H3_IMAGE = True   # [模型 2] MiniMax-H3-Image 33.1B 超高清文生图 & 多参考编辑
USE_ULTRA_HERETIC_32B   = False  #   False = 官方 32B NVFP4 (~15.7GB，稳)；True = 无限制 Ultra-Heretic 32B INT8 (~26.4GB)
ENABLE_MOSS_IMAGE_EDIT  = True   # [模型 3] MOSS-Image-Edit SFT + Qwen3.5-9B + Edit 补丁
# ==============================================================================

# ---------- 模型 1：Qwen-Image-2.1 ----------
if ENABLE_QWEN_IMAGE_21:
    print("📦 [1/3] 正在准备 Qwen-Image-2.1...")
    if QWEN21_FULL_BF16:
        smart_download("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_bf16.safetensors")
        smart_download("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_bf16.safetensors", force_ram=True)
    else:
        smart_download("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors")
        smart_download("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_int8_convrot.safetensors", force_ram=True)
    smart_download("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors")
    for name in ("bfs_head_v1.1_qwen_2.1.safetensors", "bfs_body_swap_v1.0_qwen_2.1.safetensors"):
        smart_download("Alissonerdx/BFS-Best-Face-Swap", name, local_category="loras")

# ---------- 模型 2：MiniMax-H3-Image ----------
if ENABLE_MINIMAX_H3_IMAGE:
    print("📦 [2/3] 正在准备 MiniMax-H3-Image...")
    smart_download("Comfy-Org/MiniMax-H3-Image", "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors")
    smart_download("Comfy-Org/MiniMax-H3-Image", "vae/minimax_h3_image_vae_fp16.safetensors")

    enc_dir = os.path.join(COMFY, "models/text_encoders")
    if USE_ULTRA_HERETIC_32B:
        heretic_repo = "ethanfel/Qwen3-VL-32B-Ultra-Heretic-H3-ComfyUI-INT8-ConvRot"
        heretic_file = "qwen3vl_32b_h3_ultra_uncensored_heretic_int8_convrot.safetensors"
        try:
            repo_files = list_repo_files(heretic_repo)
            if heretic_file not in repo_files:
                cands = [f for f in repo_files if f.endswith(".safetensors") and "int8" in f.lower() and "tail" not in f.lower()]
                if cands:
                    heretic_file = cands[0]
            enc_path = smart_download(heretic_repo, heretic_file, local_category="text_encoders", force_ram=True)
        except Exception as e:
            print("⚠️ Ultra-Heretic INT8 获取失败，回退官方 NVFP4:", e)
            enc_path = smart_download("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", force_ram=True)
    else:
        enc_path = smart_download("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", force_ram=True)

    for alias_name in (
        "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors",
        "qwen3vl_32b_h3_ultra_uncensored_heretic_int8_convrot.safetensors",
    ):
        alias_path = os.path.join(enc_dir, alias_name)
        if os.path.exists(enc_path) and os.path.abspath(enc_path) != os.path.abspath(alias_path) and not os.path.exists(alias_path):
            os.symlink(enc_path, alias_path)

# ---------- 模型 3：MOSS-Image-Edit ----------
if ENABLE_MOSS_IMAGE_EDIT:
    print("📦 [3/3] 正在准备 MOSS-Image-Edit...")
    smart_download("Comfy-Org/MOSS-Image", "diffusion_models/moss_image_sft_int8_convrot.safetensors", local_category="diffusion_models")
    smart_download("Comfy-Org/MOSS-Image", "text_encoders/qwen3.5_9b_int8_convrot.safetensors", local_category="text_encoders", force_ram=True)
    smart_download("Comfy-Org/MOSS-Image", "vae/flux2-vae.safetensors", local_category="vae")
    smart_download("chinoll/Moss-Image-Edit", "adapter_model.safetensors", local_category="model_patches", target_name="moss_image_edit.safetensors")

    # 兼容软链接
    patch_dir = os.path.join(COMFY, "models/model_patches")
    src_p = os.path.join(patch_dir, "moss_image_edit.safetensors")
    dst_p = os.path.join(patch_dir, "adapter_model.safetensors")
    if os.path.exists(src_p) and not os.path.exists(dst_p):
        os.symlink(src_p, dst_p)

    lora_p = os.path.join(COMFY, "models/loras/moss_image_edit.safetensors")
    if os.path.exists(src_p) and not os.path.exists(lora_p):
        os.symlink(src_p, lora_p)

    moss_sub = os.path.join(COMFY, "models/diffusion_models/moss")
    os.makedirs(moss_sub, exist_ok=True)
    src_sft = os.path.join(COMFY, "models/diffusion_models/moss_image_sft_int8_convrot.safetensors")
    dst_sft = os.path.join(moss_sub, "moss_image_sft_int8_convrot.safetensors")
    if os.path.exists(src_sft) and not os.path.exists(dst_sft):
        os.symlink(src_sft, dst_sft)

_clear_hf_tmp()
os.system("df -h / /mnt/ramdisk" if has_high_ram else "df -h /")
os.system("free -h")
print("✅ 三合一 AI 生图与编辑全部模型权重准备就绪！")
```

---

## 3. 一键启动（SageAttention 加速 + 智能防爆显存 + 双通道访问）

集成 GPU 呼吸防回收、Colab 原生直连，并按需拉起 Cloudflare（`skyai.help`）或 Localtunnel 公网通道；采用 ComfyUI 智能卸载调度 + `--reserve-vram 4.0`，在三大模型之间连续切换生图时自动清理旧显存，彻底防 OOM。

```python
%cd /content/ComfyUI
from google.colab.output import eval_js
import shutil, time, subprocess, os, threading, urllib.request, importlib.util

# ---------- 1. 按需选择公网穿透方式（True = Cloudflare skyai.help 直连；False = 免注册 Colab + Localtunnel）----------
USE_CLOUDFLARE = True

# ---------- 2. 自动检测 SageAttention（Ampere/L4/A100 加速）----------
if importlib.util.find_spec("sageattention") is None:
    subprocess.run(["pip", "install", "-q", "sageattention==1.0.6"], check=False)

USE_SAGE_ATTN = False
try:
    import sageattention, torch
    if torch.cuda.is_available() and torch.cuda.get_device_capability(0)[0] >= 8:
        USE_SAGE_ATTN = True
        print("⚡ SageAttention 已就绪（L4 / A100 采样加速已启用）")
except Exception as e:
    print("⚠️ SageAttention 未启用，自动回退 PyTorch SDPA:", e)

# ---------- 3. GPU 空闲回收防护（后台静默运行）----------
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

# ---------- 4. 清理旧进程与端口占用 ----------
!fuser -k 8188/tcp > /dev/null 2>&1
!killall cloudflared > /dev/null 2>&1
time.sleep(1)

print("=" * 65)
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("🚀【首选·Colab 原生直连】点击直接打开（无需密码）：")
    print("   " + colab_url + "?frontend=classic")
except Exception as e:
    print("   Colab 原生直连获取失败:", e)

if USE_CLOUDFLARE:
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
    for _ in range(30):
        time.sleep(1)
        if os.path.exists("/content/cloudflared.log") and "Registered tunnel connection" in open("/content/cloudflared.log").read():
            ok = True
            break
    print("\n🌐【Cloudflare 隧道】:", "https://skyai.help/?frontend=classic" if ok else "注册中，请先使用上方原生直连")
else:
    subprocess.Popen(
        ["npx", "-y", "localtunnel", "--port", "8188"],
        stdout=open("/content/localtunnel.log", "w"),
        stderr=subprocess.STDOUT,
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
    if tunnel_url:
        print("\n🌐【备用·Localtunnel 直连】若原生打不开可访问：")
        print("   " + tunnel_url + "/?frontend=classic")
        print("   * 访问密码 (Tunnel Password):", public_ip)
print("=" * 65)

# ---------- 5. 启动 ComfyUI（预留 4GB 显存缓冲，防三模型切换 OOM）----------
attn_flag = "--use-sage-attention" if USE_SAGE_ATTN else ""
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 {attn_flag} --enable-cors-header 2>&1 | tee /content/comfy.log
```

---

## 4. 三大模型节点配对与参数速查表

在同一个 ComfyUI 画布中切换三大生图/编辑模型时，**务必保证 UNET / CLIP 类型 / VAE 三件套一一对应，切勿混搭**：

| 模型体系 | `UNET / Diffusion` | `CLIP / Text Encoder`（⚠️注意 `type`） | `VAE` | LoRA / Patch（可选） | 推荐参数 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Qwen-Image-2.1** | `qwen_image_2.1_int8_convrot.safetensors`<br>*(若开 BF16 选 `_bf16`)* | `qwen3vl_8b_int8_convrot.safetensors`<br>(`type` = `qwen_image`) | `qwen_image_2.1_vae_bf16.safetensors` | `bfs_head_v1.1_qwen_2.1.safetensors`<br>`bfs_body_swap_v1.0_qwen_2.1.safetensors` | `CFG = 1.0`<br>`Steps = 16 ~ 30`<br>`euler` / `simple` |
| **MiniMax-H3-Image** | `minimax_h3_image_pruned_int8_convrot.safetensors` | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>(⚠️ **`type` 必须选 `minimax`**) | `minimax_h3_image_vae_fp16.safetensors` | 无（支持 `<Picture 1>` `<Picture 2>` 多参考语法） | `CFG = 1.0`<br>`Steps = 6`<br>`euler` / `simple`<br>最高 `4096×4096` |
| **MOSS-Image-Edit** | `moss_image_sft_int8_convrot.safetensors` | `qwen3.5_9b_int8_convrot.safetensors`<br>(⚠️ **`type` 必须选 `moss_image`**) | `flux2-vae.safetensors` | `Load Model Patch`：`moss_image_edit.safetensors`<br>(`strength = 1.0`) | `CFG = 4.0`<br>`Steps = 30`<br>`euler` / `normal`<br>SLG `single_layers=22` |

> **搭配工作流**：
> - `MiniMax-H3-Image` 可直接拖入本地现成的 [image_minimax_h3_image_edit.json](file:///d:/Code_Data/Google%20Colab/Ai%20%E7%94%9F%E5%9B%BE%20%E8%A7%86%E9%A2%91/image_minimax_h3_image_edit.json)；
> - `MOSS-Image-Edit` 可拖入本地 [image_moss_image_edit.json](file:///d:/Code_Data/Google%20Colab/Ai%20%E7%94%9F%E5%9B%BE%20%E8%A7%86%E9%A2%91/image_moss_image_edit.json) 或直接在 ComfyUI 顶部菜单 `Workflow -> Open` 打开内置 `moss_edit_single_reference.json` / `moss_edit_multi_reference.json`；
> - `Qwen-Image-2.1` 可拖入本地 [comfy 使用 qwen_2.1 .json](file:///d:/Code_Data/Google%20Colab/%E6%95%99%E7%A8%8B%E6%96%87%E4%BB%B6/comfy%20ui%20%E6%B5%8B%E8%AF%95%E5%B7%A5%E4%BD%9C%E6%B5%81/comfy%20%E4%BD%BF%E7%94%A8%20qwen_2.1%20.json)。

---

## 5. 排错与状态监控

```python
# 1. 实时查看日志
!tail -f /content/comfy.log

# 2. 检索报错与出图完成记录
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log

# 3. 查看磁盘、内存盘与显存余量
!df -h / /mnt/ramdisk
!free -h
!nvidia-smi
```
