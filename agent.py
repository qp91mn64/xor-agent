"""Agent 主循环：DeepSeek function calling，驱动 AI 为 XOR 画布逐格选择图案参数。

用法：
    python agent.py               默认参数（日志始终记录模型思考/工具调用/输出）
    python agent.py --seed 5      种子区域值（默认 0）
    python agent.py --rounds 30   最多循环次数（默认 30）
    python agent.py --port 8765   可视化端口（默认固定 8765，被占时自动 fallback 随机）
    python agent.py --no-open     不自动打开浏览器
    python agent.py --help        查看帮助

设计见 TECH_DESIGN.md。主循环骨架复用 test-agent 的 minimal-agent（MIT）。
"""

import argparse
import json
import os
import posixpath
import queue
import socketserver
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler
from types import SimpleNamespace

from dotenv import load_dotenv
from openai import OpenAI

import pattern_desc
import theme
import tools
import xor_world
from logger import (
    get_log_filename,
    get_reasoning_content,
    log_model_response,
    log_tool_call,
    write_log,
)

MODEL = "deepseek-flash"

# 终止条件（TECH_DESIGN.md）
MAX_LOOPS = 30          # 一次循环 = 一次 API 请求
MAX_TOOL_CALLS = 240    # 工具调用总数上限（含 set_region / view_region / evaluate）
MAX_INVALID = 3         # 连续无效点击（越界/超范围/种子区域）
# 不设总点击上限：同一区域最多设定 3 次（xor_world.MAX_SET_PER_REGION，含首次+2 次调整），
# 点击总数自然被它和工具调用上限约束。原来"总点击 64 次"与"允许调整"相冲突：重复点击吃掉
# 预算，64 次点击只覆盖 61 格就提前终止（见 context-log/2026-10-17_重复点击提前终止.md）。

# 固定默认端口：避开 8123（Home Assistant 默认端口）等知名端口；被占时自动 fallback 随机。
# Windows 端口复用坑：必须用 allow_reuse_address=False（见 context-log/2026-08-06_allow-reuse-address-port-reuse.md），
# 否则 ThreadingHTTPServer 会与占用者"共存绑定"同一端口，fallback 永不触发。
DEFAULT_PORT = 8765

# 服务根目录固定为脚本所在目录（不依赖 cwd），防止从系统盘启动时暴露目录内容；
# 运行产物（快照/实时思考/日志）也一律相对 BASE，否则从别处启动时 .env 找不到、web 轮询 /output/ 404
BASE = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = os.path.join(BASE, "output")

# 每次运行一个独立文件夹 output/<时间戳>/（秒精度 %Y%m%d_%H%M%S，与日志命名同款；
# 同秒冲突自动加字母 a/b/…）：历史运行不被覆盖。web 仍轮询固定 URL（/output/state.json、
# /output/reasoning_live.json），由 HTTP 层映射到当前运行文件夹（见 _Handler.do_GET）。
RUN_ID = None          # 当前运行文件夹名，如 20260901_072315
RUN_DIR = None         # 当前运行文件夹完整路径
REASONING_LIVE = None  # 当前运行文件夹内的实时思考中间文件（流式等待期间 web 轮询显示，本轮结束删除）


def _next_letter(letters):
    """字母后缀递增："" → a → … → z → aa → ab…（双射 base-26；z 之后接 aa，实际达不到）"""
    if not letters:
        return "a"
    s = list(letters)
    i = len(s) - 1
    while i >= 0:
        if s[i] < "z":
            s[i] = chr(ord(s[i]) + 1)
            return "".join(s)
        s[i] = "a"
        i -= 1
    return "a" + "".join(s)


