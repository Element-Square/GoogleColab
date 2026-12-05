# Sulphur 3 满血版 + Qwen-Image-2.1 满血版 Colab 一键部署指南（A100 80GB 旗舰版）

专为 **A100-SXM4-80GB** 设计。集成 **Sulphur 3 满血 BF16 无限制视频底模（`s3.safetensors`，40.2GB）**、**`s3_corrector.safetensors` 修正器与官方节点**、**Ultra-Heretic 32B 去限制文本/视觉编码器**，以及 **Qwen-Image-2.1 满血 BF16 静态生图/改图体系（`qwen_image_2.1_bf16` + `qwen3vl_8b_bf16`）**。外网沿用 Cloudflare 命名隧道 `skyai.help`。

Colab A100 拥有 **176.9GB 系统内存**，本地物理磁盘仅约 112GB。满血 Sulphur 3 + 满血 Qwen-Image-2.1 + 两个满血文本编码器总计约 **110GB+**，直接落盘必爆盘。本脚本已升级为 **100GB 动态 RAMDisk 双存盘调度**：
- `text_encoders`（约 42GB：`Ultra-Heretic 32B` + `Qwen3VL 8B BF16`）优先写入 `/mnt/ramdisk` 内存盘，加载速度极快且零占本地盘；
- 物理盘设定 **25GB 安全红线**，下载大底模时若本地盘余量不足 25GB，自动溢出存入内存盘并建立透明软链接，ComfyUI 无感识别，彻底杜绝爆盘。

## 1. 克隆 ComfyUI、节点与 Sulphur 3 官方扩展

```python
%cd /content
import os, shutil, zipfile, subprocess
os.environ["HF_TOKEN"] = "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"
from huggingface_hub import hf_hub_download

# 如果 ComfyUI 根目录不存在才克隆，保留已有模型，防止重复下载
if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer
!pip install -q sageattention==1.0.6 || true

# 节点仓库列表（基础管理 -> 逻辑控制 -> 视频管线 -> H3专有）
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
    ("h3-relay", "https://github.com/akatz-ai/h3-relay.git", False),
]

for folder, url, has_req in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}
    if has_req and os.path.exists(f"{target_path}/requirements.txt"):
        !pip install -q -r {target_path}/requirements.txt "pillow<13.0"

# 自动下载并安装 Sulphur 3 官方 S3_ComfyUI.zip（含 Apply H3 Corrector 节点与示例工作流）
s3_node_dir = "/content/ComfyUI/custom_nodes/S3_ComfyUI"
wf_dir = "/content/ComfyUI/user/default/workflows"
os.makedirs(wf_dir, exist_ok=True)
if not os.path.exists(s3_node_dir):
    try:
        zip_path = hf_hub_download(repo_id="SulphurAI/Sulphur-3", filename="S3_ComfyUI.zip", local_dir="/content/s3_tmp")
        extract_dir = "/content/s3_tmp/extracted"
        shutil.rmtree(extract_dir, ignore_errors=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)

        # 提取工作流 JSON 到 ComfyUI 工作流目录
        for root, _, fnames in os.walk(extract_dir):
            for fn in fnames:
                if fn.endswith(".json"):
                    shutil.copy2(os.path.join(root, fn), os.path.join(wf_dir, fn))

        # 定位包含 __init__.py 的自定义节点目录并安装到 custom_nodes/S3_ComfyUI
        node_src = None
        for root, _, fnames in os.walk(extract_dir):
            if "__init__.py" in fnames:
                node_src = root
                break
        if node_src is None:
            for root, _, fnames in os.walk(extract_dir):
                if any(f.endswith(".py") for f in fnames):
                    node_src = root
                    break
        if node_src:
            shutil.copytree(node_src, s3_node_dir, dirs_exist_ok=True)
            req_file = os.path.join(s3_node_dir, "requirements.txt")
            if os.path.exists(req_file):
                !pip install -q -r {req_file} "pillow<13.0"
            print("✅ S3_ComfyUI 节点与工作流安装完成:", s3_node_dir)
        shutil.rmtree("/content/s3_tmp", ignore_errors=True)
    except Exception as e:
        print("⚠️ S3_ComfyUI.zip 安装跳过（不影响主模型运行）:", e)

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ 全部节点环境已就绪")
```

