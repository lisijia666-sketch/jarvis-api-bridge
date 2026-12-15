#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probe_api.py - Probe a third-party LLM API to decide how to wire it into WorkBuddy.

Tests (in order):
  1. GET {base}/models                 -> list models
  2. POST {base}/chat/completions      -> is native Chat Completions usable?
  3. POST {base}/responses            -> is Responses API usable? (needs stream)

Usage:
  python probe_api.py --base-url https://example.com/v1 --key sk-xxx [--model MODEL]

Note: uses curl subprocess because urllib TLS fingerprints get blocked by
Cloudflare on some providers.
"""
import argparse
import json
import subprocess
import sys
import tempfile
import os


def run_curl(url, key, payload=None, method=None, timeout=40):
    cmd = ["curl", "-sS", "-N", "--max-time", str(timeout), "--noproxy", "*", url,
           "-H", f"Authorization: Bearer {key}",
           "-H", "Accept: application/json, text/event-stream"]
    if payload is not None:
        fd, path = tempfile.mkstemp(prefix="probe_req_", suffix=".json")
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        cmd += ["-H", "Content-Type: application/json", "--data-binary", f"@{path}"]
    else:
        path = None
    if method:
        cmd += ["-X", method]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = proc.stdout.decode("utf-8", errors="replace")
    err = proc.stderr.decode("utf-8", errors="replace")
    if path:
        try:
            os.unlink(path)
        except Exception:
            pass
    return out, err


def classify(out):
    s = out.strip()
    if not s:
        return "empty", None
    if s.startswith("<!doctype html") or "<html" in s[:500].lower():
        return "html_error_blocked", None
    if s.startswith("event:") or '"type":"response.' in s or '"type": "response.' in s:
        return "responses_sse", None
    try:
        d = json.loads(s)
    except Exception:
        return "non_json", None
    if isinstance(d, dict) and "error" in d:
        return "json_error", d["error"]
    if isinstance(d, dict) and "data" in d and isinstance(d["data"], list):
        return "models_list", [m.get("id") for m in d["data"] if isinstance(m, dict)]
    if isinstance(d, dict) and "choices" in d:
        return "chat_completions", None
    return "json_other", d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True, help="e.g. https://example.com/v1")
    ap.add_argument("--key", required=True)
    ap.add_argument("--model", default=None)
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    key = args.key

    print(f"Probing: {base}")
    print("=" * 60)

    # 1. models
    out, err = run_curl(f"{base}/models", key)
    kind, detail = classify(out)
    models = detail if kind == "models_list" else []
    print(f"[1] GET /models       -> {kind}")
    if kind == "models_list":
        print(f"    models: {models[:20]}")
    elif kind == "json_error":
        print(f"    error: {json.dumps(detail, ensure_ascii=False)[:300]}")
    elif err:
        print(f"    curl stderr: {err[:200]}")

    # pick a model
    model = args.model or (models[0] if models else None)
    if not model:
        print("! No model found and none supplied; will still test endpoints with a placeholder.")
        model = "test-model"

    # 2. chat/completions
    cc_payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
        "max_tokens": 10,
        "stream": False,
    }
    out, err = run_curl(f"{base}/chat/completions", key, cc_payload)
    cc_kind, cc_detail = classify(out)
    print(f"[2] POST /chat/completions -> {cc_kind}")
    if cc_kind == "chat_completions":
        print("    NATIVE CHAT COMPLETIONS OK -> no bridge needed; configure WorkBuddy directly.")
    elif cc_kind == "json_error":
        print(f"    error: {json.dumps(cc_detail, ensure_ascii=False)[:300]}")

    # 3. responses (stream forced)
    resp_payload = {
        "model": model,
        "input": "Reply with exactly: OK",
        "max_output_tokens": 10,
        "stream": True,
    }
    out, err = run_curl(f"{base}/responses", key, resp_payload)
    kind, detail = classify(out)
    print(f"[3] POST /responses        -> {kind}")
    if kind == "responses_sse":
        evs = [ln[7:].strip() for ln in out.splitlines() if ln.startswith("event:")]
        print(f"    events: {evs[:12]}")
    elif kind == "json_error":
        print(f"    error: {json.dumps(detail, ensure_ascii=False)[:300]}")

    # conclusion
    print("=" * 60)
    print("CONCLUSION:")
    if cc_kind == "chat_completions":
        print("  - Native Chat Completions works. Configure WorkBuddy directly with Base URL = this base.")
        print(f"  - Models: {models if models else [model]}")
    elif kind == "responses_sse":
        print("  - Responses API detected (Chat Completions unavailable). Use api_bridge.py:")
        print(f"    config: upstream={base}/responses, models={models if models else [model]}")
        print("    then set WorkBuddy Base URL to the local bridge URL.")
    elif kind == "html_error_blocked":
        print("  - Cloudflare blocked the request. scripts use curl to avoid TLS fingerprint blocks;")
        print("    if still blocked, check the API key / network. Inspect raw output above.")
    else:
        print("  - Inconclusive. Inspect raw output above; the API may need a tailored bridge.")


if __name__ == "__main__":
    main()
