# MiniMax-H3 Colab 部署：1.2 无限长视频 + 14 分段替换

适用于 Google Colab、NVIDIA A100-SXM4-80GB。在原「官方 FL2VA / Ref2VA」笔记上补 AICG3D 两条工作流。

不要把 ngrok token 写进笔记本。旧笔记第 4 节里的 token 已经暴露，到 ngrok 后台作废后换新的，只放 Colab 密钥 `NGROK_TOKEN`。

磁盘至少留 80GB。A100 80GB 显存够 720P、每段 5 秒。免费 T4 跑不了。

## 工作流和插件

| 工作流 | 插件 | 底模槽 | 加速 |
|---|---|---|---|
| `13.AICG3D_MiniMax H3 无限长视频生成工作流1.2.json` | AICG3D + ComfyUI-DMAD | 两个槽都用 Singularity ref2va | DMAD 4 步 LoRA，强度必须 1.0 |
| `14.AICG3D_分段替换长视频.json` | 只要 AICG3D | FL2VA 槽 Singularity；REF2VA 槽用同一份（原 fused refdelta 不随官方仓分发） | TaoMate 3 步 LoRA，采样 8 步 |
| `11.AICG3D_多参考-数字人.json` | 只要 AICG3D，不要 DMAD | 两槽都用 Singularity。原 REF2VA 的 fused refdelta 没有公开直链 | TaoMate 3 步 LoRA，渲染节点 3 步 |

不要再装 `ComfyUI-MiniMaxH3-Easy`。和 AICG3D 类名会撞，加载器面板变空白。

## 1. 清理并克隆

```python
%cd /content
!rm -rf /content/ComfyUI
!git clone https://github.com/comfyanonymous/ComfyUI.git
%cd /content/ComfyUI
!pip install -r requirements.txt "pillow<13.0"
!pip install -q pyngrok huggingface_hub
%cd /content/ComfyUI/custom_nodes
!git clone https://github.com/ltdrdata/ComfyUI-Manager.git
!git clone https://github.com/JGRFW/comfyui-AICG3D.git
!git clone --depth 1 https://github.com/Yzmblog/DMAD.git /tmp/DMAD
!cp -a /tmp/DMAD/comfyui/ComfyUI-DMAD /content/ComfyUI/custom_nodes/ComfyUI-DMAD
%cd /content/ComfyUI
!ls custom_nodes
```

看到 `comfyui-AICG3D` 和 `ComfyUI-DMAD` 再往下。ComfyUI 0.39 已有原生 H3 节点，不用 Turbo 插件。

## 2. 下载权重

用普通单元格，不要用 `!` 加反斜杠换行。中断后重跑同一格会续传。

仓库要求登录时，先在 Colab 密钥里加 `HF_TOKEN`，再跑这一格。

```python
import os
from huggingface_hub import hf_hub_download

# 这三个仓库不是门控，没有「接受许可」按钮。不要读 HF_TOKEN。
COMFY = "/content/ComfyUI"
for folder in ("loras", "vae", "text_encoders", "diffusion_models"):
    os.makedirs(os.path.join(COMFY, "models", folder), exist_ok=True)

def grab(repo_id, filename, dest_name):
    path = hf_hub_download(repo_id=repo_id, filename=filename, local_dir="/tmp/hf_h3")
    target = os.path.join(COMFY, "models", dest_name)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.islink(target) or os.path.exists(target):
        os.remove(target)
    os.symlink(path, target)
    print(dest_name, round(os.path.getsize(path) / 1024**3, 2), "GB")

# 共用
grab("Comfy-Org/MiniMax-H3",
     "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
     "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
grab("Comfy-Org/MiniMax-H3",
     "vae/minimax_h3_video_vae_fp16.safetensors",
     "vae/minimax_h3_video_vae_fp16.safetensors")
grab("Comfy-Org/MiniMax-H3",
     "vae/minimax_h3_video_vae_int8_convrot.safetensors",
     "vae/minimax_h3_video_vae_int8_convrot.safetensors")
grab("Comfy-Org/MiniMax-H3",
     "vae/minimax_h3_audio_vae_fp32.safetensors",
     "vae/minimax_h3_audio_vae_fp32.safetensors")

# 1.2 和 14 的底模。Pruned 约 21GB，工作流写的是未剪枝文件名，软链对齐下拉框。
grab("WarmBloodAban/Minimax-h3_Singularity",
     "Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors",
     "diffusion_models/Minimax-h3_Singularity_ref2va_v1.3_int8.safetensors")

# 14 的 3 步 LoRA
grab("Robert1212star/TaoMate-H3-3Step-ComfyUI",
     "taomate_h3_3step_comfy.safetensors",
     "loras/taomate_h3_3step_comfy.safetensors")

# 1.2 的 DMAD。官方 ComfyUI 转换名和画布上的 avg_rank_39 不一样，下面再软链。
grab("ZhengmingYu/DMAD",
     "minimax_h3/dmad_minimax_h3_4step_full_critic_comfyui.safetensors",
     "loras/dmad_minimax_h3_4step_full_critic_comfyui.safetensors")

enc = os.path.join(COMFY, "models/text_encoders")
heretic = os.path.join(enc, "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors")
if not os.path.exists(heretic):
    os.symlink("qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", heretic)

lora = os.path.join(COMFY, "models/loras")
alias = os.path.join(lora, "minimax_h3_DMAD_4step_full_lora_avg_rank_39_bf16.safetensors")
if not os.path.exists(alias):
    os.symlink("dmad_minimax_h3_4step_full_critic_comfyui.safetensors", alias)

print("ready")
```