## 2. 挂载 100G 内存盘与下载满血权重（Sulphur 3 + Qwen-Image-2.1）

这是 Python 单元格，不是 `%%bash`。中断后重跑同一格会自动断点续传，已存在且大于 10MB 的文件会自动跳过。

```python
import os, shutil, subprocess, psutil
os.environ["HF_TOKEN"] = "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"
os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
from huggingface_hub import hf_hub_download, list_repo_files
COMFY = "/content/ComfyUI"
RAMDISK_DIR = "/mnt/ramdisk"
SAFE_DISK_FREE_GB = 25.0  # 本地磁盘保留至少 25GB 给系统与渲染缓存，低于此值自动溢出进内存盘

# 1. 智能内存盘判断：仅当本地盘较小 (<150GB) 且系统内存极大 (>120GB，如 A100 80G) 时启用 RAMDisk；
# 若本地盘 >=150GB（如 A100 40G 的 235GB 大硬盘 + 83.5GB 内存），直接走本地盘，把全部系统内存留给满血底模防 RAM OOM！
total_ram_gb = psutil.virtual_memory().total / (1024**3)
total_disk_gb = shutil.disk_usage("/content").total / (1024**3)
has_high_ram = (total_disk_gb < 150.0) and (total_ram_gb > 120.0)
ramdisk_gb = int(min(100, max(45, total_ram_gb * 0.65)))
ramdisk_size = f"{ramdisk_gb}G"

if has_high_ram and not os.path.ismount(RAMDISK_DIR):
    os.makedirs(RAMDISK_DIR, exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", f"size={ramdisk_size}", "tmpfs", RAMDISK_DIR], check=False)
    print(f"🚀 已挂载 {ramdisk_size} RAMDisk (系统内存 {total_ram_gb:.1f} GB / 磁盘 {total_disk_gb:.1f} GB)")
else:
    print(f"💾 本地盘充裕 ({total_disk_gb:.1f} GB) 或内存为 {total_ram_gb:.1f} GB，直写本地盘以保留全部系统内存防 OOM")

# 2. 模型目录初始化（包含 Sulphur 3 专用的 h3_correctors）
MODEL_CATS = (
    "loras", "vae", "text_encoders", "diffusion_models",
    "latent_upscale_models", "checkpoints", "h3_correctors",
)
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

# 3. 智能双存盘动态分配下载函数（双向检测剩余空间，杜绝任一盘爆满）
def smart_download(repo_id: str, hf_filename: str, local_category: str = "", force_ram: bool = False) -> str:
    if local_category and not hf_filename.startswith(local_category + "/"):
        rel_path = f"{local_category}/{hf_filename}"
        download_sub = local_category
    else:
        rel_path = hf_filename
        download_sub = ""

    comfy_target = os.path.join(COMFY, "models", rel_path)
    ram_target = os.path.join(RAMDISK_DIR, "models", rel_path)

    # 若已存在有效实体文件或有效软链，直接跳过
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
    # 双向余量保护：优先走内存盘时，若内存盘余量不足 22GB 且本地盘更宽裕，则自动回落到本地盘
    use_ramdisk = want_ram and (free_ram_gb >= 22.0 or free_ram_gb >= free_disk_gb)

    if use_ramdisk:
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
        _clear_hf_tmp(target_dir)
    else:
        target_dir = os.path.join(COMFY, "models", download_sub) if download_sub else os.path.join(COMFY, "models")
        os.makedirs(os.path.dirname(comfy_target), exist_ok=True)
        hf_hub_download(repo_id=repo_id, filename=hf_filename, local_dir=target_dir)
        _clear_hf_tmp(target_dir)

    return comfy_target

# ==============================================================================
# 按需安装配置（默认开启：A100 满血版；若只分到 L4 22.5G，将 L4_LOW_VRAM_MODE 改为 True 即可秒适配）
# ==============================================================================
L4_LOW_VRAM_MODE      = False  # [显卡适配] True = L4/24G 低显存省算力模式 (自动切 10Eros INT8 + NVFP4 + Qwen INT8)
ENABLE_SULPHUR3_FULL  = True   # [模块 1] Sulphur 3 满血底模 s3.safetensors (40.2GB) + H3 VAE + Turbo/写实 LoRA + 3D放大器
ENABLE_S3_CORRECTOR   = True   # [模块 2] Sulphur 3 官方画面修正器 s3_corrector.safetensors (8.0GB)
USE_ULTRA_HERETIC_32B = True   # [编码器] True = 无限制 Ultra-Heretic 32B INT8 (26.4GB，推荐)；False = 官方 NVFP4 (15.7GB)
ENABLE_QWEN_FULL_BF16 = True   # [模块 3] Qwen-Image-2.1 满血 BF16 生图/改图 (14.2GB底模 + 17.5GB 8B编码器 + VAE + BFS换脸)
ENABLE_CHARACTER_SWAP = False  # [可选 4] 视频人物替换扩展 (Ref2VA INT8 + SAM 3.1 + Character Swap LoRA，需要时改 True)
ENABLE_S3_REF2VA      = False  # [可选 5] Sulphur 3 Ref2VA 满血融合版 s3_ref2va.safetensors (原 Ref2VA-hybrid BF16，约40.2GB)
ENABLE_10EROS_MAX     = False  # [可选 6] 社区 10Eros-Max Hybrid (内置8步Turbo+支持Ref2VA多图/换脸，INT8 HQ 22.9GB)
# ==============================================================================

if L4_LOW_VRAM_MODE:
    print("⚡ 已开启 L4/24G 低显存省算力模式：自动切换为 10Eros-Max INT8 + 32B NVFP4 + Qwen 2.1 INT8")
    ENABLE_SULPHUR3_FULL  = False
    ENABLE_S3_CORRECTOR   = False
    USE_ULTRA_HERETIC_32B = False
    ENABLE_QWEN_FULL_BF16 = False
    ENABLE_10EROS_MAX     = True
    # 补齐 L4 所需的轻量核心组件（VAE / LoRA / NVFP4 / Qwen INT8）
    for repo_id, fn in [
        ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
        ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
        ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
        ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"),
        ("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_int8_convrot.safetensors"),
        ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"),
        ("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors"),
    ]:
        smart_download(repo_id, fn)
    smart_download("fal/MiniMax-H3-Realism-People-LoRA", "h3-realism-people-t2v-i2v-r2v.safetensors", local_category="loras")
    for name in ("bfs_head_v1.1_qwen_2.1.safetensors", "bfs_body_swap_v1.0_qwen_2.1.safetensors"):
        smart_download("Alissonerdx/BFS-Best-Face-Swap", name, local_category="loras")

# 4. [模块 1] Sulphur 3 满血版核心权重
if ENABLE_SULPHUR3_FULL:
    # 满血主底模（已合并 RL LoRA，BF16，约 40.2 GB）
    smart_download("SulphurAI/Sulphur-3", "s3.safetensors", local_category="diffusion_models")

    # H3 原生 Video VAE & Audio VAE + Turbo 加速 LoRA
    for repo_id, fn in [
        ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
        ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
        ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"),
        ("Comfy-Org/MiniMax-H3", "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"),
    ]:
        smart_download(repo_id, fn)

    # 32B 文本/视觉编码器（严格筛选 INT8-ConvRot 26.4GB 版本，走直链绕过 Xet 429 限流）
    enc_dir = os.path.join(COMFY, "models", "text_encoders")
    if USE_ULTRA_HERETIC_32B:
        heretic_repo = "ethanfel/Qwen3-VL-32B-Ultra-Heretic-H3-ComfyUI-INT8-ConvRot"
        heretic_file = "qwen3vl_32b_h3_ultra_uncensored_heretic_int8_convrot.safetensors"
        try:
            repo_files = list_repo_files(heretic_repo)
            if heretic_file not in repo_files:
                cands = [f for f in repo_files if f.endswith(".safetensors") and "int8" in f.lower() and "tail" not in f.lower()]
                if cands:
                    heretic_file = cands[0]
            print(f"📦 选中 32B Ultra-Heretic INT8 编码器: {heretic_file}")

            # 确定落盘路径（内存盘或本地盘）
            free_disk_gb = shutil.disk_usage("/content").free / (1024**3)
            free_ram_gb = shutil.disk_usage(RAMDISK_DIR).free / (1024**3) if has_high_ram and os.path.ismount(RAMDISK_DIR) else 0.0
            use_ram = has_high_ram and (free_ram_gb >= 30.0 or free_ram_gb >= free_disk_gb)
            real_enc_dir = os.path.join(RAMDISK_DIR, "models", "text_encoders") if use_ram else enc_dir
            os.makedirs(real_enc_dir, exist_ok=True)
            real_enc_path = os.path.join(real_enc_dir, os.path.basename(heretic_file))
            comfy_enc_path = os.path.join(enc_dir, os.path.basename(heretic_file))

            # 用 curl 断点续传直链下载（绕过 Xet 并发块 429 限流）
            if not (os.path.exists(real_enc_path) and os.path.getsize(real_enc_path) > 20_000_000_000):
                dl_url = f"https://huggingface.co/{heretic_repo}/resolve/main/{heretic_file}"
                hf_tok = os.environ.get("HF_TOKEN", "")
                cmd = ["curl", "-L", "-C", "-", "--retry", "5", "--retry-delay", "5", "-o", real_enc_path]
                if hf_tok:
                    cmd += ["-H", f"Authorization: Bearer {hf_tok}"]
                cmd.append(dl_url)
                res = subprocess.run(cmd)
                if res.returncode != 0 or not os.path.exists(real_enc_path) or os.path.getsize(real_enc_path) < 20_000_000_000:
                    raise RuntimeError(f"curl 下载未完成 (code={res.returncode})")

            if use_ram:
                if os.path.islink(comfy_enc_path) or os.path.exists(comfy_enc_path):
                    os.remove(comfy_enc_path)
                os.symlink(real_enc_path, comfy_enc_path)
            enc_path = comfy_enc_path
        except Exception as e:
            print("⚠️ Ultra-Heretic INT8 下载失败，自动回退官方 NVFP4:", e)
            enc_path = smart_download("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", force_ram=True)
    else:
        enc_path = smart_download("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", force_ram=True)

    # 兼容新旧工作流的 32B 编码器软链接别名（仅在目标不存在时创建）
    for alias_name in (
        "qwen3vl_32b_minimax_h3_ultra_uncensored_heretic_int8_convrot.safetensors",
        "qwen3vl_32b_h3_ultra_uncensored_heretic_int8_convrot.safetensors",
        "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors",
        "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    ):
        alias_path = os.path.join(enc_dir, alias_name)
        if os.path.exists(enc_path) and os.path.abspath(enc_path) != os.path.abspath(alias_path) and not os.path.exists(alias_path):
            os.symlink(enc_path, alias_path)

    # 去油 / 写实 LoRA 与 3D Latent 放大器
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

# 5. [模块 2] Sulphur 3 官方修正器（放入 models/h3_correctors/）
if ENABLE_S3_CORRECTOR:
    smart_download("SulphurAI/Sulphur-3", "s3_corrector.safetensors", local_category="h3_correctors")

# 6. [可选 5] Sulphur 3 Ref2VA 满血融合版 (原 Sulphur-3_Ref2VA-hybrid_mid_bf16.safetensors)
if ENABLE_S3_REF2VA:
    smart_download("SulphurAI/Sulphur-3", "s3_ref2va.safetensors", local_category="diffusion_models")

# 6b. [可选 6] 社区 10Eros-Max Hybrid（内置 8 步 Turbo，使用时在工作流面板将 Turbo加速强度 设为 0）
if ENABLE_10EROS_MAX:
    smart_download("TenStrip/10Eros-Max", "10Eros_Max_8stepTurbo_v1.0_hybrid-int8_HQ.safetensors", local_category="diffusion_models")

# 7. [模块 3] Qwen-Image-2.1 满血 BF16 生图/编辑体系
if ENABLE_QWEN_FULL_BF16:
    smart_download("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_bf16.safetensors", force_ram=True)
    smart_download("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_bf16.safetensors")
    smart_download("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors")
    for name in ("bfs_head_v1.1_qwen_2.1.safetensors", "bfs_body_swap_v1.0_qwen_2.1.safetensors"):
        smart_download("Alissonerdx/BFS-Best-Face-Swap", name, local_category="loras")

# 8. [可选 4] 视频人物替换（Character Swap + SAM 3.1）
if ENABLE_CHARACTER_SWAP:
    smart_download("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors")
    smart_download("Comfy-Org/sam3.1", "checkpoints/sam3.1_multiplex_fp16.safetensors")
    for name in ("h3_character_swap_v1.5.safetensors", "h3_character_swap_pro4500_1000.safetensors"):
        smart_download("akatz-ai/MiniMax-H3-Character-Swap-LoRA", name, local_category="loras")

    lora_dir = os.path.join(COMFY, "models", "loras")
    relay_sub = os.path.join(lora_dir, "h3-v2-challenge-eval-20261013")
    os.makedirs(relay_sub, exist_ok=True)
    v15_real = os.path.join(lora_dir, "h3_character_swap_v1.5.safetensors")
    v15_alias = os.path.join(relay_sub, "v2-1000.safetensors")
    if os.path.exists(v15_real) and not os.path.exists(v15_alias):
        os.symlink(v15_real, v15_alias)

# 9. 清理 Hugging Face 临时下载缓存
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
if os.path.exists(hf_cache):
    shutil.rmtree(hf_cache, ignore_errors=True)

# 10. 打印当前存储与内存盘状态
os.system("df -h / /mnt/ramdisk" if has_high_ram else "df -h /")
os.system("free -h")
print("✅ Sulphur 3 满血版 + Qwen-Image-2.1 满血版模型已全部就绪")
```

