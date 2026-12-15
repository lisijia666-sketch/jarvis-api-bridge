# Jarvis API Bridge（xblack API 代理）

公开仓库：https://github.com/lisijia666-sketch/jarvis-api-bridge

本仓库把 **OpenAI Chat Completions** 客户端，接到只提供 **Responses API**（并且强制流式）的上游。

WorkBuddy 以及绝大多数 OpenAI 兼容客户端请求的是：

```text
POST /v1/chat/completions
```

部分中转站 / 上游只接受：

```text
POST /v1/responses
Accept: text/event-stream
```

本项目在本机 `127.0.0.1:8765` 开一个兼容入口。客户端仍按 Chat Completions 说话；桥接层翻译成 Responses、把上游 SSE 再翻译回 Chat Completions 的 JSON 或 SSE，包括普通文本和 `tool_calls`。

仓库同时开源两套实现：

| 实现 | 入口 | 适用场景 |
| --- | --- | --- |
| 原生 C++ 窗口程序 | `jarvis_launcher.cpp` + `build.bat` | 不想装 Python，双击启动、改上游地址、复制 Base URL |
| Python 代理 | `启动Jarvis代理.bat` / `jarvis_proxy.py` / `api_bridge.py` | 方便改协议、换配置、探测上游能力 |

许可证为 [MIT](LICENSE)，版权声明为 xblack（2026）。

## 它具体做什么

桥接层做四件事：

1. 在本机监听 `http://127.0.0.1:8765`。
2. 对外提供 OpenAI 风格接口：
   - `GET /v1/models`
   - `POST /v1/chat/completions`（流式和非流式）
   - `POST /v1/responses`（透传调试）
3. 把 Chat Completions 请求体转成 Responses 请求体：
   - `messages` → `input`
   - `tools[].function` → Responses 的扁平 `tools`
   - assistant 的 `tool_calls` → `function_call`
   - role `tool` → `function_call_output`
   - `max_tokens` / `max_completion_tokens` → `max_output_tokens`
   - `reasoning_effort` → `reasoning.effort`
   - 多模态 `image_url` → `input_image`
4. 把上游 SSE 事件转回客户端认识的格式：
   - `response.output_text.delta` → `choices[0].delta.content`
   - `response.output_item.added`（function_call）和 `response.function_call_arguments.delta` → `tool_calls`
   - `response.completed` 的 `input_tokens` / `output_tokens` → `usage`

上游请求始终带 `stream: true`。客户端如果要求非流式，桥接层会先收完整事件，再一次性返回 `chat.completion` 对象。

默认模型列表（C++ 和 `jarvis_proxy.py` 写死，可配置版本在 `config.example.json`）：

- `gpt-6.1-sol`
- `gpt-6-astra`
- `gpt-6.3-astra`

## 仓库里有什么

```text
.
├── jarvis_launcher.cpp      # C++ 实现：Win32 窗口 + 本机 HTTP 代理
├── jarvis_launcher.rc       # 版本信息资源
├── build.bat                # 用 Visual Studio MSVC 编译 C++ 程序
├── 启动Jarvis代理.bat       # 一键启动 Python 版 jarvis_proxy.py
├── jarvis_proxy.py          # Python 固定上游实现
├── api_bridge.py            # Python 可配置实现（读 config.json）
├── probe_api.py             # 探测上游到底是 Chat Completions 还是 Responses
├── config.example.json      # api_bridge.py 的配置样例
├── key.txt.example          # API Key 文件样例
├── upstream.txt.example     # C++ 版上游地址样例
├── LICENSE
└── README.md
```

不会提交这些本地文件：

- `key.txt`（真实 API Key）
- `config.json`（可能含 key）
- `upstream.txt`（本机当前上游）
- `*.exe` / `*.obj` / `*.res` 等编译产物

请把 `key.txt.example` 复制为 `key.txt`，把真正的密钥写进去。不要把密钥写进 README、提交记录或 issue。

## 客户端怎么接

以 WorkBuddy 或其他 OpenAI 兼容客户端为例：

1. 先启动本仓库的桥接服务（C++ 或 Python 均可）。
2. 把自定义模型的 **Base URL** 填成：

   ```text
   http://127.0.0.1:8765/v1
   ```