def init_run_dir():
    """创建本次运行的 output/<时间戳>/ 文件夹并返回路径（进程内幂等，重复调用返回同一路径）。

    秒精度时间戳 + 冲突时加字母后缀：两个进程同秒启动（如 agent.py 与 sim_agent.py 同开）时，
    后到者发现文件夹已存在就加字母重试，保证每个进程拿到唯一文件夹。
    用 makedirs 而非 mkdir：全新检出（output/ 尚未生成）时一并补建父目录。
    """
    global RUN_ID, RUN_DIR, REASONING_LIVE
    if RUN_DIR is not None:
        return RUN_DIR
    base = datetime.now().strftime("%Y%m%d_%H%M%S")
    suffix = ""
    while True:
        run_id = base + suffix
        path = os.path.join(OUT_ROOT, run_id)
        if os.path.exists(path):
            suffix = _next_letter(suffix)
            continue
        os.makedirs(path, exist_ok=True)
        RUN_ID, RUN_DIR = run_id, path
        REASONING_LIVE = os.path.join(path, "reasoning_live.json")
        return RUN_DIR

# --- SSE 长连接推送（实时可视化主通道） ---
# EventSource 单向推送：思考 delta / 快照更新到达即推给浏览器，前端无需高频轮询。
# 每个连接一个队列，广播时只保留最新事件（快照语义，丢弃中间版本无妨）。
_sse_lock = threading.Lock()
_sse_clients = set()  # {queue.Queue}
# 页面最近一次取 /output/state.json 的时间：运行结束前据此等页面拿到最终快照。
# 只用于“有页面在轮询”的判断，没有页面时不会拖慢退出。
_state_fetch_seen = False
_last_state_fetch = 0.0


def _sse_broadcast(event, data):
    """向所有 SSE 连接广播一个事件；data 会 json 序列化（单行，无裸换行，SSE data 行安全）"""
    payload = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    with _sse_lock:
        for q in list(_sse_clients):
            try:
                q.get_nowait()  # 丢弃旧事件，只留最新
            except queue.Empty:
                pass
            q.put_nowait(payload)


def build_system_prompt(seed_value, seed_index):
    return f"""你是一个数字艺术家，正在为一幅 512×512 的 XOR 图案画布选择参数。画布分为 8×8=64 个区域，每区一个参数值 a（整数，-64..63），该值决定区域内的图案。

{pattern_desc.pattern_doc()}

任务：
- 区域 {seed_index}（种子区域）已固定为 {seed_value}，不可修改。
- 请用 set_region 工具为其余 63 个区域逐一选择参数值（一次点击一个区域）。
- 可随时用 view_region 查看某区域当前值与图案描述，用 evaluate 查看整幅画布的进度。
- 每个非种子区域最多设定 3 次（含首次，即还能调整 2 次），用尽后该区域不再修改；调整会覆盖旧值。请把次数用在真正需要纠正的格子上。

目标：
- 把整幅画布当作你的作品来设计：先想清楚每块区域要什么图案，再选择能画出该图案的参数值。
- 设定后用 view_region 核对实际图案与你的意图是否一致，不一致就调整。
- 每个非种子区域都要被你点击设定过：未点击的区域默认纯黑、视为未处理。刻意选用 a=0（纯黑）作为图案是允许的，但要显式点击设定。
- 建议先 evaluate 了解初始状态，再规划点击顺序。

结束：当画布已足够好或工具调用次数将尽时，直接输出最终总结（不再调用工具）。
最终总结必须以下面三行开头，缺一不可（不要加粗、不要加书名号）：
{theme.FORMAT_HINT}
空一行后，再写详细设计说明（构图、分区、明暗、种子区域的用法等，长度不限）。"""


def get_api_key_or_none():
    """从 BASE/.env 读取 API 密钥（不依赖 cwd）；未配置返回 None。
    重复调用会重读 .env：支持运行中补配密钥后热加载（等待配置逻辑依赖此行为）。"""
    load_dotenv(os.path.join(BASE, ".env"))
    return os.getenv("DEEPSEEK_API_KEY") or None


