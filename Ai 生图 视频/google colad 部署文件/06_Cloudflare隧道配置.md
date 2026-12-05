# Colab + Cloudflare：skyai.help

域名 `skyai.help`。一块 A100 一条隧道、一个随机子域。不要把多台绑到同一个主机名，ComfyUI 会串台。

现有隧道可以继续自己用：

- 名称：`colab-comfy`
- ID：`004ed548-3e9a-43f3-a9f7-ac3c12ba2430`
- 根域：`skyai.help` → `http://127.0.0.1:8188`

## 1. 一块卡一条隧道

每台重复。下面用 `k7m2qx` 举例。

1. Zero Trust → 网络 → Tunnels → Create a tunnel → Cloudflared。名字填 `k7m2qx`。
2. 安装页选 Debian、64-bit。只复制 `cloudflared tunnel run --token` 后面 `eyJh` 开头的整串。不要在 Colab 里跑 `sudo cloudflared service install`。
3. 已发布应用程序 → 添加：
   - 子域名：`k7m2qx`
   - 域：`skyai.help`
   - 路径：空。删掉 `^/blog`
   - 类型：`HTTP`
   - URL：`127.0.0.1:8188`
   - 不要私有主机名，不要留 `localhost:8080`

保存后地址是 `https://k7m2qx.skyai.help`。DNS 自动写 CNAME。

10 台就 10 个随机子域、10 个 token。token 不能共用。

根域 `skyai.help` 留给自己。不要拿同一个主机名做负载均衡。

## 2. WebSockets

在域名页开，不在隧道页。开一次，所有子域共用。

1. [dash.cloudflare.com](https://dash.cloudflare.com) 选 **skyai.help**。不要进 Zero Trust。
2. 左侧 **网络**。
3. **WebSockets** 拨到开。

不开的话页面停在 Comfy 标志，控制台是 `net::ERR_CONNECTION_CLOSED`。

## 3. 令牌

安装页复制的是整行命令。Colab 只用 `--token` 后面那一串。

失效时日志是 `Unauthorized: Invalid tunnel secret`。回那条隧道的安装页点轮换令牌，换掉格子里的旧值。轮换后旧串立即作废。

现有 `colab-comfy` 的 token，只给 `skyai.help` 和加在这条隧道上的子域用：

```text
eyJhIjoiNWVkZTQ5NWI5MGIzYzUzZDQzNzQ5M2U1YzhjOTA3MjIiLCJ0IjoiMDA0ZWQ1NDgtM2U5YS00M2YzLWE5ZjctYWMzYzEyYmEyNDMwIiwicyI6Ik1qUm1NREZoTmpndFptRTBOQzAwTm1ReExXSmpaalV0WWpSaVptUmhZMkl5WmpNNFptVmxNak16WlRVdE56VTVNaTAwTkdFMExUa3pNMlV0WldReU0ySmtNemc1WW1NMSJ9
```

## 4. 启动格

先确认 `/content/ComfyUI/main.py` 在。两个参数必须放在 `run` 前面：

- `--no-autoupdate` 放后面会报 `flag provided but not defined: -no-autoupdate`
- `--protocol http2` 放后面同样无效。Colab 上不用 HTTP/2，WebSocket 会被掐断

用 `subprocess` 传参。不要用 `!cloudflared ... {token}`。

`token` 和最后的地址换成这一台的。

```python
%cd /content/ComfyUI
from google.colab.output import eval_js
import shutil, socket, time, subprocess, os

!fuser -k 8188/tcp > /dev/null 2>&1
!killall cloudflared > /dev/null 2>&1
!sleep 2

if not os.path.exists("/content/ComfyUI/main.py"):
    raise SystemExit("没有 main.py，先跑克隆那一格")

if not shutil.which("cloudflared"):
    !wget -q https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -O /usr/local/bin/cloudflared
    !chmod +x /usr/local/bin/cloudflared

token = "这一台的 eyJh 串"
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
print("Cloudflare 访问地址:", "https://k7m2qx.skyai.help/?frontend=classic" if ok else "还没连上 (隧道注册中...)")
try:
    colab_url = eval_js("google.colab.kernel.proxyPort(8188)")
    print("Colab 原生直连地址:", colab_url)
    print("Colab 原生直连 (经典前端):", colab_url + "?frontend=classic")
except Exception:
    pass
print("=" * 60)

# 启动 ComfyUI 并实时输出日志（日志直接实时打印在下方，同时写入 /content/comfy.log）
!python -u main.py --listen 0.0.0.0 --port 8188 --reserve-vram 4.0 --enable-cors-header 2>&1 | tee /content/comfy.log
```

打印出地址后，概述页应从非活动变成活动，活动副本大于 0。用无痕窗口打开。白屏用带 `?frontend=classic` 的地址。

> **日志输出说明**：
> - 运行上述命令后，单元格会保持运行并**实时流式输出日志**（包括节点加载、接收 Prompt、采样进度与报错详情）。
> - 若需要将其转入后台静默运行，可将最后一行替换为：
>   ```python
>   subprocess.Popen(["python", "main.py", "--listen", "0.0.0.0", "--port", "8188", "--reserve-vram", "4.0", "--enable-cors-header"], stdout=open("/content/comfy.log", "w"), stderr=subprocess.STDOUT)
>   ```

Colab 断了只重跑这一格。子域名和 token 不用换。不要执行 `killall python`。

## 5. 检查与日志监视

```python
# 1. 实时流式跟随日志（执行生图/生视频时实时监视进度，按停止按钮退出）
!tail -f /content/comfy.log

# 2. 查看进程与最新日志切片
!ls -l /content/ComfyUI/main.py
!ps aux | grep -E "main.py|cloudflared" | grep -v grep
!tail -n 40 /content/comfy.log
!tail -n 30 /content/cloudflared.log

# 3. 检索日志中的关键事件（提示词接收、节点执行、错误与异常）
!grep -E "ERROR|Exception|got prompt|Prompt executed" /content/comfy.log
```

接口是否通：

- `https://k7m2qx.skyai.help/system_stats`
- `https://k7m2qx.skyai.help/queue`

能出 JSON 就是隧道通了。页面仍停在标志，看浏览器 F12。

| 现象 | 处理 |
| --- | --- |
| `Connection refused`，一直等 8188 | Comfy 没起来。看 `comfy.log`，确认 `main.py` 在 |
| `Registered tunnel connection` | 已连上，开网页 |
| `Unauthorized: Invalid tunnel secret` | 轮换令牌，换格子里的串 |
| `flag provided but not defined: -no-autoupdate` | 把该参数挪到 `run` 前面 |
| Error 1033 | 连接器没注册，或路由仍是私有主机名 |
| 停在 Comfy 标志，`ERR_CONNECTION_CLOSED` | 启动格加 `--protocol http2`，域名页 WebSockets 打开 |
| 只有 `/blog` 能进 | 发布页路径里的 `^/blog` 删掉 |
| `/user.css` 404 | 可忽略 |