3. 模型名填上游真正提供的 id，例如 `gpt-6.1-sol`。
4. API Key 填上游给你的 key。多数客户端会把这个 key 放到 `Authorization: Bearer ...` 里发到本机；当前实现**读取的是本机 `key.txt` / 环境变量**，再拿去请求上游。客户端侧的 key 字段可以随便填一个占位，真正生效的是桥接程序目录里的密钥。

桥接窗口里的「复制 Base URL」按钮复制的就是 `http://127.0.0.1:8765/v1`。

## 准备密钥和上游

在程序同一目录放置：

```text
key.txt
```

内容只有一行 API Key，例如：

```text
sk-replace-with-your-own-key
```

C++ 版还会读 `upstream.txt`。没有这个文件时，默认上游是：

```text
https://jarvisai.to/v1/responses
```

`upstream.txt` 需要写完整的 http/https URL。路径若只写到 `/v1`，程序会自动补成 `/v1/responses`。

Python 固定版 `jarvis_proxy.py` 的上游写在源码常量 `UPSTREAM` 里，默认同样是 `https://jarvisai.to/v1/responses`。密钥优先读环境变量 `JARVIS_API_KEY`，没有再读旁边的 `key.txt`。

可配置 Python 版用 `config.json`（从 `config.example.json` 复制）：

```json
{
  "upstream": "https://example.com/v1/responses",
  "models": ["gpt-6.1-sol", "gpt-6-astra", "gpt-6.3-astra"],
  "key_env": "JARVIS_API_KEY",
  "port": 8765,
  "host": "127.0.0.1",
  "default_model": "gpt-6.1-sol"
}
```

密钥解析顺序：`key_env` 指出的环境变量 → `config.json` 里的 `key` 字段 → 同目录 `key.txt`。

## 用法一：C++ 原生程序（推荐给不想装 Python 的环境）

### 环境

- Windows
- Visual Studio，并安装 **使用 C++ 的桌面开发** 工作负载（需要 MSVC x64 工具集和 `rc.exe`）
- 本机已能访问上游 HTTPS 接口（走系统代理 / WinHTTP）

### 编译

在仓库根目录运行：

```bat
build.bat
```

脚本会：

1. 用 `vswhere` 找最新的 Visual Studio。
2. 调用 `vcvars64.bat`。
3. 编译 `jarvis_launcher.rc` → `jarvis_launcher.res`。
4. 用 C++17、Unicode、`/O2` 编译 `jarvis_launcher.cpp`，链接 `Winhttp.lib` 和 `Ws2_32.lib`。
5. 输出 `jarvis-bridge.exe`。

手工等价命令（已进入 x64 开发者环境时）：

```bat
rc /nologo /fo jarvis_launcher.res jarvis_launcher.rc
cl /nologo /EHsc /std:c++17 /O2 /utf-8 /W3 /DUNICODE /D_UNICODE jarvis_launcher.cpp jarvis_launcher.res /Fe:jarvis-bridge.exe /link /SUBSYSTEM:WINDOWS Winhttp.lib Ws2_32.lib
```

编译成功后，把 `jarvis-bridge.exe`、`key.txt`、可选的 `upstream.txt` 放在同一目录。

### 运行

直接双击 `jarvis-bridge.exe`。窗口标题是 **xblack API 代理**，提供：

- 中转站接口地址输入框
- 启动代理 / 停止代理
- 复制 Base URL
- 状态：是否已监听 `http://127.0.0.1:8765/v1`

启动时会把输入框里的地址写入 `upstream.txt`，再以 `--server` 拉起无窗口子进程。子进程才是真正的 HTTP 服务。关闭窗口时可以选择停止代理，或让代理继续在后台跑。

子进程用 Job Object 绑定到窗口进程：正常关窗口会一起结束；选择「否」继续运行时，会先解除 Kill-on-Job-Close，再脱离。

### C++ 实现要点