def assistant_message(msg):
    """把 API 返回的 assistant 消息转成可回填到 messages 的字典（兼容 SDK 对象与流式 SimpleNamespace）"""
    m = {"role": "assistant", "content": msg.content or ""}
    # 官方文档要求：思考模式下工具调用轮次必须回传 reasoning_content，否则 API 返回 400。
    # 2026-08-03 实测（deepseek-v4-flash 0731）未触发 400，保留回传作为防御。
    reasoning = getattr(msg, "reasoning_content", None)
    if reasoning:
        m["reasoning_content"] = reasoning
    if msg.tool_calls:
        m["tool_calls"] = [
            {
                "id": tc.id,
                "type": getattr(tc, "type", "function"),
                "function": {"name": tc.function.name, "arguments": tc.function.arguments},
            }
            for tc in msg.tool_calls
        ]
    return m


def write_reasoning_live(round_id, reasoning):
    """原子写运行文件夹内 reasoning_live.json（web 兜底轮询显示实时思考）并 SSE 推送；文件不存在时 web 隐藏该面板"""
    try:
        init_run_dir()
        payload = json.dumps({"round": round_id, "reasoning": reasoning}, ensure_ascii=False)
        tmp = REASONING_LIVE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, REASONING_LIVE)
        _sse_broadcast("reasoning", {"round": round_id, "reasoning": reasoning})
    except OSError:
        pass


def clear_reasoning_live():
    if REASONING_LIVE is not None:  # 运行文件夹尚未建立（从未快照/写思考）时无需清理
        try:
            os.remove(REASONING_LIVE)
        except OSError:
            pass
    _sse_broadcast("reasoning", {"round": -1, "reasoning": ""})


def chat_stream(client, messages, round_id, use_tools=True, live=True, verbose=True):
    """流式调用并累积 delta（思考/正文/工具调用），返回 SimpleNamespace 形式的 msg。

    思考增量实时打印到控制台，并写入 reasoning_live.json 供 web 轮询。
    流式传输本身不改变 token 计费（仅传输方式不同），无额外成本。

    use_tools=False：主题补录用，不把工具清单发给模型，避免它又去调工具。
    live=False：补录不写 reasoning_live、不推 SSE，避免时间线多出一轮。
    verbose=False：补录不在控制台打印思考/换行。
    """
    request = {"model": MODEL, "messages": messages, "stream": True}
    if use_tools:
        request["tools"] = tools.TOOLS
    stream = client.chat.completions.create(**request)
    content = ""
    reasoning = ""
    model = None  # API 返回的模型别名（流式每个 chunk 都带，取第一个非空值；只有别名，没有版本号）
    tool_acc = {}  # tool_call index -> {"id","name","arguments"}
    last_live = 0.0  # 最近一次写 reasoning_live 的时间：真实流每秒几十个 delta，限到 20 次/秒
    for chunk in stream:
        if getattr(chunk, "model", None):
            model = chunk.model
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if not delta:
            continue
        r = getattr(delta, "reasoning_content", None)
        if r:
            reasoning += r
            if verbose:
                print(r, end="", flush=True)
            now = time.monotonic()
            if live and now - last_live >= 0.05:
                write_reasoning_live(round_id, reasoning)
                last_live = now
        if delta.content:
            content += delta.content
        if getattr(delta, "tool_calls", None):
            for tc in delta.tool_calls:
                acc = tool_acc.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    acc["id"] = tc.id
                if tc.function:
                    if tc.function.name:
                        acc["name"] = tc.function.name
                    if tc.function.arguments:
                        acc["arguments"] += tc.function.arguments
    if verbose:
        print()  # 思考（若有）结束换行；无思考时也换行，避免与后续输出粘连
    if reasoning and live:
        # 兜底写：流式结束确保 reasoning_live.json 含本轮完整思考。
        # 若 API 一次性返回 reasoning（非增量 delta），上面的增量写只发生在最后一瞬，
        # web 3 秒轮询可能错过写入窗口；此处兜底保证文件必有内容（下一轮覆盖或结束清除）。
        write_reasoning_live(round_id, reasoning)
    tool_calls = [
        SimpleNamespace(
            id=tool_acc[i]["id"], type="function",
            function=SimpleNamespace(name=tool_acc[i]["name"], arguments=tool_acc[i]["arguments"]),
        )
        for i in sorted(tool_acc)
    ]
    return SimpleNamespace(
        content=content or None,
        reasoning_content=reasoning or None,
        tool_calls=tool_calls or None,
        model=model,
    )