> 若 Hugging Face 仓库要求登录授权，先在 Colab 左侧钥匙图标（密钥）添加 `HF_TOKEN`，并在本单元格开头加入：
> ```python
> import os
> from google.colab import userdata
> os.environ["HF_TOKEN"] = userdata.get("HF_TOKEN")
> ```

## 3. Cloudflare 隧道配置

沿用已配置好的命名隧道 `colab-comfy`（ID `004ed548-3e9a-43f3-a9f7-ac3c12ba2430`，域名 `skyai.help` → `http://127.0.0.1:8188`，确保 Cloudflare 域名页 → **网络** → **WebSockets** 已开启）。

## 4. 一键启动（A100 智能防爆显存 + 防空闲回收 + 实时日志）

> **防爆显存说明**：满血 `s3.safetensors`（40.2GB）+ `Ultra-Heretic 32B`（24.6GB）+ `s3_corrector`（8GB）+ 采样峰值超过 80GB，因此**去掉 `--highvram`**，改为 ComfyUI 默认智能显存调度 + `--reserve-vram 4.0`（预留 4GB 安全显存缓冲）：编码完自动把 32B 编码器卸回 176.9GB 内存，采样时显存稳定在 55~63GB，且切换 Qwen-Image-2.1 满血 BF16 时自动清显存，彻底防 OOM。

