#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
api_bridge.py - Config-driven Responses <-> Chat Completions bridge.

Reads config.json next to this script (or --config PATH). New upstream APIs
only require editing config.json; no code changes needed.

Config format:
{
  "upstream": "https://example.com/v1/responses",
  "models": ["model-a", "model-b"],
  "key": "sk-...",              // optional; env var takes priority
  "key_env": "MY_API_KEY",      // env var name to read key from
  "port": 8765,
  "host": "127.0.0.1",
  "default_model": "model-a"
}

Usage:
  python api_bridge.py [--config bridge_config.json]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler


HERE = os.path.dirname(os.path.abspath(__file__))


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    # key priority: env > config key > sidecar key.txt
    env_name = cfg.get("key_env")
    key = os.environ.get(env_name, "").strip() if env_name else ""
    if not key:
        key = (cfg.get("key") or "").strip()
    if not key:
        sidecar = os.path.join(os.path.dirname(os.path.abspath(path)), "key.txt")
        if os.path.exists(sidecar):
            with open(sidecar, "r", encoding="utf-8") as f:
                key = f.read().strip()
    cfg["resolved_key"] = key
    return cfg


CFG = {}
UPSTREAM = ""
KEY = ""
MODELS = []
DEFAULT_MODEL = ""


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


# ---------- Chat Completions -> Responses ----------

def to_responses_tools(tools):
    out = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        if t.get("type") != "function":
            out.append(t)
            continue
        fn = t.get("function") or {}
        item = {
            "type": "function",
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
            "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
        }
        if "strict" in fn:
            item["strict"] = fn["strict"]
        out.append(item)
    return out


def _flatten_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(p.get("text", ""))
        return "\n".join(parts)
    return str(content or "")


def _to_input_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if not isinstance(p, dict):
                continue
            t = p.get("type")
            if t == "text":
                out.append({"type": "input_text", "text": p.get("text", "")})
            elif t == "image_url":
                out.append({"type": "input_image", "image_url": (p.get("image_url") or {}).get("url", "")})
            else:
                out.append({"type": "input_text", "text": json.dumps(p, ensure_ascii=False)})
        return out
    return str(content or "")


def to_responses_input(messages):
    items = []
    for m in messages or []:
        role = m.get("role", "user")
        content = m.get("content")
        if role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": m.get("tool_call_id", ""),
                "output": _flatten_content(content),
            })
            continue
        tcs = m.get("tool_calls") or []
        if tcs:
            for tc in tcs:
                fn = tc.get("function") or {}
                items.append({
                    "type": "function_call",
                    "call_id": tc.get("id", ""),
                    "name": fn.get("name", ""),
                    "arguments": fn.get("arguments") or "{}",
                })
            if content:
                items.append({"role": "assistant", "content": _to_input_content(content)})
            continue
        items.append({"role": role, "content": _to_input_content(content if content is not None else "")})
    return items


def build_upstream(body):
    payload = {
        "model": body.get("model") or DEFAULT_MODEL,
        "input": to_responses_input(body.get("messages", [])),
        "stream": True,
    }
    if body.get("tools"):
        payload["tools"] = to_responses_tools(body["tools"])
    if "tool_choice" in body:
        tc = body["tool_choice"]
        if isinstance(tc, str):
            payload["tool_choice"] = tc
        elif isinstance(tc, dict) and tc.get("type") == "function":
            payload["tool_choice"] = {"type": "function", "name": (tc.get("function") or {}).get("name", "")}
        else:
            payload["tool_choice"] = tc
    effort = body.get("reasoning_effort")
    if effort:
        payload["reasoning"] = {"effort": effort}
    elif isinstance(body.get("reasoning"), dict):
        payload["reasoning"] = body["reasoning"]
    for src, dst in (
        ("temperature", "temperature"), ("top_p", "top_p"),
        ("parallel_tool_calls", "parallel_tool_calls"),
        ("user", "user"), ("metadata", "metadata"),
    ):
        if src in body and body[src] is not None:
            payload[dst] = body[src]
    max_tokens = body.get("max_completion_tokens") or body.get("max_tokens")
    if max_tokens:
        payload["max_output_tokens"] = max_tokens
    if body.get("instructions"):
        payload["instructions"] = body["instructions"]
    return payload


# ---------- Responses SSE -> Chat Completions ----------

