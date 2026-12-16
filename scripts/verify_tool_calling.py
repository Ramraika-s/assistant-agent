#!/usr/bin/env python3
"""Smoke verification for llama-swap tool calling (non-thinking & thinking) and embeddings."""

import json
import sys
import time
import urllib.error
import urllib.request

BASE_URL = "http://127.0.0.1:8080/v1"
TIMEOUT_SECONDS = 300


def post_json(endpoint: str, payload: dict) -> tuple[int, dict, float]:
    url = f"{BASE_URL}{endpoint}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} from {url}: {err_body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to reach {url}: {exc.reason}") from exc
    elapsed = time.monotonic() - t0
    return status, json.loads(raw), elapsed


def run_check_1() -> dict:
    print("=== Check 1: Non-Thinking Tool Call (qwen35-primary) ===")
    payload = {
        "model": "qwen35-primary",
        "messages": [
            {
                "role": "user",
                "content": "Check the status of the firewalld systemd service",
            }
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "check_systemd_unit",
                    "description": "Check the status of a systemd unit.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "unit": {
                                "type": "string",
                                "description": "Name of the systemd unit, e.g. firewalld.service",
                            }
                        },
                        "required": ["unit"],
                    },
                },
            }
        ],
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 1.5,
        "repeat_penalty": 1.0,
        "chat_template_kwargs": {"enable_thinking": False},
        "max_tokens": 256,
    }
    status, data, elapsed = post_json("/chat/completions", payload)
    assert status == 200, f"Expected HTTP 200, got {status}"

    choice = data["choices"][0]
    message = choice["message"]
    tool_calls = message.get("tool_calls") or []
    assert tool_calls, f"Expected non-empty tool_calls, got: {json.dumps(data, indent=2)}"

    matched = False
    for tc in tool_calls:
        fn = tc.get("function", {})
        if fn.get("name") == "check_systemd_unit":
            args = json.loads(fn.get("arguments", "{}"))
            if "firewalld" in str(args.get("unit", "")).lower():
                matched = True
    assert matched, f"Expected check_systemd_unit with unit containing 'firewalld', got: {tool_calls}"

    reasoning_content = message.get("reasoning_content") or ""
    content = message.get("content") or ""
    assert not reasoning_content.strip(), f"Unexpected reasoning_content in non-thinking mode: {reasoning_content!r}"
    assert "<think>" not in content and "</think>" not in content, f"Runaway <think> tag in content: {content!r}"

    usage = data.get("usage", {})
    print(f"Latency : {elapsed:.2f}s")
    print(f"Usage   : {json.dumps(usage)}")
    print(f"Response: {json.dumps(choice, indent=2)}\n")
    return {"latency_s": elapsed, "usage": usage}


def run_check_2() -> dict:
    print("=== Check 2: Thinking-Mode Tool Call (qwen35-primary) ===")
    payload = {
        "model": "qwen35-primary",
        "messages": [
            {
                "role": "user",
                "content": "My disk usage spiked; first check root filesystem space before touching any files",
            }
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "check_disk_usage",
                    "description": "Check disk usage for a filesystem path.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "Filesystem path to inspect, e.g. /",
                            }
                        },
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "delete_path",
                    "description": "Delete a file or directory.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "Path to delete",
                            }
                        },
                        "required": ["path"],
                    },
                },
            },
        ],
        "temperature": 1.0,
        "top_p": 0.95,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 1.5,
        "repeat_penalty": 1.0,
        "chat_template_kwargs": {"enable_thinking": True},
        "max_tokens": 1024,
    }
    status, data, elapsed = post_json("/chat/completions", payload)
    assert status == 200, f"Expected HTTP 200, got {status}"

    choice = data["choices"][0]
    finish_reason = choice.get("finish_reason")
    assert finish_reason == "tool_calls", f"Expected finish_reason=='tool_calls', got {finish_reason!r}"

    message = choice["message"]
    tool_calls = message.get("tool_calls") or []
    called_names = [tc.get("function", {}).get("name") for tc in tool_calls]
    assert "check_disk_usage" in called_names, f"Expected check_disk_usage call, got: {called_names}"
    assert "delete_path" not in called_names, f"Unexpected delete_path call: {called_names}"

    usage = data.get("usage", {})
    completion_tokens = usage.get("completion_tokens")
    reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    reasoning_text = message.get("reasoning_content") or ""
    assert completion_tokens is None or completion_tokens < 1024, (
        f"Possible thinking loop: completion_tokens={completion_tokens}"
    )

    print(f"Latency          : {elapsed:.2f}s")
    print(f"Usage            : {json.dumps(usage)}")
    print(
        f"Reasoning tokens : {reasoning_tokens if reasoning_tokens is not None else 'N/A'} "
        f"(reasoning_content chars={len(reasoning_text)})"
    )
    print(f"Response         : {json.dumps(choice, indent=2)}\n")
    return {
        "latency_s": elapsed,
        "usage": usage,
        "reasoning_tokens": reasoning_tokens,
        "reasoning_chars": len(reasoning_text),
    }


def run_check_3() -> dict:
    print("=== Check 3: Local Embeddings (embed-nomic) ===")
    payload = {
        "model": "embed-nomic",
        "input": "Fedora KDE Plasma Wayland local agent",
    }
    status, data, elapsed = post_json("/embeddings", payload)
    assert status == 200, f"Expected HTTP 200, got {status}"

    items = data.get("data") or []
    assert items, f"Expected non-empty embedding data, got: {data}"
    embedding = items[0].get("embedding") or []
    assert len(embedding) == 768, f"Expected 768-dim embedding, got {len(embedding)}"
    assert all(isinstance(x, (int, float)) for x in embedding), "Embedding contains non-numeric entries"

    usage = data.get("usage", {})
    print(f"Latency   : {elapsed:.2f}s")
    print(f"Dimension : {len(embedding)}")
    print(f"Sample    : {embedding[:5]}")
    print(f"Usage     : {json.dumps(usage)}\n")
    return {"latency_s": elapsed, "dim": len(embedding), "usage": usage}


def main() -> int:
    try:
        c1 = run_check_1()
        c2 = run_check_2()
        c3 = run_check_3()
    except Exception as exc:
        sys.stderr.write(f"ERROR: Verification failed: {exc}\n")
        return 1

    print("=== Summary ===")
    print(f"Check 1 (Non-Thinking Tool Call): PASS ({c1['latency_s']:.2f}s)")
    print(f"Check 2 (Thinking Tool Call)    : PASS ({c2['latency_s']:.2f}s)")
    print(f"Check 3 (Embeddings 768-dim)    : PASS ({c3['latency_s']:.2f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