`fused_refdelta` 没有公开直链，14 的 REF2VA 槽也选 Singularity 这一份。下拉框没有目标文件名时，手动选软链后的文件，不要留空白。

官方图生 / 参考换脸仍要旧笔记那两份 int8 和 turbo LoRA 时，另开一格下载，不要和上面混进同一条工作流。

## 3. 放进工作流

把两份 json 上传到 `/content/ComfyUI/user/default/workflows/`。Colab 左侧文件夹上传，或：

```python
import os, shutil
os.makedirs("/content/ComfyUI/user/default/workflows", exist_ok=True)
print("把 json 放到 /content/ 后重跑")
for name in os.listdir("/content"):
    if name.endswith(".json") and "AICG3D" in name:
        shutil.copy(os.path.join("/content", name),
                    "/content/ComfyUI/user/default/workflows/")
        print("copied", name)
```

界面里 Load 对应文件。红节点只可能是 DMAD 没装上，或模型名对不上。模型对不上就在加载器里重选，不要改接线。

## 4. 启动

先打印链接，再启动。看到 `To see the GUI go to` 后再点。白屏用带 `frontend=classic` 的地址。

```python
%cd /content/ComfyUI
from google.colab.output import eval_js
import shutil, subprocess, threading, time, os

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
!killall ngrok > /dev/null 2>&1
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
    print("Colab 原生直连(经典前端):", colab_url + "?frontend=classic")
except Exception:
    pass
print("=" * 60)

# 启动 ComfyUI 并实时输出日志（直接滚动打印在下方，同时写入 /content/comfy.log）
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 --enable-cors-header 2>&1 | tee /content/comfy.log
```

不要执行 `killall python`。启动格占着内核时，不要在另一格下载。

> **日志输出说明**：
> - 运行上述命令后，单元格会保持运行并**实时流式输出日志**（包括节点加载、接收 Prompt、采样进度与报错详情）。
> - 若需要将其转入后台静默运行，可执行下方命令，并通过 `!tail -f /content/comfy.log` 随时查看实时日志。

ngrok 只在原生链接打不开时用。token 从密钥读，绑定 `127.0.0.1`，不要绑 `localhost`。

```python
%cd /content/ComfyUI
import os
from google.colab import userdata
from pyngrok import ngrok

os.environ["NGROK_TOKEN"] = userdata.get("NGROK_TOKEN")
!fuser -k 8188/tcp
!sleep 2
!killall ngrok > /dev/null 2>&1

ngrok.set_auth_token(os.environ["NGROK_TOKEN"])
tunnel = ngrok.connect("127.0.0.1:8188")
print(tunnel.public_url)
print(tunnel.public_url + "/?frontend=classic")

get_ipython().system_raw(
    "python main.py --listen 127.0.0.1 --port 8188 --reserve-vram 4.0 --enable-cors-header > /content/comfy.log 2>&1 &"
)
```

成片在 `/content/ComfyUI/output/video/`。会话结束就没了，跑完拷到 Drive。

### 实时日志监视与排错

```python
# 1. 实时流式跟随日志（执行生图/生视频时实时监视进度，按停止按钮退出）
!tail -f /content/comfy.log

# 2. 检索日志中的关键事件（提示词接收、节点执行、错误与异常）
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```

### 浏览器防断（手动）

GPU 空闲回收已在启动格中自动后台运行。页面闲置防断开需要在 Colab 笔记本页面（非 ComfyUI 页面）的浏览器控制台执行：

1. 打开 Colab 笔记本标签页。
2. 按 F12 打开开发者工具 → Console。
3. 粘贴并回车：

```javascript
setInterval(() => document.querySelector("colab-connect-button")?.click(), 60000);
```

刷新页面后需重新执行。到点强制断开挡不住。断了重跑启动格。

## 5. 1.2 无限长视频：开跑前改这些

加载器两个模型槽都选 `Minimax-h3_Singularity_ref2va_v1.3_int8.safetensors`。LoRA 1 选 DMAD 那条，强度 1.0。其余 LoRA 保持 none。Sage 关闭。