- 自带一份很小的 JSON 解析/序列化，不依赖第三方库。
- 本地 HTTP 用 Winsock，只绑定 `127.0.0.1:8765`。
- 上游请求用 WinHTTP，UA 为 `Mozilla/5.0 ... JarvisBridge/1.0`。
- CORS 头允许本机网页客户端跨源访问。
- 日志走 `OutputDebugStringA`，可用 DebugView 查看 `[Jarvis] ...`。

## 用法二：Python + BAT

### 环境

- Windows
- Python 3（`python` 能在 PATH 里找到）
- `curl.exe`（Windows 10/11 自带）。Python 版不用 urllib 直连上游，因为部分站点的 Cloudflare 会拦 Python 的 TLS 指纹。

### 启动固定上游版

```bat
启动Jarvis代理.bat
```

等价于：

```bat
python jarvis_proxy.py --port 8765
```

保持这个窗口开着。停止时按 `Ctrl+C`。

也可以显式给密钥：

```bat
set JARVIS_API_KEY=sk-your-key
python jarvis_proxy.py --port 8765 --host 127.0.0.1
```

### 启动可配置版

```bat
copy config.example.json config.json
python api_bridge.py --config config.json
```

`api_bridge.py` 对空响应 / 非 SSE 会重试最多 3 次，间隔 0.5 秒，用来扛中转站或 CDN 抖动。

## 探测未知上游：`probe_api.py`

换一家中转站时，先看它到底吃哪套协议：

```bat
python probe_api.py --base-url https://example.com/v1 --key sk-your-key
```

探测顺序：

1. `GET {base}/models`
2. `POST {base}/chat/completions`（非流式，内容为 `Reply with exactly: OK`）
3. `POST {base}/responses`（强制 `stream: true`）

结论：

- Chat Completions 直接可用：客户端 Base URL 填这家上游即可，不必开桥。
- 只有 Responses SSE：用 `api_bridge.py`，把 `upstream` 配成 `{base}/responses`。
- 返回 HTML：多半被 Cloudflare 拦了。

## 协议对照

Chat Completions 请求大致变成：

```json
{
  "model": "gpt-6.1-sol",
  "messages": [
    {"role": "user", "content": "hello"}
  ],
  "tools": [
    {
      "type": "function",
      "function": {
        "name": "search",
        "description": "...",
        "parameters": {}
      }
    }
  ],
  "stream": true
}
```

上游实际发出：

```json
{
  "model": "gpt-6.1-sol",
  "input": [
    {"role": "user", "content": "hello"}
  ],
  "tools": [
    {
      "type": "function",
      "name": "search",
      "description": "...",
      "parameters": {}
    }
  ],
  "stream": true
}
```

流式返回给客户端时，每个 chunk 仍是：

```text
data: {"id":"chatcmpl-...","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"..."},"finish_reason":null}]}
```

结束时补：

```text
data: [DONE]
```

## 本机接口一览

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| `GET` | `/`、`/v1`、`/v1/models` | 返回模型列表 |
| `POST` | `/v1/chat/completions` | 主路径：翻译后转发，再翻译回来 |
| `POST` | `/v1/responses` | 强制流式，尽量原样转上游 SSE（调试用） |
| `OPTIONS` | 任意 | CORS 预检，204 |

服务只监听本机回环地址，默认端口 `8765`。

## 已知边界

- C++ 版端口、绑定地址、模型列表写在源码里，改端口需要改 `jarvis_launcher.cpp` 后重新编译。
- C++ 版的流式响应是「先把上游收完，再一次性写成 Chat Completions SSE」。Python 版会在上游每个 delta 到达时立刻转发出去。
- `jarvis_proxy.py` 的上游 URL 是源码常量；换站请改源码或改用 `api_bridge.py`。
- 密钥文件大于 64 KiB 时，C++ 版会拒绝读取。
- 没有附带自动化测试套件。验证方式是：启动桥 → 客户端指向 `http://127.0.0.1:8765/v1` → 发一条带或不带 tools 的对话。
- 编译产物和本机 `key.txt` 不进 Git。本地若已有旧的 `Jarvis代理*.exe`，那是以前编出来的文件，不是仓库跟踪内容。

## 备份关系

GitHub 上的这份仓库是当前公开源码。本机工作副本改完以后，需要再 `git commit` / `git push` 才会出现在远端；两边不会自动同步。