def _repair_theme(client, final_content, fallback, log_file):
    """最终总结没有完整主题抬头时，补录一次（不占轮次、不写实时思考）。

    只带“最终总结 + 补录要求”两条，不回放整段工具对话/几万字思考：补录是收尾后的
    元数据请求，不该为了一次主题再付一遍完整上下文的输入 token。
    返回补录解析结果；补录失败/仍不完整时退回已有部分（可能只有 name，也可能 None）。
    """
    write_log("最终总结未给出完整主题，补录一次", log_file)
    repair_messages = [
        {"role": "system", "content": "你是数字艺术家。根据上一条最终总结补一条主题信息，只输出要求的三行。"},
        {"role": "assistant", "content": final_content},
        {"role": "user", "content": theme.REPAIR_PROMPT},
    ]
    try:
        msg = chat_stream(
            client,
            repair_messages,
            0,
            use_tools=False,
            live=False,
            verbose=False,
        )
    except Exception as exc:
        write_log(f"主题补录失败（{type(exc).__name__}），使用已解析部分", log_file)
        return fallback
    content = msg.content or ""
    write_log(f"主题补录输出: {content}", log_file)
    parsed = theme.parse_theme(content)
    if parsed and parsed.get("name") and parsed.get("meaning"):
        return parsed
    return parsed or fallback


def _is_sensitive_path(path):
    """拒绝敏感文件：点文件（.env 等）、*.log、探针/临时脚本——防止密钥/日志被本机 HTTP 下载"""
    name = path.split("?")[0].lstrip("/")
    for part in name.split("/"):
        low = part.lower()
        if low.startswith(".") or low.endswith(".log"):
            return True
        if low.startswith("probe_") or low.startswith("_"):
            return True
    return False