| 项 | 值 |
|---|---|
| text_encoder | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` |
| video_vae | `minimax_h3_video_vae_fp16.safetensors` |
| audio_vae | `minimax_h3_audio_vae_fp32.safetensors` |
| DMAD Sigmas | steps 4，shift 12。画布上的 6 是偏多的，先用 4 |
| MiniMaxH3SigmaShift | shift_video 12，shift_audio 2 |
| 全局分辨率 | 720P。416P 只适合试接线 |
| 宽高比 | 竖屏片用 9:16，横屏用 16:9 |
| 衔接 | 22 帧，尾帧续写（latent） |
| 接缝曝光 | 跨段曝光锁定 |
| 音频 | 生成音频 |
| denoise | 1 |

素材库只放一张正脸。全局设置和素材库只接到第 1 段。后面的段靠 `previous_segment` 继承。最终合成只接最后一段。

提示词按段粘进「批量填提示词」，段数必须和右侧段落节点数一致，再点一键填入。每段都写 `<Picture 1>`，不要写 `<Picture 2>`。

没有 DMAD 节点时，把外部采样器 / 外部调度器两根线拔掉，全局设置改 `res_multistep` + `simple` + 8 步，LoRA 改成官方 `minimax_h3_ref2v_turbo_4step_v0.1`。不要空着红节点跑。

## 6. 14 分段替换：开跑前改这些

这条不走段落链。参考视频进切点和上下文，一张参考图进 `media`。

| 项 | 值 |
|---|---|
| FL2VA / REF2VA | 都选 Singularity 那一份 |
| LoRA 1 | `taomate_h3_3step_comfy.safetensors`，强度 1.0 |
| video_vae | `minimax_h3_video_vae_int8_convrot.safetensors` |
| audio_vae | `minimax_h3_audio_vae_fp32.safetensors` |
| text_encoder | 与 1.2 相同 |
| ④ 每段秒数 | 5。对齐 17 帧网格必须开 |
| ⑤ mode | reference |
| continuity | latent_guide |
| ref_image_size | 锁脸用 1k，不稳再 1.5k |
| 采样 | `res_multistep` + `simple` + 8 步 |

⑤ 提示词只锁脸，体型、动作、镜头跟源视频：

```text
Replace only the female lead's face with <Picture 1>: same eyes, nose, lips, jawline, fair skin, round thin-frame glasses, and original long straight black hair. Keep the source video's body, pose, motion, camera, lighting, framing, and background. No second person. No mosaic. No on-screen text.
```

声音是按段裁切的原音轨，不用再配音。2 分钟、5 秒一段大约 24 段，串行跑。

## 7. 报错

| 现象 | 处理 |
|---|---|
| `too many values to unpack (expected 3)` | video VAE 和 audio VAE 选反 |
| LoRA weight shape is invalid | FL2V LoRA 套到了 Ref 槽，或 DMAD / TaoMate 套错工作流 |
| `cuts cannot be aligned` | 14 的「对齐 17 帧网格」被关掉了 |
| 加载器面板空白 | 卸掉 MiniMaxH3-Easy，只留 AICG3D |
| 红的 DMAD Sampler | 没装 ComfyUI-DMAD，或按第 5 节拔掉外部采样器 |
| 下拉框没有工作流里的文件名 | 选第 2 节软链出来的文件 |
| `ERR_NGROK_8012` | 绑定 `127.0.0.1:8188` |
| 页面停在右下角图标 | 地址后加 `?frontend=classic` |
| 会话直接崩溃 | 执行过 `killall python`。只用 `fuser -k 8188/tcp` |
| 下载单元格一直排队 | 先停掉启动单元格 |


## 8. 11 号多参考：不用改下载

插件和权重都不用加。`BlockSparseAttention`、`MiniMaxH3SigmaShift` 是 ComfyUI 0.39 自带的。不要接 DMAD。

文件名带「数字人」，画布上的模式却是「参考生视频」，不是锁定音频的数字人。真要口型跟着音频走，模式改成数字人，并在资源库放一条音频。

| 项 | 值 |
|---|---|
| FL2VA / REF2VA | 都选 Singularity。fused refdelta 下拉里没有就不要留空 |
| LoRA 1 | `taomate_h3_3step_comfy.safetensors`，强度 1.0 |
| video_vae | `minimax_h3_video_vae_int8_convrot.safetensors` |
| audio_vae | `minimax_h3_audio_vae_fp32.safetensors` |
| 渲染 | `res_multistep` + `simple` + 3 步。配 TaoMate 不要改成 8 或 25 |
| 分辨率 | 720P。竖屏把比例改成 9:16 |
| SigmaShift | shift_video 12，shift_audio 3 |

资源库里写着 `Qwen_image_2.1_00112.png` 和一张 noop jpeg，Colab 上没有。打开资源库删掉，只上传躺姿正脸。提示词里的 `<Picture 2>` 场景图没有就删掉，只留 `<Picture 1>`。
