"""
代码提取与 Jupyter 笔记本生成器 (Code Extractor & Notebook Generator)
--------------------------------------------------------------------------
功能：
1. 智能定位部署代码文件 (Markdown / ipynb / Python)
2. 从 Markdown 部署指南中提取所有可执行代码块 (克隆ComfyUI、下载模型、启动隧道等)
3. 动态注入/替换独占的 Cloudflare 路由 token 或端口参数
4. 安全处理可选的 Secrets / Token (防止因未配置 HF_TOKEN 报错中断)
5. 自动编译并导出为符合 Google Colab 规范的 .ipynb 笔记本文件
"""

import os
import sys
import re
import json
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import config

# 兼容旧版长文件名的自动映射表
LEGACY_NAME_MAP = {
    "Google Colab 部署 MiniMax-H3 + Qwen2.1.md": "01_MiniMax-H3+Qwen2.1_全功能版.md",
    "Google Colab 部署 MiniMax-H3 生视频简易版.md": "02_MiniMax-H3_生视频简易版.md",
    "03_MiniMax-H3_生视频简易版.md": "02_MiniMax-H3_生视频简易版.md",
    "Google Colab 部署 Qwen-Image-2.1 生图简易版.md": "03_Qwen-Image-2.1_生图简易版.md",
    "04_Qwen-Image-2.1_生图简易版.md": "03_Qwen-Image-2.1_生图简易版.md",
    "Google Colab 部署 MiniMax-H3-Image.md": "04_MiniMax-H3-Image_生图简易版.md",
    "04_MiniMax-H3-Image_生图简易版.md": "04_MiniMax-H3-Image_生图简易版.md",
    "Google Colab 部署 AICG3D 模板集合.md": "05_MiniMax-H3_AICG3D长视频版.md",
    "04_MiniMax-H3_AICG3D长视频版.md": "05_MiniMax-H3_AICG3D长视频版.md",
    "05_MiniMax-H3_AICG3D长视频.md": "05_MiniMax-H3_AICG3D长视频版.md",
    "设置 Cloudflare 转发 Colab 流量 skyai.help.md": "06_Cloudflare隧道配置.md",
    "05_Cloudflare隧道配置.md": "06_Cloudflare隧道配置.md",
    "07_AICG3D-PoseSwap_一键换脸换姿换装.md": "07_AICG3D-PoseSwap_一键换脸换姿换装.md",
    "Google Colab 部署 comfyui-aicg3d-PoseSwap.md": "07_AICG3D-PoseSwap_一键换脸换姿换装.md",
    "comfyui-aicg3d-PoseSwap.md": "07_AICG3D-PoseSwap_一键换脸换姿换装.md",
    "08_MOSS-Image-Edit_指令改图简易版.md": "08_MOSS-Image-Edit_指令改图简易版.md",
    "Moss-Image-Edit.md": "08_MOSS-Image-Edit_指令改图简易版.md",
}


def resolve_code_file_path(path_str: Optional[str]) -> Path:
    """
    智能解析代码文件路径。
    支持绝对路径、相对当前目录、相对 colab_auto_deploy 目录、相对项目根目录，以及旧版文件名自动映射。
    """
    if not path_str:
        # 默认优先使用 MiniMax-H3 全功能部署指南
        default_rel = Path("Ai 生图 视频/google colad 部署指南/01_MiniMax-H3+Qwen2.1_全功能版.md")
        candidates = [
            config.PROJECT_ROOT / default_rel,
            config.BASE_DIR / default_rel,
            default_rel
        ]
        for c in candidates:
            if c.exists():
                return c.resolve()
        return (config.PROJECT_ROOT / default_rel).resolve()

    p = Path(path_str)
    mapped_name = LEGACY_NAME_MAP.get(p.name, p.name)

    if p.is_absolute() and p.exists():
        return p.resolve()

    candidates = [
        Path.cwd() / p,
        config.BASE_DIR / p,
        config.PROJECT_ROOT / p,
        config.PROJECT_ROOT / "Ai 生图 视频" / "google colad 部署指南" / p.name,
        config.PROJECT_ROOT / "Ai 生图 视频" / "google colad 部署指南" / mapped_name,
    ]
    for c in candidates:
        if c.exists():
            return c.resolve()

    # 若尚未找到，返回基于项目根目录的解析路径
    return (config.PROJECT_ROOT / p).resolve()


