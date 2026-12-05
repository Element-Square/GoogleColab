# AICG3D-PoseSwap AI 人物换脸+换姿势+换服装 Colab 部署指南（免 Cloudflare 简易版）

本指南专为 **[JGRFW/comfyui-aicg3d-PoseSwap](https://github.com/JGRFW/comfyui-aicg3d-PoseSwap)** 打造。  
实现 **一键换头像/换发型 → Qwen Image 2.1 换姿势 → 换全套服饰**，自带 **1499 预设人像 + 1439 动作姿态 + 1407 潮流服装** 本地图库自由组合。  
无需任何繁琐的 Cloudflare 命名隧道配置，直接采用 **Colab 原生直连 + Localtunnel 双通道**，零门槛一键启动！

---

## 硬件与环境需求
- **推荐 GPU**：Google Colab **T4 / L4 / A100**（A100 或 L4 生成速度极快）。
- **磁盘需求**：约 35 GB 物理存储空间。
- **核心组件**：
  - 姿势图库（1439 原图/缩略图 + 中文索引，随插件自带）
  - 服装图库（1407 参考图 + 索引，随插件自带）
  - 人像图库（1499 压缩版 WebP + 缩略图 + 索引，随插件自带）
  - Qwen-Image-2.1 BF16 / INT8 主模 + 8B 文本编码器 + VAE + VNCCS 姿势 LoRA

---

## 1. 克隆 ComfyUI 与 PoseSwap 核心插件

安装 ComfyUI 基础环境、ComfyUI-Manager、rgthree 快捷控制与 `comfyui-aicg3d-PoseSwap` 插件，并将官方推荐的预设工作流自动注入到 ComfyUI 工作流列表（非破坏性克隆，保留已有模型）。

```python
%cd /content
import os, shutil, subprocess

# 1. 克隆 ComfyUI 核心
if not os.path.exists("/content/ComfyUI"):
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI

%cd /content/ComfyUI
!pip install -q -r requirements.txt "pillow<13.0"
!pip install -q huggingface_hub hf_transfer

# 2. 安装必备节点插件（含 PoseSwap 及其内置三套完整图库）
nodes = [
    ("ComfyUI-Manager", "https://github.com/ltdrdata/ComfyUI-Manager.git"),
    ("rgthree-comfy", "https://github.com/rgthree/rgthree-comfy.git"),
    ("comfyui-aicg3d-PoseSwap", "https://github.com/JGRFW/comfyui-aicg3d-PoseSwap.git"),
]

for folder, url in nodes:
    target_path = f"/content/ComfyUI/custom_nodes/{folder}"
    if not os.path.exists(target_path):
        !git clone --depth 1 -q {url} {target_path}

# 3. 自动将官方示例工作流复制到 ComfyUI 菜单，方便直接点击打开
wf_src = "/content/ComfyUI/custom_nodes/comfyui-aicg3d-PoseSwap/example_workflows"
wf_dst = "/content/ComfyUI/user/default/workflows"
os.makedirs(wf_dst, exist_ok=True)
if os.path.exists(wf_src):
    for f in os.listdir(wf_src):
        if f.endswith(".json"):
            shutil.copy2(os.path.join(wf_src, f), os.path.join(wf_dst, f))

!pip install -q "pillow<13.0"
%cd /content/ComfyUI
print("✅ ComfyUI 环境、PoseSwap 插件与预设工作流已就绪！")
```

---

## 2. 挂载内存盘与高速下载所需模型权重（防爆盘方案）

启用 RAMDisk 内存盘调度：将约 8.5GB 的 8B 文本编码器载入内存盘，物理磁盘节省大量空间。自动下载 Qwen 2.1 核心生图底模、8B 文本编码器、专用 VAE 与 VNCCS 动作姿态 LoRA，并建立目录兼容软链接。

```python
import os, shutil, subprocess, psutil
from huggingface_hub import hf_hub_download

os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
COMFY = "/content/ComfyUI"
RAMDISK_DIR = "/mnt/ramdisk"
SAFE_DISK_FREE_GB = 20.0

# 1. 内存安全检测：仅高内存实例 (>60GB，如 A100) 挂载内存盘，T4/L4 直接走本地磁盘防 OOM 断连
has_high_ram = (psutil.virtual_memory().total / (1024**3)) > 60.0
if has_high_ram and not os.path.ismount(RAMDISK_DIR):
    os.makedirs(RAMDISK_DIR, exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=40G", "tmpfs", RAMDISK_DIR], check=False)

# 2. 基础目录初始化
for folder in ("loras", "vae", "text_encoders", "diffusion_models"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)
    if has_high_ram:
        os.makedirs(os.path.join(RAMDISK_DIR, "models", folder), exist_ok=True)

# 3. 智能双存盘下载函数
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

# 4. 下载核心模型文件
files = [
    # Qwen-Image-2.1 BF16 主干（换头像、换姿势高保真主模型，~14GB）
    ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_bf16.safetensors"),
    # Qwen-Image-2.1 INT8 量化主干（换服饰独立主模型，~7GB）
    ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"),
    # Qwen3-VL 8B 文本/图像多模态编码器（~8.5GB）
    ("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_int8_convrot.safetensors"),
    # Qwen-Image-2.1 专用图像 VAE
    ("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors"),
]

for repo_id, filename in files:
    smart_download(repo_id, filename)

# 5. 下载 VNCCS 动作姿态 LoRA
smart_download("MIUProject/VNCCS_PoseStudio_QI2.1", "VNCCS_QI2_PoseStudioV1.1.safetensors", local_category="loras")

# 6. 建立节点与工作流兼容软链接
# (1) diffusion_models/qwen/ 子目录兼容
qwen_diff_dir = os.path.join(COMFY, "models/diffusion_models/qwen")
os.makedirs(qwen_diff_dir, exist_ok=True)
for m_name in ("qwen_image_2.1_bf16.safetensors", "qwen_image_2.1_int8_convrot.safetensors"):
    src_m = os.path.join(COMFY, "models/diffusion_models", m_name)
    dst_m = os.path.join(qwen_diff_dir, m_name)
    if os.path.exists(src_m) and not os.path.exists(dst_m):
        os.symlink(src_m, dst_m)

# (2) loras/qwen-image2.1/ 子目录兼容
lora_sub_dir = os.path.join(COMFY, "models/loras/qwen-image2.1")
os.makedirs(lora_sub_dir, exist_ok=True)
src_lora = os.path.join(COMFY, "models/loras/VNCCS_QI2_PoseStudioV1.1.safetensors")
dst_lora = os.path.join(lora_sub_dir, "VNCCS_QI2_PoseStudioV1.1.safetensors")
if os.path.exists(src_lora) and not os.path.exists(dst_lora):
    os.symlink(src_lora, dst_lora)

# (3) 8B 文本编码器 bf16 别名兼容
enc_dir = os.path.join(COMFY, "models/text_encoders")
src_enc = os.path.join(enc_dir, "qwen3vl_8b_int8_convrot.safetensors")
dst_enc = os.path.join(enc_dir, "qwen3vl_8b_bf16.safetensors")
if os.path.exists(src_enc) and not os.path.exists(dst_enc):
    os.symlink(src_enc, dst_enc)

# (4) VAE 别名兼容
vae_dir = os.path.join(COMFY, "models/vae")
src_vae = os.path.join(vae_dir, "qwen_image_2.1_vae_bf16.safetensors")
dst_vae = os.path.join(vae_dir, "qwen_image_vae.safetensors")
if os.path.exists(src_vae) and not os.path.exists(dst_vae):
    os.symlink(src_vae, dst_vae)

# 7. 清理临时下载缓存并打印存储状态
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
if os.path.exists(hf_cache):
    shutil.rmtree(hf_cache, ignore_errors=True)

os.system("df -h / /mnt/ramdisk" if has_high_ram else "df -h /")
print("✅ PoseSwap 模型权重与软链接全部准备完毕！")
```

---

## 3. 一键启动并显示直连访问链接

```python
%cd /content/ComfyUI
from google.colab.output import eval_js
import os, time, subprocess, threading, urllib.request

# 1. GPU 呼吸保活守护（后台静默运行）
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

# 2. 清理旧进程与端口占用
!fuser -k 8188/tcp > /dev/null 2>&1
time.sleep(1)

# 3. 优先立即生成并打印 Colab 原生直连地址（毫秒直出，绝不卡顿）
print("=" * 65)
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("🚀【首选·原生直连】点击直接打开（无需密码）：")
    print("   " + colab_url + "?frontend=classic")
except Exception as e:
    print("   原生直连获取失败:", e)

# 4. 非阻塞启动 Localtunnel 备用公网隧道（日志写入文件，不卡死主流程）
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
        if "your url is:" in line or "url is:" in line:
            tunnel_url = line.strip().split("url is:")[-1].strip()

if tunnel_url:
    print("\n🌐【备用·公网直连】若原生打不开可访问：")
    print("   " + tunnel_url + "/?frontend=classic")
    print("   * 备用地址访问密码 (Tunnel Password):", public_ip)
print("=" * 65)

# 5. 启动 ComfyUI 主程序（实时流式日志）
!python -u main.py --listen 0.0.0.0 --port 8188 --highvram --enable-cors-header 2>&1 | tee /content/comfy.log
```

---

## 4. 浏览器防断（可选）

如需离开页面防止浏览器闲置，在 Colab 笔记本页面按下 `F12` ➜ 切换到 `Console` ➜ 粘贴运行：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

---

## 5. 工作流加载与参数指南

启动完成后进入 ComfyUI 页面：

1. **打开预设工作流**：
   - 点击顶部菜单的 **Workflow (工作流) ➜ Open (打开)**；
   - 直接选择已内置好的 **`aicg3d_qwen21_simple_replace.json`**（四合一素材输入 + 一键顺序替换双子图封装）或 **`aicg3d_qwen21_three_stage.json`**。

2. **工作流对应模型槽位**：
   | 节点槽位 | 模型文件名 | 说明 |
   | :--- | :--- | :--- |
   | **换头像 / 换姿势模型** | `qwen_image_2.1_bf16.safetensors` | BF16 高保真主模型，面部与肢体更精确 |
   | **换服饰模型** | `qwen_image_2.1_int8_convrot.safetensors` | INT8 量化主模型，服饰迁移更快且省显存 |
   | **文本编码器 (CLIP)** | `qwen3vl_8b_int8_convrot.safetensors` | 8B 视觉语言文本编码器（类型选 `qwen_image`） |
   | **VAE** | `qwen_image_2.1_vae_bf16.safetensors` | 图像专用 VAE |
   | **姿态 LoRA** | `VNCCS_QI2_PoseStudioV1.1.safetensors` | 强度默认 `1.0` |

3. **内置图库浏览**：
   - 在 **`PoseQwen21PoseSelect`** 节点上点击「浏览姿势图库」，直接可视化挑选 1439 种姿势；
   - 在 **`PoseQwen21GarmentSelect`** 节点上点击「浏览服装图库」，挑选 1407 种服装；
   - 在 **`PoseQwen21PortraitSelect`** 节点上可视化挑选人像。

4. **推荐推理参数**：
   - **步数 (Steps)**：`20` 步
   - **CFG**：`1.0`（无需负向提示词）
   - **采样器**：`euler`
   - **调度器**：`simple`

---

## 6. 快捷查看日志与排错

```python
# 实时跟随出图进度日志（按停止键退出）
!tail -f /content/comfy.log

# 快速检索报错或执行成功信息
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```
