# MiniMax-H3 动作迁移模板 Colab 部署（A100 80GB）

对应工作流：`minimax_h3_动作迁移_官方AddGuide续接.json`。

这是 Ref2VA 两段续接，不是图生视频。首段生成后，用官方 `MiniMaxH3AddGuide` 把上一段尾帧接进下一段。

## 1. 克隆 ComfyUI 和模板用到的节点

```python
%cd /content
!rm -rf /content/ComfyUI
!git clone https://github.com/comfyanonymous/ComfyUI.git
%cd /content/ComfyUI
!pip install -r requirements.txt
!pip install -q pyngrok huggingface_hub
%cd /content/ComfyUI/custom_nodes
!git clone https://github.com/ltdrdata/ComfyUI-Manager.git
!git clone https://github.com/kijai/ComfyUI-KJNodes.git
!git clone https://github.com/yolain/ComfyUI-Easy-Use.git
!git clone https://github.com/evanspearman/ComfyMath.git
!git clone https://github.com/cubiq/ComfyUI_essentials.git
!git clone https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git
!git clone https://github.com/facok/comfyui-SelfLift.git
%cd /content/ComfyUI
!pip install -r custom_nodes/ComfyUI-KJNodes/requirements.txt
!pip install -r custom_nodes/ComfyUI-Easy-Use/requirements.txt
!pip install -r custom_nodes/ComfyUI-VideoHelperSuite/requirements.txt
```

节点对应关系：

| 模板节点 | 插件 |
|---|---|
| `easy forLoopStart`、`easy mathInt` | ComfyUI-Easy-Use |
| `INTConstant`、`ModelPreviewOverrideKJ` | ComfyUI-KJNodes |
| `CM_IntToFloat` | ComfyMath |
| `ImageFromBatch+` | ComfyUI_essentials |
| `VHS_LoadVideo` | ComfyUI-VideoHelperSuite |
| `SelfLiftH3Sampler` | comfyui-SelfLift |
| `MiniMaxH3ReferenceToVideo`、`MiniMaxH3AddGuide` | ComfyUI 0.39 自带 |

`H3SigmaRefiner` 不在上述仓库里。导入后如果这个节点缺失，先把它 Bypass，首段仍能生成。

## 2. 下载模板实际用到的权重

不要用 `!` 加反斜杠换行。中断后重跑同一格会续传。磁盘至少留 70GB。

```python
import os
from huggingface_hub import hf_hub_download

COMFY = "/content/ComfyUI"
for folder in ("loras", "vae", "text_encoders", "diffusion_models", "latent_upscale_models", "vae_approx"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)

official = [
    "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "vae/minimax_h3_video_vae_fp16.safetensors",
    "vae/minimax_h3_audio_vae_fp32.safetensors",
]
for name in official:
    path = hf_hub_download("Comfy-Org/MiniMax-H3", name, local_dir=os.path.join(COMFY, "models"))
    print(os.path.basename(path), round(os.path.getsize(path) / 1024**3, 2), "GB")

lora = hf_hub_download(
    "lightx2v/Minimax-h3-Turbo",
    "minimax_h3_fl2v_turbo_4step_v1.2_768p_comfyui_bf16.safetensors",
    local_dir=os.path.join(COMFY, "models/loras"),
)
print("lora", round(os.path.getsize(lora) / 1024**3, 2), "GB")

up = hf_hub_download(
    "LBH-123-AI/Minimax_h3_latent_Upscaler",
    "minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors",
    local_dir=os.path.join(COMFY, "models/latent_upscale_models"),
)
link = os.path.join(COMFY, "models/latent_upscale_models/minimax_h3_latent_upscaler_3d_bf16.safetensors")
if not os.path.exists(link):
    os.symlink(up, link)

hf_hub_download(
    "t8star/Taeh3-Comfy",
    "models/vae_approx/taeh3.safetensors",
    local_dir=COMFY,
)
print("ready")
```

仓库要求登录时，先加：

```python
import os
from google.colab import userdata
os.environ["HF_TOKEN"] = userdata.get("HF_TOKEN")
```

模板把 FL2V 的 4 步 LoRA 套在 Ref2VA 底座上。如果报 `weight shape is invalid`，把 `LoraLoaderModelOnly` Bypass，步数改成 20。不要换成 `ref2v_turbo_4step_v0.1`，那不是这个模板写的文件。

## 3. 启动

```python
%cd /content/ComfyUI
import os
from google.colab.output import eval_js

!fuser -k 8188/tcp > /dev/null 2>&1
colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
print(colab_url)
print(colab_url + "?frontend=classic")
!python main.py --listen 0.0.0.0 --port 8188 --highvram --enable-cors-header
```

不要执行 `killall python`。

## 4. 备用 ngrok

自用 token，笔记本不要外发。

```python
%cd /content/ComfyUI
from pyngrok import ngrok

!fuser -k 8188/tcp
!sleep 2
!killall ngrok > /dev/null 2>&1
ngrok.set_auth_token("1qPWgT23aJboNxuNnZOQJTsIWxd_6PpYJmgVLxy378m9SWEph")
tunnel = ngrok.connect("127.0.0.1:8188")
print(tunnel.public_url)
print(tunnel.public_url + "/?frontend=classic")
get_ipython().system_raw(
    "python main.py --listen 127.0.0.1 --port 8188 --highvram --enable-cors-header > /content/comfy.log 2>&1 &"
)
```

## 5. 模板参数

| 项 | 模板值 |
|---|---|
| 底座 | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` |
| LoRA | `minimax_h3_fl2v_turbo_4step_v1.2_768p_comfyui_bf16.safetensors` |
| 文本编码器 | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`，类型 `minimax` |
| 视频 VAE | `minimax_h3_video_vae_fp16.safetensors` |
| 音频 VAE | `minimax_h3_audio_vae_fp32.safetensors` |
| 长度 | `124` 帧，约 5.2 秒。改 `INTConstant`，不要改 fps |
| 分辨率 | 16:9，`0.8` megapixels |
| shift | 视频 `12`，音频 `3` |
| 放大 | `SelfLiftH3Sampler` 使用 `minimax_h3_latent_upscaler_3d_bf16.safetensors` |
| 预览 | `taeh3.safetensors`，没有就 Bypass `ModelPreviewOverrideKJ` |

`vae` 接视频 VAE，`audio_vae` 接音频 VAE。选反会报 `too many values to unpack`。
