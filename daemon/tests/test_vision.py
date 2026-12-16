"""Hermetic unit tests for VisionInspector and LocalLLMClient.vision_completion."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LocalLLMClient, LocalLLMUnavailableError
from assistant_agent.vision import (
    MAX_IMAGE_BYTES,
    VisionInspector,
    verify_image_magic_bytes,
)


class _RecordingVisionLLM:
    def __init__(self, response_text: str = "Solid red square.") -> None:
        self.calls: list[dict[str, Any]] = []
        self._response_text = response_text

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "prompt": prompt,
                "image_data_uri": image_data_uri,
                "profile": profile.model if profile else None,
                "max_tokens": max_tokens,
            }
        )
        return {
            "content": self._response_text,
            "model": "vision",
            "usage": {"prompt_tokens": 100, "completion_tokens": 12},
        }


def test_magic_bytes_validation_for_supported_formats() -> None:
    assert verify_image_magic_bytes(b"\x89PNG\r\n\x1a\nrest", "image/png") is True
    assert verify_image_magic_bytes(b"\xff\xd8\xff\xe0rest", "image/jpeg") is True
    assert verify_image_magic_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp") is True
    assert verify_image_magic_bytes(b"not a png", "image/png") is False
    assert verify_image_magic_bytes(b"GIF89a", "image/gif") is False


@pytest.mark.anyio
async def test_vision_inspector_dry_run_and_valid_formats(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shots = repo / "runtime" / "screenshots"
    shots.mkdir(parents=True)

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    jpg_bytes = b"\xff\xd8\xff\xe0" + b"\x11" * 20
    webp_bytes = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x22" * 16

    png_path = shots / "shot.png"
    jpg_path = shots / "shot.jpg"
    webp_path = shots / "shot.webp"
    png_path.write_bytes(png_bytes)
    jpg_path.write_bytes(jpg_bytes)
    webp_path.write_bytes(webp_bytes)

    llm = _RecordingVisionLLM("A red screenshot.")
    inspector = VisionInspector(
        llm_client=llm,  # type: ignore[arg-type]
        config=DaemonConfig(db_path=tmp_path / "v.db"),
        repo_root=repo,
        home_dir=tmp_path / "home",
    )

    # dry_run=True must never call vision_completion
    preview = await inspector.inspect_image(
        "runtime/screenshots/shot.png",
        prompt="What is shown?",
        dry_run=True,
    )
    assert preview["ok"] is True
    assert preview["dry_run"] is True
    assert preview["mime_type"] == "image/png"
    assert preview["size_bytes"] == len(png_bytes)
    assert llm.calls == []

    # dry_run=False for PNG, JPEG, WEBP
    res_png = await inspector.inspect_image(str(png_path), prompt="Describe", dry_run=False)
    assert res_png["ok"] is True
    assert res_png["dry_run"] is False
    assert res_png["model_profile"] == "vision"
    assert res_png["analysis"] == "A red screenshot."
    expected_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    assert llm.calls[0]["image_data_uri"] == expected_uri
    assert llm.calls[0]["profile"] == "vision"

    res_jpg = await inspector.inspect_image(str(jpg_path), dry_run=False)
    assert res_jpg["mime_type"] == "image/jpeg"
    res_webp = await inspector.inspect_image(str(webp_path), dry_run=False)
    assert res_webp["mime_type"] == "image/webp"


@pytest.mark.anyio
async def test_vision_inspector_rejects_spoofed_oversized_and_invalid_inputs(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    shots = repo / "runtime" / "screenshots"
    shots.mkdir(parents=True)

    fake_png = shots / "fake.png"
    fake_png.write_text("definitely not a png", encoding="utf-8")
    txt_file = shots / "notes.txt"
    txt_file.write_text("hello", encoding="utf-8")
    big_png = shots / "huge.png"
    big_png.write_bytes(b"\x89PNG\r\n\x1a\n" + (b"0" * MAX_IMAGE_BYTES))

    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("root:x:0:0", encoding="utf-8")
    escape_link = shots / "escape.png"
    escape_link.symlink_to(outside_secret)

    llm = _RecordingVisionLLM()
    inspector = VisionInspector(
        llm_client=llm,  # type: ignore[arg-type]
        config=DaemonConfig(db_path=tmp_path / "v2.db"),
        repo_root=repo,
        home_dir=tmp_path / "home",
    )

    with pytest.raises(ValueError, match="magic bytes"):
        await inspector.inspect_image(str(fake_png), dry_run=False)
    with pytest.raises(ValueError, match="Unsupported image extension"):
        await inspector.inspect_image(str(txt_file), dry_run=False)
    with pytest.raises(ValueError, match="10 MiB"):
        await inspector.inspect_image(str(big_png), dry_run=False)
    with pytest.raises(ValueError, match="Unsupported image extension"):
        await inspector.inspect_image(str(escape_link), dry_run=False)
    with pytest.raises(FileNotFoundError):
        await inspector.inspect_image(str(shots / "missing.png"), dry_run=False)
    for bad_prompt in ("", "   ", "bad\x00prompt", "a" * 2001):
        with pytest.raises(ValueError):
            await inspector.inspect_image(str(fake_png), prompt=bad_prompt, dry_run=True)

    assert llm.calls == []


@pytest.mark.anyio
async def test_local_llm_client_vision_completion_payload_and_errors() -> None:
    captured: dict[str, Any] = {}

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "vision",
                "choices": [{"message": {"content": "I see a red box."}}],
                "usage": {"total_tokens": 42},
            },
        )

    client = LocalLLMClient(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(_ok_handler),
    )
    try:
        res = await client.vision_completion(
            prompt="What color?",
            image_data_uri="data:image/png;base64,AAAA",
        )
    finally:
        await client.aclose()

    assert res["content"] == "I see a red box."
    assert res["model"] == "vision"
    assert res["usage"] == {"total_tokens": 42}
    body = captured["body"]
    assert body["model"] == "vision"
    assert body["presence_penalty"] == 1.5
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"] == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "What color?"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        }
    ]

    def _err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="vision model loading failed")

    err_client = LocalLLMClient(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(_err_handler),
    )
    try:
        with pytest.raises(LocalLLMUnavailableError):
            await err_client.vision_completion(
                prompt="Describe",
                image_data_uri="data:image/png;base64,AAAA",
            )
    finally:
        await err_client.aclose()