class ChatAssembler:
    def __init__(self, model, want_stream, include_usage=False):
        self.model = model
        self.want_stream = want_stream
        self.include_usage = include_usage
        self.chunk_id = "chatcmpl-" + uuid.uuid4().hex[:24]
        self.created = int(time.time())
        self.finished = False
        self.tool_index = {}
        self.tool_item_to_call = {}
        self.collected_text = []
        self.collected_tool_calls = []
        self.usage = None
        self.finish_reason = None

    def _chunk(self, delta, finish_reason=None, usage=None):
        c = {
            "id": self.chunk_id, "object": "chat.completion.chunk",
            "created": self.created, "model": self.model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }
        if usage is not None:
            c["usage"] = usage
        return c

    def on_event(self, event, data):
        chunks = []
        if self.finished:
            return chunks
        if event == "response.output_text.delta":
            d = data.get("delta", "")
            if d:
                self.collected_text.append(d)
                if self.want_stream:
                    chunks.append(self._chunk({"content": d}))
        elif event == "response.output_item.added":
            item = data.get("item") or {}
            if item.get("type") == "function_call":
                idx = len(self.tool_index)
                call_id = item.get("call_id") or ("call_" + uuid.uuid4().hex[:12])
                name = item.get("name", "")
                self.tool_index[call_id] = idx
                self.tool_item_to_call[item.get("id", "")] = call_id
                self.collected_tool_calls.append({
                    "index": idx, "id": call_id, "type": "function",
                    "function": {"name": name, "arguments": item.get("arguments") or ""},
                })
                if self.want_stream:
                    chunks.append(self._chunk({"tool_calls": [{
                        "index": idx, "id": call_id, "type": "function",
                        "function": {"name": name, "arguments": item.get("arguments") or ""},
                    }]}))
        elif event == "response.function_call_arguments.delta":
            item_id = data.get("item_id", "")
            d = data.get("delta", "")
            call_id = self.tool_item_to_call.get(item_id)
            if call_id is None:
                tc = self.collected_tool_calls[0] if self.collected_tool_calls else None
            else:
                tc = self.collected_tool_calls[self.tool_index[call_id]]
            if tc and d:
                tc["function"]["arguments"] = (tc["function"].get("arguments") or "") + d
                if self.want_stream:
                    chunks.append(self._chunk({"tool_calls": [{
                        "index": tc["index"], "function": {"arguments": d},
                    }]}))
        elif event == "response.completed":
            u = (data.get("response") or {}).get("usage") or {}
            self.usage = {
                "prompt_tokens": u.get("input_tokens", 0),
                "completion_tokens": u.get("output_tokens", 0),
                "total_tokens": u.get("total_tokens", 0),
            }
            self.finish_reason = "tool_calls" if self.collected_tool_calls else "stop"
            self.finished = True
            if self.want_stream:
                chunks.append(self._chunk({}, finish_reason=self.finish_reason))
                if self.include_usage:
                    chunks.append({
                        "id": self.chunk_id, "object": "chat.completion.chunk",
                        "created": self.created, "model": self.model,
                        "choices": [], "usage": self.usage,
                    })
        return chunks

    def final_response(self):
        msg = {"role": "assistant", "content": "".join(self.collected_text)}
        if self.collected_tool_calls:
            msg["tool_calls"] = [{
                "id": tc["id"], "type": "function", "function": tc["function"]
            } for tc in self.collected_tool_calls]
        return {
            "id": self.chunk_id, "object": "chat.completion",
            "created": self.created, "model": self.model,
            "choices": [{"index": 0, "message": msg, "finish_reason": self.finish_reason or "stop"}],
            "usage": self.usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }


def iter_sse(resp):
    event, data_lines = None, []
    for raw in resp:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line == "":
            if data_lines:
                yield event, "\n".join(data_lines)
            event, data_lines = None, []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        yield event, "\n".join(data_lines)