```python
%cd /content/ComfyUI
from google.colab.output import eval_js
import shutil, time, subprocess, os, threading, importlib.util

# 自动检测并按需补装 SageAttention（纯 Triton 加速，A100 80G 视频采样提速 30%~50%）
if importlib.util.find_spec("sageattention") is None:
    print("⚡ 正在安装 SageAttention 1.0.6 (纯 Triton 加速)...")
    subprocess.run(["pip", "install", "-q", "sageattention==1.0.6"], check=False)

USE_SAGE_ATTN = False
try:
    import sageattention, torch
    if torch.cuda.is_available() and torch.cuda.get_device_capability(0)[0] >= 8:
        USE_SAGE_ATTN = True
        print("⚡ SageAttention 已就绪（A100/Ada/Hopper 加速开启）")
except Exception as e:
    print("⚠️ SageAttention 未启用，自动回退 PyTorch SDPA:", e)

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

# 启动 ComfyUI（A100 80G 智能显存调度 + SageAttention 加速 + 预留 4GB 显存防 OOM，同时实时落盘 /content/comfy.log）
attn_flag = "--use-sage-attention" if USE_SAGE_ATTN else ""
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 {attn_flag} --enable-cors-header 2>&1 | tee /content/comfy.log
```

排错与状态监控：

