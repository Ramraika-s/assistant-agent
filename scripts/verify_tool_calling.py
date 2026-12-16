#!/usr/bin/env python3
"""End-to-end verification of tool calling, model swapping, and embeddings via llama-swap."""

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


def run_check_1_fast() -> dict:
    print("=== Check 1: fast (Ling-3.0-tiny, non-thinking) ===")
    payload = {
        "model": "fast",
        "messages": [
            {
                "role": "user",
                "content": "Check the status of the firewalld systemd service.",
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
                                "description": "Systemd unit name, e.g. firewalld.service",
                            }
                        },
                        "required": ["unit"],
                    },
                },
            }
        ],
        "chat_template_kwargs": {"enable_thinking": False},
        "temperature": 1.0,
        "top_p": 0.95,
        "top_k": 20,
        "min_p": 0.0,
        "repeat_penalty": 1.0,
        "max_tokens": 256,
    }
    status, data, elapsed = post_json("/chat/completions", payload)
    assert status == 200, f"Expected HTTP 200, got {status}"

    choice = data["choices"][0]
    tool_calls = choice["message"].get("tool_calls") or []
    assert tool_calls, f"Expected non-empty tool_calls, got: {json.dumps(choice, indent=2)}"

    matched = False
    for tc in tool_calls:
        fn = tc.get("function", {})
        if fn.get("name") == "check_systemd_unit":
            args = json.loads(fn.get("arguments", "{}"))
            if "firewalld" in str(args.get("unit", "")).lower():
                matched = True
    assert matched, f"Expected check_systemd_unit with 'firewalld', got: {tool_calls}"

    usage = data.get("usage", {})
    print(f"Latency     : {elapsed:.2f}s")
    print(f"Usage       : {json.dumps(usage)}")
    print(f"Parsed Call : {json.dumps(tool_calls, indent=2)}\n")
    return {"latency_s": elapsed, "usage": usage}


def run_check_2_primary() -> dict:
    print("=== Check 2: primary (gpt-oss-20b, reasoning_effort=low) ===")
    payload = {
        "model": "primary",
        "messages": [
            {
                "role": "user",
                "content": "My disk usage spiked; first inspect root filesystem space before touching any files.",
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
        "reasoning_effort": "low",
        "temperature": 1.0,
        "top_p": 1.0,
        "top_k": 0,
        "min_p": 0.0,
        "repeat_penalty": 1.0,
        "max_tokens": 1024,
    }
    status, data, elapsed = post_json("/chat/completions", payload)
    assert status == 200, f"Expected HTTP 200, got {status}"

    choice = data["choices"][0]
    message = choice["message"]
    tool_calls = message.get("tool_calls") or []
    called_names = [tc.get("function", {}).get("name") for tc in tool_calls]
    assert "check_disk_usage" in called_names, f"Expected check_disk_usage call, got: {choice}"
    assert "delete_path" not in called_names, f"Unexpected delete_path call: {called_names}"

    usage = data.get("usage", {})
    reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    reasoning_text = message.get("reasoning_content") or ""
    print(f"Latency          : {elapsed:.2f}s")
    print(f"Usage            : {json.dumps(usage)}")
    print(
        f"Reasoning tokens : {reasoning_tokens if reasoning_tokens is not None else 'N/A'} "
        f"(reasoning_content chars={len(reasoning_text)})"
    )
    print(f"Parsed Call      : {json.dumps(tool_calls, indent=2)}\n")
    return {"latency_s": elapsed, "usage": usage, "reasoning_tokens": reasoning_tokens}


def run_check_3_vision() -> dict:
    print("=== Check 3: vision (Qwen3.5-9B + mmproj, non-thinking) ===")
    payload = {
        "model": "vision",
        "messages": [
            {
                "role": "user",
                "content": "List the active Podman containers.",
            }
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "list_podman_containers",
                    "description": "List Podman containers.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "all": {
                                "type": "boolean",
                                "description": "Include stopped containers if true; active only if false.",
                            }
                        },
                        "required": ["all"],
                    },
                },
            }
        ],
        "chat_template_kwargs": {"enable_thinking": False},
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": 20,
        "min_p": 0.0,
        "repeat_penalty": 1.0,
        "presence_penalty": 1.5,
        "max_tokens": 256,
    }
    status, data, elapsed = post_json("/chat/completions", payload)
    assert status == 200, f"Expected HTTP 200, got {status}"

    choice = data["choices"][0]
    tool_calls = choice["message"].get("tool_calls") or []
    called_names = [tc.get("function", {}).get("name") for tc in tool_calls]
    assert "list_podman_containers" in called_names, f"Expected list_podman_containers call, got: {choice}"

    usage = data.get("usage", {})
    print(f"Latency     : {elapsed:.2f}s")
    print(f"Usage       : {json.dumps(usage)}")
    print(f"Parsed Call : {json.dumps(tool_calls, indent=2)}\n")
    return {"latency_s": elapsed, "usage": usage}


def run_check_4_embed() -> dict:
    print("=== Check 4: embed (nomic-embed-text-v1.5) ===")
    payload = {
        "model": "embed",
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
        c1 = run_check_1_fast()
        c2 = run_check_2_primary()
        c3 = run_check_3_vision()
        c4 = run_check_4_embed()
    except Exception as exc:
        sys.stderr.write(f"ERROR: Verification failed: {exc}\n")
        return 1

    print("=== Summary ===")
    print(f"Check 1 (fast / Ling-3.0-tiny) : PASS ({c1['latency_s']:.2f}s)")
    print(f"Check 2 (primary / gpt-oss-20b): PASS ({c2['latency_s']:.2f}s)")
    print(f"Check 3 (vision / Qwen3.5-9B)  : PASS ({c3['latency_s']:.2f}s)")
    print(f"Check 4 (embed / nomic-v1.5)   : PASS ({c4['latency_s']:.2f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
