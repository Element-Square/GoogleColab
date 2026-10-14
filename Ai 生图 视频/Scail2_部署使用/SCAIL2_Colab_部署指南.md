# Google Colab 部署 SCAIL-2 (Wan 2.1) 工作流指南

> 针对 A100 80GB 验证通过（2026-10-11）。  
> 工作流：`Scail2_多参_无劣化.json`  
> 已解决：CUDA 检测、comfy_kitchen / PyTorch 版本、sageattention、ComfyUI_Mira (onnxruntime) 等问题。

---

## 使用前准备

1. 打开 Google Colab，**运行时 → 更改运行时类型 → 硬件加速器选 GPU（优先 A100）**。
2. 切换后务必 **重新启动会话**，否则 `/content` 会被清空。
3. 按顺序依次运行下面所有单元格。

---

## 单元格 1：验证 GPU + 安装 PyTorch + 克隆 ComfyUI

```python
# 确认 GPU（必须能看到 NVIDIA A100）
!nvidia-smi

# 安装兼容 comfy_kitchen 的 PyTorch（≥2.7，推荐 cu126）
!pip uninstall -y torch torchvision torchaudio
!pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu126

import torch
print("PyTorch:", torch.__version__)
print("CUDA available:", torch.cuda.is_available())
print("Device:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "No GPU")

# 克隆 ComfyUI
%cd /content
!rm -rf /content/ComfyUI
!git clone https://github.com/comfyanonymous/ComfyUI.git
%cd /content/ComfyUI
!pip install -r requirements.txt
!pip install -q pyngrok huggingface_hub
```

---

## 单元格 2：安装自定义节点

```python
%cd /content/ComfyUI/custom_nodes

!git clone https://github.com/ltdrdata/ComfyUI-Manager.git
!git clone https://github.com/kijai/ComfyUI-KJNodes.git
!git clone https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git
!git clone https://github.com/yolain/ComfyUI-Easy-Use.git
!git clone https://github.com/mirabarukaso/ComfyUI_Mira.git
!git clone https://github.com/cubiq/ComfyUI_essentials.git
!git clone https://github.com/M1kep/ComfyLiterals.git
!git clone https://github.com/rgthree/rgthree-comfy.git

# 安装节点依赖
%cd /content/ComfyUI/custom_nodes/ComfyUI-KJNodes && pip install -q -r requirements.txt
%cd /content/ComfyUI/custom_nodes/ComfyUI-VideoHelperSuite && pip install -q -r requirements.txt
%cd /content/ComfyUI

# 工作流必需的额外包
!pip install -q sageattention onnxruntime-gpu
```

---

## 单元格 3：下载模型

```python
import os
import shutil
from huggingface_hub import hf_hub_download

COMFY = "/content/ComfyUI"
for folder in ("diffusion_models", "loras", "checkpoints", "text_encoders", "vae", "clip_vision"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)

# SCAIL-2 主模型 + DPO LoRA
hf_hub_download(repo_id="Comfy-Org/SCAIL-2", filename="diffusion_models/wan2.1_14B_SCAIL_2_fp8_scaled.safetensors", local_dir=os.path.join(COMFY, "models"))
hf_hub_download(repo_id="Comfy-Org/SCAIL-2", filename="loras/wan2.1_SCAIL_2_DPO_lora_bf16.safetensors", local_dir=os.path.join(COMFY, "models"))

# SAM 3.1
hf_hub_download(repo_id="Comfy-Org/sam3.1", filename="checkpoints/sam3.1_multiplex_fp16.safetensors", local_dir=os.path.join(COMFY, "models"))

# Wan 基础组件
hf_hub_download(repo_id="Comfy-Org/Wan_2.1_ComfyUI_repackaged", filename="split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", local_dir=os.path.join(COMFY, "models"))
hf_hub_download(repo_id="Comfy-Org/Wan_2.1_ComfyUI_repackaged", filename="split_files/vae/wan_2.1_vae.safetensors", local_dir=os.path.join(COMFY, "models"))
hf_hub_download(repo_id="Comfy-Org/Wan_2.1_ComfyUI_repackaged", filename="split_files/clip_vision/clip_vision_h.safetensors", local_dir=os.path.join(COMFY, "models"))

# Lightx2v LoRA
hf_hub_download(repo_id="Kijai/WanVideo_comfy", filename="Lightx2v/lightx2v_I2V_14B_480p_cfg_step_distill_rank256_bf16.safetensors", local_dir=os.path.join(COMFY, "models"))

# 移动到正确目录并重命名
shutil.move(f"{COMFY}/models/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", f"{COMFY}/models/text_encoders/")
shutil.move(f"{COMFY}/models/split_files/vae/wan_2.1_vae.safetensors", f"{COMFY}/models/vae/")
shutil.move(f"{COMFY}/models/split_files/clip_vision/clip_vision_h.safetensors", f"{COMFY}/models/clip_vision/clip_vision_vit_h.safetensors")
shutil.move(f"{COMFY}/models/Lightx2v/lightx2v_I2V_14B_480p_cfg_step_distill_rank256_bf16.safetensors", f"{COMFY}/models/loras/")

print("All models downloaded and placed correctly.")
```

---

## 单元格 4：启动 ComfyUI

```python
%cd /content/ComfyUI
from google.colab.output import eval_js

!fuser -k 8188/tcp > /dev/null 2>&1

colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
print("打开链接：")
print(colab_url)
print(colab_url + "?frontend=classic")

!python main.py --listen 0.0.0.0 --port 8188 --highvram --enable-cors-header
```

---

## 使用说明

- 启动后用打印出来的 `https://8188-...prod.colab.dev` 链接打开界面。
- 如果界面白屏，优先尝试加上 `?frontend=classic`。
- 上传并加载 `Scail2_多参_无劣化.json` 工作流即可开始使用。
- 工作流中的输入视频/图片需要自行上传到 ComfyUI 的 `input` 目录（或通过界面上传）。

## 常见问题

| 问题 | 解决方法 |
|------|----------|
| `Torch not compiled with CUDA` / `CUDA available: False` | 确认运行时类型为 GPU，并使用上面的 cu126 PyTorch 安装命令 |
| `comfy_kitchen` 类型错误 (`list[int]`) | 必须使用 PyTorch ≥ 2.7（cu126 / cu128） |
| `No module named 'sageattention'` | 单元格 2 已包含安装；若仍报错可单独再跑一次 `!pip install sageattention` |
| `ComfyUI_Mira` / `onnxruntime` 缺失 | 单元格 2 已包含 `onnxruntime-gpu` |
| 切换运行时后文件消失 | 正常现象，Colab 重启会清空 `/content`，需重新执行全部单元格 |

## 模型清单（工作流实际使用）

- `diffusion_models/wan2.1_14B_SCAIL_2_fp8_scaled.safetensors`
- `loras/wan2.1_SCAIL_2_DPO_lora_bf16.safetensors`
- `loras/lightx2v_I2V_14B_480p_cfg_step_distill_rank256_bf16.safetensors`
- `checkpoints/sam3.1_multiplex_fp16.safetensors`
- `text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors`
- `vae/wan_2.1_vae.safetensors`
- `clip_vision/clip_vision_vit_h.safetensors`