class _Handler(SimpleHTTPRequestHandler):
    """最小暴露：只放行 web/ 与 output/ 两个子目录的文件（/ 映射到 /web/index.html），其余一律 404；目录请求也 404，避免列目录枚举文件"""
    # HTTP/1.1：SSE 长连接必需（HTTP/1.0 无标准 keep-alive 流）；静态响应均带 Content-Length，兼容连接复用
    protocol_version = "HTTP/1.1"

    # 字体 MIME：Windows 注册表不认 woff2/ttf，mimetypes 会退回 application/octet-stream，
    # Chromium 会拒绝加载 @font-face，页面静默回退系统字体（2026-11-27 实测，见 context-log）。
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".ttf": "font/ttf",
        ".otf": "font/otf",
    }

    def __init__(self, *args, directory=None, **kwargs):
        super().__init__(*args, directory=directory, **kwargs)

    def do_GET(self):
        # 先解码再规范化路径再检查：URL 编码的路径穿越（%2e%2e=..、%2eenv=.env）可绕过
        # 未解码路径上的白名单与敏感检查，translate_path 解码 normpath 后落到根目录文件
        # （实测可下载 .env 与 agent.py 源码，见 context-log/2026-08-22_HTTP路径穿越密钥泄露.md）
        global _state_fetch_seen, _last_state_fetch
        raw = urllib.parse.unquote(self.path.split("?")[0])
        if raw == "/events":
            self._serve_sse()
            return
        if raw.endswith("/") and raw != "/":  # 目录请求一律 404（含编码的 /web/%2e%2e/ 等）
            self.send_error(404)
            return
        path = posixpath.normpath(raw)
        # 拒绝控制字符（空字节 %00、CR/LF 等）：文件系统不接受，且实测 %00 会让服务器异常断连而非 404
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
            self.send_error(404)
            return
        if _is_sensitive_path(path):
            self.send_error(404)
            return
        if path == "/output/state.json":
            # 页面轮询的 state 直接取内存里的权威状态，不读 output/<运行ID>/state.json：
            # 写档案与读页面并发时，Windows 上 os.replace 会因文件被读打开而失败；
            # 返回内存快照既没有半个 JSON，也不会与写文件抢锁。
            _state_fetch_seen = True
            _last_state_fetch = time.monotonic()
            self._serve_state_json()
            return
        if path in ("/", "/index.html"):
            path = "/web/index.html"
            self.path = path
        # 固定 URL → 当前运行文件夹：web 只轮询 /output/reasoning_live.json（state 走内存），
        # 实际文件落在 output/<运行ID>/ 下（每次运行独立文件夹，历史不覆盖）；RUN_ID 未建立时
        # 原样走白名单（output/ 根下无该文件 → 404，等价于"运行尚未开始"）
        if path == "/output/reasoning_live.json" and RUN_ID:
            self.path = f"/output/{RUN_ID}/{path.rsplit('/', 1)[-1]}"
            path = self.path
        # 白名单：只有 /web/ 与 /output/ 前缀可达（规范化后，../ 已消解）
        if not (path.startswith("/web/") or path.startswith("/output/")):
            self.send_error(404)
            return
        if path.endswith(".html"):
            # 页面禁用缓存：浏览器缓存旧版 HTML 会让前端修复不生效（实测多次踩坑），
            # 重新导航/刷新页面必须拿到最新版；测试页（layout_*.html）同样适用
            full = self.translate_path(self.path)
            if not os.path.isfile(full):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(os.path.getsize(full)))
            self.end_headers()
            with open(full, "rb") as f:
                self.wfile.write(f.read())
            return
        super().do_GET()

    def _serve_state_json(self):
        """把内存里的 xor_world.state 序列化返回（页面轮询用）。

        不读 output/<运行ID>/state.json：写档案与页面读并发时，Windows 上原子替换会
        因文件被读打开而失败；内存快照也不会有半个 JSON。state 顶层键固定，列表追加
        在 GIL 下是原子的，序列化拿到的是某个一致瞬间。
        """
        payload = json.dumps(xor_world.state, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _serve_sse(self):
        """SSE 长连接：浏览器 EventSource 订阅，接收 reasoning（思考增量）与 state（快照）事件。
        每连接一个队列 + 专用线程阻塞消费；空闲 15s 发注释心跳保活。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        q = queue.Queue()
        with _sse_lock:
            _sse_clients.add(q)
        try:
            while True:
                try:
                    payload = q.get(timeout=15)
                except queue.Empty:
                    payload = ": heartbeat\n\n"  # 空闲保活，防中间层/浏览器超时
                try:
                    self.wfile.write(payload.encode("utf-8"))
                    self.wfile.flush()
                except OSError:
                    break  # 浏览器刷新/关闭连接，正常退出
        finally:
            with _sse_lock:
                _sse_clients.discard(q)

    def log_message(self, *args):
        pass  # 静默访问日志


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = False  # Windows 端口复用坑：固定端口 fallback 必须（见常量区注释）
    daemon_threads = True  # SSE 长连接线程随进程退出，否则 main 结束后脚本挂住不退出

    def handle_error(self, request, client_address):
        """浏览器在响应中途关闭/刷新连接（WinError 10053/10054、BrokenPipe）属正常现象，
        不打印 traceback 刷屏；其余异常仍按默认处理（见 context-log/2026-08-06_HTTP连接中止刷屏修复）"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def start_server(root, port=0):
    """启动 stdlib HTTP 服务（后台线程），返回 (httpd, 实际端口)；端口被占时返回 (None, None)"""
    global _state_fetch_seen, _last_state_fetch
    _state_fetch_seen = False
    _last_state_fetch = 0.0
    handler = partial(_Handler, directory=root)
    try:
        httpd = _Server(("127.0.0.1", port), handler)
    except OSError:
        return None, None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def parse_args():
    p = argparse.ArgumentParser(description="XOR 画布选图案 Agent")
    p.add_argument("--seed", type=int, default=0, help="种子区域值（默认 0）")
    p.add_argument("--seed-index", type=int, default=0, help="种子区域编号 0-63（默认 0）")
    p.add_argument("--rounds", type=int, default=MAX_LOOPS, help=f"最多循环次数（默认 {MAX_LOOPS}）")
    p.add_argument("--port", type=int, default=DEFAULT_PORT,
                   help=f"可视化端口，0=随机（默认固定 {DEFAULT_PORT}，被占时自动 fallback 随机）")
    p.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    return p.parse_args()


def snap():
    """快照到当前运行文件夹（output/<时间戳>/state.json）+ SSE 广播 state（web 实时收到更新，无需轮询等文件）"""
    xor_world.snapshot(out_dir=init_run_dir())
    _sse_broadcast("state", xor_world.state)


def wait_for_final_state_delivery(ready_time, max_wait=4.0):
    """最终快照写完后，等页面真正取走它，再让进程退出。

    背景：页面每 3 秒轮询一次；主循环结束到进程退出不到 0.1 秒，最后一次轮询
    大概率还停在“运行中”，最终一轮和主题就再也到不了页面（2026-11-25 实测）。
    SSE 只是入队、由守护线程写出，进程退出也会把它带走，所以先给 SSE 0.5 秒刷出；
    有轮询页面时再等它取一次（ready_time 之后），最多 max_wait 秒。
    没有页面请求过 state.json 时直接返回，不拖慢无浏览器/CI 运行。
    """
    with _sse_lock:
        has_sse = bool(_sse_clients)
    if has_sse:
        time.sleep(0.5)
    if not _state_fetch_seen or time.monotonic() - _last_state_fetch > 15:
        return
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        if _last_state_fetch >= ready_time:
            return
        time.sleep(0.1)


def main():
    args = parse_args()
    # .env 需在 get_api_key() 前加载（原 load_dotenv 在 get_api_key 内调用，晚于此处导致 .env 里的密钥读不到）
    load_dotenv(os.path.join(BASE, ".env"))  # 密钥等仍走 .env→os.environ（默认不覆盖已有环境变量）

    # 建立本次运行文件夹（output/<时间戳>/，见 init_run_dir）：HTTP 固定 URL 映射依赖 RUN_ID，
    # 且文件夹一旦建立即不随运行状态变化，无密钥等待期也算一次运行。日志也写进该文件夹，
    # 一次运行的产物（state.json / state.png / reasoning_live.json / 日志）在同一目录。
    init_run_dir()
    log_file = os.path.join(RUN_DIR, get_log_filename("xor_agent"))
    # 日志始终记录模型思考/工具调用/输出（详细日志为默认，见 logger.log_model_response）

    xor_world.init(seed_value=args.seed, seed_index=args.seed_index)
    write_log(f"种子: 区域 {args.seed_index} = {args.seed}", log_file)
    write_log("画布: 8×8 区域，每区参数 -64..63；种子区域锁定不可修改", log_file)

    # 实时可视化 HTTP 服务（stdlib，无框架）：固定端口，被占时 fallback 随机；自动打开浏览器
    httpd, port = start_server(BASE, args.port)
    if httpd is None:
        write_log(f"端口 {args.port} 被占用，fallback 到随机端口", log_file)
        httpd, port = start_server(BASE, 0)
    if httpd is None:
        raise SystemExit("错误：无法启动 HTTP 服务")
    url = f"http://127.0.0.1:{port}/"
    write_log(f"实时可视化: {url}", log_file)
    if not args.no_open:
        opened = webbrowser.open(url)
        write_log(f"自动打开浏览器（--no-open 可关闭）：{'成功' if opened else '失败'}", log_file)

    snap()  # 初始快照

    # 无密钥不退出：服务已启动，网页显示配置引导，后台轮询 .env，检测到密钥后自动开始。
    # 不能在这里直接 SystemExit：进程退出会杀死服务线程，浏览器只剩一个连不上的死页面（原 bug 根因）。
    api_key = get_api_key_or_none()
    if api_key is None:
        xor_world.state["status"] = "no_key"
        snap()
        write_log("未找到 DEEPSEEK_API_KEY：进入等待配置状态（网页显示配置引导，配置后自动续跑，无需重启）", log_file)
        print("未找到 DEEPSEEK_API_KEY：网页已显示配置引导。将 env.example 复制为 .env 并填写密钥，保存后自动继续。")
        while api_key is None:
            time.sleep(2)
            api_key = get_api_key_or_none()
        write_log("检测到 DEEPSEEK_API_KEY，自动开始运行", log_file)
        xor_world.state["status"] = "running"
        snap()

    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
    # 只显示 API 的模型别名（deepseek-flash）：响应里没有版本字段，精确版本只在官方更新日志/价格页，
    # 写死版本号会静默过期。首次响应的 model 字段若与请求名不同，再按 API 返回更新（见下方主循环）。
    xor_world.state["model"] = MODEL
    write_log(f"模型: {MODEL}", log_file)
    write_log("提示: 模型名称不等于精确版本；精确版本请查阅模型提供商的说明文档", log_file)
    snap()
    messages = [{"role": "system", "content": build_system_prompt(args.seed, args.seed_index)}]

    tool_call_count = 0
    consecutive_invalid = 0
    reason = ""

    loops = 0  # --rounds 0 时 for 循环不执行，避免统计日志引用未定义变量
    msg = None       # 本轮模型返回；API 失败时保持 None（finally 里据此跳过本轮落盘）
    reasoning = ""
    round_calls = []  # 本轮工具调用（按调用顺序）[{name, args, result}]，落进 state.rounds[].calls
    for loops in range(1, args.rounds + 1):
        try:  # try 块覆盖整轮：本轮思考/正文/工具统计在 finally 里统一落盘
            write_log(f"--- 第 {loops} 次循环 ---", log_file)
            print(f"[请求模型 第{loops}次] ", end="", flush=True)
            t0 = time.monotonic()
            msg = None       # 本轮尚未拿到返回：上一轮的 msg 不得被 finally 误记到本轮
            reasoning = ""
            round_calls = []
            try:
                msg = chat_stream(client, messages, loops)
            except Exception as exc:
                clear_reasoning_live()
                status = getattr(exc, "status_code", None)
                write_log(
                    f"API 请求失败（第 {loops} 次循环）: {type(exc).__name__} status_code={status}",
                    log_file,
                )
                resp = getattr(exc, "response", None)
                if resp is not None:
                    write_log(f"响应体: {resp.text}", log_file)
                raise
            write_log(f"本轮请求耗时 {time.monotonic() - t0:.1f}s", log_file)
            # 以 API 返回的 model 为准（服务端会把旧模型名归一成当前别名）；只在变化时记一行。
            served_model = getattr(msg, "model", None)
            if served_model and served_model != xor_world.state.get("model"):
                xor_world.state["model"] = served_model
                write_log(f"模型: {served_model}（API 返回；请求名为 {MODEL}）", log_file)
            messages.append(assistant_message(msg))
            log_model_response(msg, log_file)
            reasoning = get_reasoning_content(msg)

            # 模型直接输出文字、不再调用工具
            if not msg.tool_calls:
                reason = "模型直接输出文字，未再调用工具"
                break

            for tc in msg.tool_calls:
                tool_call_count += 1
                name = tc.function.name
                try:
                    arguments = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    arguments = {}
                result = tools.execute_tool(name, arguments, round_id=loops)
                log_tool_call(name, tc.id, arguments, result, log_file)
                # 按调用顺序记下"调了什么、拿到什么"：可视化据此按时间顺序显示工具结果
                round_calls.append({"name": name, "args": arguments, "result": result})
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})

                snap()  # 每次工具调用后刷新可视化快照（快照 + SSE 广播）

                if name == "set_region":
                    if result.startswith("Invalid"):
                        consecutive_invalid += 1
                        if consecutive_invalid >= MAX_INVALID:
                            reason = f"连续 {MAX_INVALID} 次无效点击"
                            break
                    else:
                        # 不按点击数终止：单格上限（xor_world.MAX_SET_PER_REGION）与工具调用上限兜底。
                        # 超上限的返回不带 Invalid 前缀（见 xor_world.set_region），不计入无效点击；
                        # 成功点击数一律以 xor_world.state["clicks"] 为准（末尾统计），这里不另设计数器。
                        consecutive_invalid = 0

                if tool_call_count >= MAX_TOOL_CALLS:
                    reason = f"工具调用达到 {MAX_TOOL_CALLS} 次"
                    break

            if reason:
                break
        finally:
            # 本轮思考/正文/工具调用与结果落盘（含没有 set_region 点击的轮次：只查看、只评估、
            # 以及最后只输出总结的轮次）。原实现把思考塞进 clicks[].reasoning、工具结果只进日志，
            # 无点击的轮次思考无处落盘、网页上也没有工具结果——这是 2026-10-17 修复的可视化 bug 根因。
            if msg is not None:  # API 失败（异常上抛）时本轮无模型返回，不记空记录
                xor_world.record_round(loops, reasoning=reasoning, content=msg.content,
                                       calls=round_calls)
                snap()

    # 结果判定：依据画布状态，而非模型输出
    coverage = xor_world.coverage()
    success = coverage == xor_world.ROWS * xor_world.COLS - 1  # 63 个非种子区域
    # 主题只从最终总结取：抬头缺失/不完整时补录一次；画布未完成则不补（没作品可命名）
    theme_data = None
    if success and msg is not None and msg.content:
        theme_data = theme.parse_theme(msg.content)
        if not (theme_data and theme_data.get("name") and theme_data.get("meaning")):
            theme_data = _repair_theme(client, msg.content, theme_data, log_file)
    if theme_data:
        xor_world.state["theme"] = theme_data
        write_log(
            f"主题: {theme_data['name']}｜{theme_data['en'] or '无'}｜{theme_data['meaning'] or '（无）'}",
            log_file,
        )
    xor_world.state["status"] = "success" if success else "incomplete"
    xor_world.state["final_reason"] = reason or "达到循环上限"
    snap()
    ready_time = time.monotonic()  # 最终快照已完整落盘：此后页面取到的一定是终态
    result_text = (
        f"{'成功' if success else '失败'}：{reason or '达到循环上限'}。"
        f"已点击 {coverage}/63 个非种子区域。"
    )
    write_log(result_text, log_file)
    click_count = len(xor_world.state["clicks"])  # 成功设定次数（含调整同一格的重复点击）
    write_log(
        f"统计：循环 {loops} 次，工具调用 {tool_call_count} 次，成功点击 {click_count} 次"
        f"（其中重复调整 {click_count - coverage} 次）。",
        log_file,
    )
    rel_log = os.path.relpath(log_file, BASE).replace(os.sep, "/")
    write_log(f"日志已保存: {rel_log}，可视化 http://127.0.0.1:{port}/", log_file)
    print(result_text)
    if _state_fetch_seen and time.monotonic() - _last_state_fetch <= 15:
        write_log("最终状态已写入；等待页面取走（最多 4 秒）", log_file)
    wait_for_final_state_delivery(ready_time)  # 有页面时等它取走终态再退出，否则最后一轮/主题会丢
    clear_reasoning_live()  # 运行结束，删除实时思考中间文件（web 面板随之隐藏）


if __name__ == "__main__":
    main()