def extract_code_cells(
    file_path: Path,
    token_override: Optional[str] = None,
    routing_code: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    从代码文件中提取所有的执行单元格。
    支持 .md (Markdown), .ipynb (Jupyter Notebook), .py (Python)
    返回: [{"title": str, "lang": str, "code": str}]
    """
    file_path = resolve_code_file_path(str(file_path))
    if not file_path.exists():
        raise FileNotFoundError(f"找不到指定的部署代码文件: {file_path}")

    # 智能解析 routing_code 与 token_override
    if token_override and not routing_code:
        if token_override.startswith("eyJh"):
            pass  # 这是 Cloudflare tunnel token
        elif len(token_override) <= 15:
            routing_code = token_override
            token_override = None

    suffix = file_path.suffix.lower()

    if suffix == ".ipynb":
        return _extract_from_ipynb(file_path, token_override=token_override, routing_code=routing_code)
    elif suffix == ".py":
        return _extract_from_python(file_path, token_override=token_override, routing_code=routing_code)
    else:
        return _extract_from_markdown(file_path, token_override=token_override, routing_code=routing_code)


def _apply_code_transforms(code_text: str, token_override: Optional[str] = None, routing_code: Optional[str] = None) -> str:
    """统一应用 Cloudflare 路由 Code、Token 替换以及 ComfyUI 启动自愈守卫"""
    domain = getattr(config, "DEFAULT_DOMAIN", "skyai.help")

    # 1. 动态注入从 code_pool_state.json 分配的独占子域名路由 Code (如 vres1v -> https://vres1v.skyai.help/?frontend=classic)
    if routing_code:
        target_url = f"https://{routing_code}.{domain}/?frontend=classic"
        pattern = r'https://(?:[a-zA-Z0-9_-]+\.)?' + re.escape(domain) + r'(?:/\?[^\x22\x27\s\n]*)?'
        code_text = re.sub(pattern, target_url, code_text)

    # 2. 动态替换 Cloudflare 隧道 Token (若传入)
    if token_override and token_override.startswith("eyJh"):
        if 'token = "' in code_text:
            code_text = re.sub(r'token\s*=\s*"[^"]+"', f'token = "{token_override}"', code_text)

    # 3. 增强 ComfyUI 启动单元格：若无 main.py 自动克隆保护，则动态加入保护逻辑，彻底避免 [Errno 2] No such file or directory
    if "main.py --listen" in code_text and "if not os.path.exists(" not in code_text:
        guard_code = '''# ---------- 自动自愈：确保 ComfyUI 目录与核心依赖已就绪 ----------
if not os.path.exists("/content/ComfyUI/main.py"):
    print("未检测到 ComfyUI，自动执行克隆与核心依赖准备...")
    !rm -rf /content/ComfyUI
    !git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git /content/ComfyUI
    !pip install -q -r /content/ComfyUI/requirements.txt huggingface_hub "pillow<13.0"
    %cd /content/ComfyUI/custom_nodes
    !git clone --depth 1 https://github.com/ltdrdata/ComfyUI-Manager.git
    !git clone --depth 1 https://github.com/rgthree/rgthree-comfy.git
    !pip install -q "pillow<13.0"
    %cd /content/ComfyUI
# ----------------------------------------------------------------'''
        if "%cd /content/ComfyUI" in code_text:
            code_text = code_text.replace('%cd /content/ComfyUI', '%cd /content/ComfyUI\n' + guard_code, 1)
        else:
            code_text = guard_code + "\n" + code_text

    return code_text


def _extract_from_markdown(
    md_path: Path,
    token_override: Optional[str] = None,
    routing_code: Optional[str] = None
) -> List[Dict[str, Any]]:
    """从 Markdown 文件中按章节提取代码单元格"""
    content = md_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    cells = []
    current_title = "环境初始化"
    in_code_block = False
    current_lang = ""
    current_code_lines = []

    for line in lines:
        stripped = line.strip()
        # 记录标题
        if not in_code_block and stripped.startswith("#"):
            current_title = stripped.lstrip("#").strip()
            continue

        # 代码块开始
        if not in_code_block and stripped.startswith("```"):
            lang = stripped[3:].strip().lower()
            in_code_block = True
            current_lang = lang
            current_code_lines = []
            continue

        # 代码块结束
        if in_code_block and stripped.startswith("```"):
            in_code_block = False
            # 仅处理 Python / Shell 类可执行代码单元格，跳过说明性的 javascript/json 等
            if current_lang not in ["python", "py", "bash", "sh", ""]:
                current_code_lines = []
                current_lang = ""
                continue

            code_text = "\n".join(current_code_lines).strip()
            if code_text:
                # 排除单纯的排错片段（如 !tail -f /content/comfy.log，若作为独立单元格容易卡死顺序执行）
                if "!tail -f" in code_text and "!ps aux" in code_text:
                    pass
                else:
                    # 排除单纯的说明性代码片段 (如 HF_TOKEN 补充说明，完全保持原文档纯净)
                    if 'userdata.get("HF_TOKEN")' in code_text and len(code_text.splitlines()) < 10:
                        current_code_lines = []
                        current_lang = ""
                        continue

                    # 排除后台日志排错片段
                    if "!tail -f" in code_text or ("!ps aux" in code_text and "grep" in code_text):
                        current_code_lines = []
                        current_lang = ""
                        continue

                    code_text = _apply_code_transforms(code_text, token_override=token_override, routing_code=routing_code)

                    cells.append({
                        "title": current_title,
                        "lang": current_lang,
                        "code": code_text
                    })
            current_code_lines = []
            current_lang = ""
            continue

        if in_code_block:
            current_code_lines.append(line)

    return cells


def _extract_from_ipynb(
    ipynb_path: Path,
    token_override: Optional[str] = None,
    routing_code: Optional[str] = None
) -> List[Dict[str, Any]]:
    """从已有的 .ipynb 提取代码单元格"""
    with open(ipynb_path, "r", encoding="utf-8") as f:
        nb = json.load(f)

    cells = []
    idx = 1
    for c in nb.get("cells", []):
        if c.get("cell_type") == "code":
            src = "".join(c.get("source", [])).strip()
            if src:
                src = _apply_code_transforms(src, token_override=token_override, routing_code=routing_code)
                cells.append({
                    "title": f"步骤 {idx}",
                    "lang": "python",
                    "code": src
                })
                idx += 1
    return cells


def _extract_from_python(
    py_path: Path,
    token_override: Optional[str] = None,
    routing_code: Optional[str] = None
) -> List[Dict[str, Any]]:
    """从 Python 文件提取代码"""
    code = py_path.read_text(encoding="utf-8").strip()
    code = _apply_code_transforms(code, token_override=token_override, routing_code=routing_code)
    return [{
        "title": py_path.stem,
        "lang": "python",
        "code": code
    }]


def generate_ipynb_file(file_path: Path, output_ipynb: Optional[Path] = None, token_override: Optional[str] = None) -> Path:
    """
    根据给定的代码文件或 Markdown 文件生成标准的 Jupyter Notebook 文件。
    """
    file_path = resolve_code_file_path(str(file_path))
    cells_data = extract_code_cells(file_path, token_override=token_override)

    if output_ipynb is None:
        out_dir = config.BASE_DIR / "generated_notebooks"
        out_dir.mkdir(parents=True, exist_ok=True)
        output_ipynb = out_dir / f"{file_path.stem}_deploy.ipynb"

    output_ipynb.parent.mkdir(parents=True, exist_ok=True)

    import uuid
    notebook_cells = [
        {
            "cell_type": "markdown",
            "metadata": {"id": uuid.uuid4().hex[:12]},
            "source": [
                f"# 自动化部署笔记本: {file_path.stem}\n",
                f"源文件: `{file_path.name}`\n",
                "本笔记本由 Colab Auto Deploy 参数调度引擎自动生成并注入执行。\n"
            ]
        }
    ]

    for cell in cells_data:
        notebook_cells.append({
            "cell_type": "markdown",
            "metadata": {"id": uuid.uuid4().hex[:12]},
            "source": [f"### {cell['title']}\n"]
        })

        code_lines = [l + "\n" for l in cell["code"].splitlines()]
        if code_lines:
            code_lines[-1] = code_lines[-1].rstrip("\n")

        notebook_cells.append({
            "cell_type": "code",
            "execution_count": None,
            "metadata": {"id": uuid.uuid4().hex[:12]},
            "outputs": [],
            "source": code_lines
        })

    notebook_json = {
        "cells": notebook_cells,
        "metadata": {
            "accelerator": "GPU",
            "colab": {
                "name": file_path.stem,
                "provenance": [],
                "gpuType": "A100"
            },
            "kernelspec": {
                "display_name": "Python 3",
                "name": "python3"
            },
            "language_info": {
                "name": "python"
            }
        },
        "nbformat": 4,
        "nbformat_minor": 0
    }

    with open(output_ipynb, "w", encoding="utf-8") as f:
        json.dump(notebook_json, f, indent=2, ensure_ascii=False)

    return output_ipynb
