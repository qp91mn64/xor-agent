"""探针：抓 DeepSeek API 的原始返回，看里面有没有模型型号/版本信息。

用法（在项目根或任意目录）：
    python tests/probe_model_metadata.py
    python tests/probe_model_metadata.py --out-dir output/probe

需要 DEEPSEEK_API_KEY：优先环境变量，其次项目根 .env（与 agent.py 读取方式一致）。
密钥不打印、不落盘（响应里本身也不会有；请求头不保存）。

做四件事，全部是极短请求（各几个 token）：
    1. GET /models            可用模型列表与元数据（name/上下文等）
    2. 非流式对话 deepseek-flash      返回体里的 model / id / system_fingerprint
    3. 非流式对话 deepseek-v4-flash   旧模型名是否被服务端改写成别的名字
    4. 流式对话 deepseek-flash        每个 chunk 里的 id / model / system_fingerprint

原始返回存 output/probe/probe_model_<时间戳>.json（已脱敏），并打印摘要。
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
LEGACY_MODEL = "deepseek-v4-flash"  # 2026-09-10 起官方说明路由到 V4.1 Flash，用来验证响应是否回显请求名

# 只做最小对话：固定一句话，禁用思考，压到最低消耗
PROMPT = "只回复 OK 两个字母，不要其他内容。"
PAYLOAD = {
    "model": DEFAULT_MODEL,
    "messages": [{"role": "user", "content": PROMPT}],
    "max_tokens": 8,
    "thinking": {"type": "disabled"},
}
TIMEOUT = 120  # 秒；thinking 已关，正常几秒内返回


def load_api_key():
    """返回 (key, 来源)；来源只用于打印，绝不打印 key 本身"""
    key = os.getenv("DEEPSEEK_API_KEY")
    if key:
        return key, "环境变量"
    env_path = os.path.join(BASE, ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8-sig") as f:  # utf-8-sig：记事本保存的 BOM 不会污染变量名
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, _, value = line.partition("=")
                if name.strip() == "DEEPSEEK_API_KEY":
                    return value.strip().strip("'\""), ".env"
    return None, None


def redact(obj, secret):
    """递归脱敏：命中密钥/sk- 形状的字符串替换为 <redacted>，敏感头整条替换。

    响应里正常不会带密钥；这里防的是意外回显（错误信息、请求头镜像等）。
    """
    sk_like = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            low = k.lower()
            if low in ("authorization", "api-key", "cookie", "set-cookie") or low.endswith("_key"):
                out[k] = "<redacted>"
            else:
                out[k] = redact(v, secret)
        return out
    if isinstance(obj, list):
        return [redact(v, secret) for v in obj]
    if isinstance(obj, str):
        if secret and secret in obj:
            obj = obj.replace(secret, "<redacted>")
        return sk_like.sub("<redacted>", obj)
    return obj


def request(method, url, key, body=None):
    """发一次请求，返回 (状态码, 响应头 dict, 原始响应对象)。

    不用 openai SDK：直接看 HTTP 层原文，避免 SDK 把未知字段藏进 model_extra 或丢掉。
    urllib 是标准库，不新增依赖。
    """
    data = None
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    resp = urllib.request.urlopen(req, timeout=TIMEOUT)
    return resp.status, {k: v for k, v in resp.headers.items()}, resp


def _error_body(exc):
    """HTTPError 的响应体 → JSON（优先）或原文"""
    raw = exc.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}


def read_stream(resp):
    """逐行读 SSE，返回 (解析后的 chunk 列表, 原始行列表)；遇到 data: [DONE] 停止"""
    chunks, raw_lines = [], []
    for raw in resp:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        raw_lines.append(line)
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        chunks.append(json.loads(payload))
    return chunks, raw_lines


def call_json(url, key, body):
    """非流式请求：返回 (状态码, 响应头, 响应 JSON)，HTTP 错误时把错误体也带回来"""
    try:
        status, headers, resp = request("POST", url, key, body)
        raw = resp.read().decode("utf-8", "replace")
        return status, headers, json.loads(raw)
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), _error_body(exc)


def probe(base_url, model, legacy_model):
    key, key_source = load_api_key()
    if not key:
        return None, "未找到 DEEPSEEK_API_KEY（环境变量或项目根 .env），无法请求。"

    result = {
        "probed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_url": base_url,
        "key_source": key_source,
        "request_payload": PAYLOAD,
        "models": None,
        "nonstream": {},
        "stream": {"chunks": [], "raw_sse_lines": []},
    }

    # 1) 模型列表
    try:
        status, headers, resp = request("GET", f"{base_url}/models", key)
        body = json.loads(resp.read().decode("utf-8", "replace"))
        result["models"] = {"status": status, "headers": headers, "body": body}
    except urllib.error.HTTPError as exc:
        result["models"] = {"status": exc.code, "headers": dict(exc.headers), "body": _error_body(exc)}

    # 2) 非流式：当前模型名
    payload = dict(PAYLOAD, model=model)
    status, headers, data = call_json(f"{base_url}/chat/completions", key, payload)
    result["nonstream"][model] = {"status": status, "headers": headers, "body": data}

    # 3) 非流式：旧模型名（验证响应 model 字段是回显请求名还是被改写）
    if legacy_model and legacy_model != model:
        payload = dict(PAYLOAD, model=legacy_model)
        status, headers, data = call_json(f"{base_url}/chat/completions", key, payload)
        result["nonstream"][legacy_model] = {"status": status, "headers": headers, "body": data}

    # 4) 流式：当前模型名，逐个 chunk 看元数据
    payload = dict(PAYLOAD, model=model, stream=True)
    try:
        status, headers, resp = request("POST", f"{base_url}/chat/completions", key, payload)
        result["stream"]["status"] = status
        result["stream"]["headers"] = headers
        result["stream"]["chunks"], result["stream"]["raw_sse_lines"] = read_stream(resp)
    except urllib.error.HTTPError as exc:
        result["stream"].update(status=exc.code, headers=dict(exc.headers), error_body=_error_body(exc))
    return result, None


def summarize(result):
    """打印事实摘要（不做结论，结论由分析阶段给出）；返回是否全部请求成功"""
    lines = []
    models = (result.get("models") or {}).get("body", {}).get("data", [])
    lines.append(f"GET /models -> {result['models']['status']}，模型 {len(models)} 个：")
    for m in models:
        lines.append(f"  id={m.get('id')}  name={m.get('name')}  owned_by={m.get('owned_by')}")
    if result["models"]["status"] != 200:
        lines.append(f"  错误体: {result['models']['body']}")

    lines.append("")
    for name, item in result["nonstream"].items():
        body = item["body"]
        lines.append(
            f"非流式 {name} -> HTTP {item['status']}  "
            f"model={body.get('model')!r}  id={body.get('id')!r}  "
            f"system_fingerprint={body.get('system_fingerprint')!r}"
        )
        lines.append(f"  响应头: {item['headers']}")
        if item["status"] != 200:
            lines.append(f"  错误体: {body}")

    stream = result["stream"]
    chunks = stream["chunks"]
    lines.append("")
    lines.append(f"流式 {result['request_payload']['model']} -> HTTP {stream.get('status')}，chunk 数 {len(chunks)}")
    for i, chunk in enumerate(chunks[:3]):
        lines.append(
            f"  chunk[{i}] model={chunk.get('model')!r} id={chunk.get('id')!r} "
            f"system_fingerprint={chunk.get('system_fingerprint')!r} usage={chunk.get('usage')!r}"
        )
    if len(chunks) > 3:
        last = chunks[-1]
        lines.append(
            f"  chunk[{len(chunks) - 1}]（最后一个） model={last.get('model')!r} id={last.get('id')!r} "
            f"system_fingerprint={last.get('system_fingerprint')!r} usage={last.get('usage')!r}"
        )
    lines.append(f"  响应头: {stream.get('headers')}")
    if "error_body" in stream:
        lines.append(f"  错误体: {stream['error_body']}")

    ok = (
        result["models"]["status"] == 200
        and all(item["status"] == 200 for item in result["nonstream"].values())
        and stream.get("status") == 200
    )
    return "\n".join(lines), ok


def main():
    p = argparse.ArgumentParser(description="抓取 DeepSeek API 原始返回，检查模型型号/版本信息")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"请求的模型名（默认 {DEFAULT_MODEL}）")
    p.add_argument("--legacy-model", default=LEGACY_MODEL, help="用于对比的旧模型名（默认 deepseek-v4-flash，设空串跳过）")
    p.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"API Base URL（默认 {DEFAULT_BASE_URL}）")
    p.add_argument("--out-dir", default=os.path.join(BASE, "output", "probe"),
                   help="输出目录（默认 output/probe；output/ 已 gitignore，原始返回不随仓库提交）")
    args = p.parse_args()

    try:
        result, error = probe(args.base_url.rstrip("/"), args.model, args.legacy_model)
    except urllib.error.URLError as exc:
        print(f"网络错误：{exc}（检查网络/代理，或 --base-url 是否正确）")
        return 1
    if error:
        print(error)
        return 2

    key, _ = load_api_key()
    safe = redact(result, key)
    os.makedirs(args.out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(args.out_dir, f"probe_model_{stamp}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(safe, f, ensure_ascii=False, indent=2)

    summary, ok = summarize(safe)
    print(summary)
    print(f"\n原始返回（已脱敏）已保存: {path}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