def call_upstream(payload):
    """Use curl subprocess: urllib's TLS fingerprint is blocked by Cloudflare
    on some hosts. Temp file avoids stdin pipe races under threads."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    fd, path = tempfile.mkstemp(prefix="apibridge_req_", suffix=".json")
    with os.fdopen(fd, "wb") as f:
        f.write(body)
    cmd = [
        "curl", "-sS", "-N", "--max-time", "300", "--noproxy", "*",
        UPSTREAM,
        "-H", f"Authorization: Bearer {KEY}",
        "-H", "Content-Type: application/json",
        "-H", "Accept: text/event-stream",
        "--data-binary", f"@{path}",
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc._req_tmpfile = path
    return proc


def finish_upstream(proc):
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    path = getattr(proc, "_req_tmpfile", None)
    if path:
        try:
            os.unlink(path)
        except Exception:
            pass


# ---------- HTTP handler ----------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if args and str(args[1]).startswith("5"):
            log("HTTP " + fmt % args)

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_sse_headers(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

    def do_GET(self):
        p = self.path.rstrip("/")
        if p.endswith("/models") or p in ("/v1", ""):
            self._send_json({
                "object": "list",
                "data": [
                    {"id": m, "object": "model", "created": int(time.time()), "owned_by": "custom"}
                    for m in MODELS
                ],
            })
        else:
            self._send_json({"error": {"message": "not found", "type": "invalid_request_error"}}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.end_headers()

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception as e:
            self._send_json({"error": {"message": f"bad request: {e}", "type": "invalid_request_error"}}, 400)
            return
        path = self.path.split("?")[0].rstrip("/")
        if path.endswith("/chat/completions"):
            self.handle_chat(body)
        elif path.endswith("/responses"):
            self.handle_raw_responses(body)
        else:
            self._send_json({"error": {"message": "not found", "type": "invalid_request_error"}}, 404)

    def handle_chat(self, body):
        want_stream = bool(body.get("stream", False))
        include_usage = (body.get("stream_options") or {}).get("include_usage", False)
        model = body.get("model") or DEFAULT_MODEL
        payload = build_upstream(body)
        log(f"chat stream={want_stream} model={model} tools={len(body.get('tools') or [])}")

        # Retry a few times on transient empty/error responses (proxy/CDN jitter).
        upstream, first_line, last_err = None, b"", ""
        for attempt in range(3):
            upstream = call_upstream(payload)
            first_line = upstream.stdout.readline()
            if first_line.startswith((b"event:", b"data:", b":")):
                break
            rest = upstream.stdout.read()
            err_raw = (first_line + rest).decode("utf-8", errors="replace")
            stderr = upstream.stderr.read().decode("utf-8", errors="replace")
            last_err = err_raw[:600] if err_raw.strip() else (stderr[:600] or "empty response from upstream")
            finish_upstream(upstream)
            upstream = None
            log(f"upstream attempt {attempt + 1}/3 failed: {last_err[:120]}")
            if attempt < 2:
                time.sleep(0.5)
        if upstream is None:
            log(f"upstream error after retries: {last_err[:200]}")
            self._send_json({"error": {"message": last_err, "type": "upstream_error"}}, 502)
            return
        asm = ChatAssembler(model, want_stream, include_usage)

        def event_lines():
            yield first_line
            for line in upstream.stdout:
                yield line

        if want_stream:
            self._send_sse_headers()
            try:
                self._write_chunk(asm._chunk({"role": "assistant", "content": ""}))
                for event, data_str in iter_sse(event_lines()):
                    try:
                        data = json.loads(data_str)
                    except Exception:
                        continue
                    for chunk in asm.on_event(data.get("type") or event or "", data):
                        self._write_chunk(chunk)
                if not asm.finished:
                    self._write_chunk(asm._chunk({}, finish_reason="stop"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                log("client disconnected")
            except Exception as e:
                log(f"stream error: {e}")
            finally:
                finish_upstream(upstream)
        else:
            try:
                for event, data_str in iter_sse(event_lines()):
                    try:
                        data = json.loads(data_str)
                    except Exception:
                        continue
                    asm.on_event(data.get("type") or event or "", data)
            finally:
                finish_upstream(upstream)
            self._send_json(asm.final_response())

    def handle_raw_responses(self, body):
        payload = dict(body)
        payload["stream"] = True
        upstream = call_upstream(payload)
        self._send_sse_headers()
        try:
            for raw in upstream.stdout:
                self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            finish_upstream(upstream)

    def _write_chunk(self, chunk):
        self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
        self.wfile.flush()


def main():
    global CFG, UPSTREAM, KEY, MODELS, DEFAULT_MODEL
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    args = ap.parse_args()

    CFG = load_config(args.config)
    UPSTREAM = CFG["upstream"]
    KEY = CFG["resolved_key"]
    MODELS = CFG.get("models") or []
    DEFAULT_MODEL = CFG.get("default_model") or (MODELS[0] if MODELS else "")
    host = CFG.get("host", "127.0.0.1")
    port = int(CFG.get("port", 8765))

    if not KEY:
        log("WARNING: no API key resolved (set key_env env var or key in config)")
    if not UPSTREAM:
        log("ERROR: upstream not set in config")
        sys.exit(1)

    srv = ThreadingHTTPServer((host, port), Handler)
    log(f"bridge listening on http://{host}:{port}/v1")
    log(f"upstream: {UPSTREAM} | models: {MODELS}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("shutting down")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
