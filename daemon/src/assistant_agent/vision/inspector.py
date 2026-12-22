"""Local image validation, magic-byte checking, and Qwen3.5-9B vision inspection."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

from assistant_agent.config import DaemonConfig
from assistant_agent.llm import LocalLLMClient

if TYPE_CHECKING:
    from assistant_agent.agent.prompt_registry import PromptRegistry

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MiB
MAX_PROMPT_CHARS = 2000
DEFAULT_VISION_PROMPT = (
    "Describe this image clearly and accurately, "
    "noting any visible UI text, errors, or key elements."
)

SUPPORTED_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def verify_image_magic_bytes(data: bytes, mime_type: str) -> bool:
    """Verify actual file header magic bytes match the declared image MIME type."""
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def validate_vision_prompt(prompt: str) -> str:
    """Validate vision prompt length and forbid null bytes."""
    if not isinstance(prompt, str):
        raise ValueError("prompt must be a string")
    if "\x00" in prompt:
        raise ValueError("prompt must not contain null bytes")
    if not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"prompt must be 1..{MAX_PROMPT_CHARS} non-whitespace characters")
    return prompt


def resolve_vision_image_path(raw_path: str, *, home_dir: Path, repo_root: Path) -> Path:
    """Resolve an image path safely without following unvalidated assumptions."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("path must be a non-empty string")
    if "\x00" in raw_path:
        raise ValueError("path must not contain null bytes")

    cleaned = raw_path.strip()
    if cleaned == "~" or cleaned.startswith("~/"):
        rel = cleaned[2:] if cleaned.startswith("~/") else ""
        candidate = home_dir / rel if rel else home_dir
    else:
        p = Path(cleaned).expanduser()
        candidate = p if p.is_absolute() else (repo_root / p)
    return candidate.resolve(strict=False)


class VisionInspector:
    """Validates local image files and inspects them via LocalLLMClient.vision_completion."""

    def __init__(
        self,
        *,
        llm_client: LocalLLMClient,
        config: DaemonConfig | None = None,
        repo_root: Path | None = None,
        home_dir: Path | None = None,
        prompt_registry: PromptRegistry | None = None,
        db: Any | None = None,
    ) -> None:
        self.llm_client = llm_client
        self.config = config if config is not None else DaemonConfig()
        self.repo_root = (
            repo_root if repo_root is not None else Path(__file__).resolve().parents[4]
        ).resolve(strict=False)
        self.home_dir = (home_dir if home_dir is not None else Path.home()).resolve(strict=False)
        self.prompt_registry = prompt_registry
        self.db = db

    def default_prompt(self) -> str:
        """Resolve the default vision_inspector prompt for the local vision profile."""
        from assistant_agent.agent.prompts import (
            resolve_prompt_target,
            resolve_worker_system_prompt,
        )

        profile = self.config.get_profile("vision")
        target = resolve_prompt_target(
            "vision",
            self.config.model_profiles,
            model_profile=profile,
        )
        return resolve_worker_system_prompt(
            "vision_inspector",
            registry=self.prompt_registry,
            db=self.db,
            target=target,
            fallback_text=DEFAULT_VISION_PROMPT,
        )

    async def inspect_image(
        self,
        path: str,
        prompt: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Validate image metadata/magic bytes and analyze via local vision model."""
        effective_prompt = self.default_prompt() if prompt is None else prompt
        clean_prompt = validate_vision_prompt(effective_prompt)
        resolved = resolve_vision_image_path(
            path,
            home_dir=self.home_dir,
            repo_root=self.repo_root,
        )

        suffix = resolved.suffix.lower()
        mime_type = SUPPORTED_IMAGE_MIME_TYPES.get(suffix)
        if mime_type is None:
            raise ValueError(
                f"Unsupported image extension {resolved.suffix!r}; "
                "allowed: .png, .jpg, .jpeg, .webp"
            )

        if not resolved.exists():
            raise FileNotFoundError(f"Image file not found: {resolved}")
        if not resolved.is_file():
            raise ValueError(f"Path is not a regular file: {resolved}")

        size_bytes = resolved.stat().st_size
        if size_bytes <= 0:
            raise ValueError(f"Image file is empty: {resolved}")
        if size_bytes > MAX_IMAGE_BYTES:
            raise ValueError(
                f"Image file exceeds 10 MiB limit ({size_bytes} > {MAX_IMAGE_BYTES} bytes)"
            )

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "path": str(resolved),
                "mime_type": mime_type,
                "size_bytes": size_bytes,
                "message": "Approval required to inspect this image with the local vision model.",
            }

        raw = resolved.read_bytes()
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError(
                f"Image file exceeds 10 MiB limit ({len(raw)} > {MAX_IMAGE_BYTES} bytes)"
            )
        if not verify_image_magic_bytes(raw, mime_type):
            raise ValueError(
                f"Image magic bytes do not match declared type {mime_type} for {resolved.name!r}"
            )

        b64 = base64.b64encode(raw).decode("ascii")
        data_uri = f"data:{mime_type};base64,{b64}"
        profile = self.config.get_profile("vision")
        llm_res = await self.llm_client.vision_completion(
            prompt=clean_prompt,
            image_data_uri=data_uri,
            profile=profile,
        )
        return {
            "ok": True,
            "dry_run": False,
            "path": str(resolved),
            "mime_type": mime_type,
            "size_bytes": len(raw),
            "model_profile": "vision",
            "analysis": llm_res["content"],
            "usage": llm_res.get("usage") or {},
        }