```python
# 1. 实时查看日志
!tail -f /content/comfy.log

# 2. 检索报错与执行记录
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log

# 3. 查看磁盘、内存盘与显存余量
!df -h / /mnt/ramdisk
!free -h
!nvidia-smi
```

## 5. Sulphur 3 满血版模型配对表

| 用途 | `diffusion_model` | `text_encoder (CLIP)` | `VAE` | 推荐 LoRA / 修正器 |
|---|---|---|---|---|
| **Sulphur 3 文/图生视频（满血主推）** | `s3.safetensors` | `qwen3vl_32b_minimax_h3_ultra_uncensored_heretic_int8_convrot.safetensors` | `minimax_h3_video_vae_fp16.safetensors` + `minimax_h3_audio_vae_fp32.safetensors` | Turbo 8 步：`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`（1.0）；可选串联 `Apply H3 Corrector` 加载 `s3_corrector.safetensors` |
| **写实去油增强（可选）** | 同上 | 同上 | 同上 | `h3-realism-people-t2v-i2v-r2v.safetensors`（0.4~0.6）或面部特写 `minimax-h3-facial-realism-closeup-cp2000.safetensors` |
| **3D Latent 放大（SelfLift）** | 同上 | 同上 | 同上 | `latent_upscale_models/minimax_h3_latent_upscaler_3d_bf16.safetensors` |

> **提示**：如果你直接拖入之前生成的 `MiniMax-H3_纯图生视频长接续工作流.json`，只需在右侧 **引擎面板** 里把 **`主底模(UNET)`** 切换为 `s3.safetensors`、**`文本编码器(CLIP)`** 切换为 `qwen3vl_32b_minimax_h3_ultra_uncensored_heretic_int8_convrot.safetensors` 即可直接跑满血 Sulphur 3 长视频接续！

## 6. Qwen-Image-2.1 满血 BF16 静态生图/改图配对表

| 用途 | `unet` | `clip` | `vae` | 可选 LoRA |
|---|---|---|---|---|
| **满血 BF16 出图 / 编辑** | `qwen_image_2.1_bf16.safetensors` | `qwen3vl_8b_bf16.safetensors` | `qwen_image_2.1_vae_bf16.safetensors` | `bfs_head_v1.1_qwen_2.1.safetensors` / `bfs_body_swap_v1.0_qwen_2.1.safetensors` |

- `vae_name` 务必选 `qwen_image_2.1_vae_bf16.safetensors`（不要选 MiniMax 的 video/audio VAE）。
- 采样推荐：`cfg 1`、`euler`、`simple`，整图重绘 `16~30` 步。
