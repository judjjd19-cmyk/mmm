"""Muse GGUF runtime identity, verified assets and native speculative launch."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

MUSE_LLAMA_SOURCE_REF = "96585a55b40f7262bffabb0093e13ed3de24f4e7"
MUSE_PROFILES = frozenset({"Muse-Glimmer-1.5-30B-Nagi-v2", "Muse-Glimmer-1.5-30B-Omega", "t4_local", "t4_quality"})

def is_muse(config: Any) -> bool:
    return getattr(config, "extra", {}).get("runtime_contract") == "muse"

@lru_cache(maxsize=16)
def _verified_digest(path: str, size: int, mtime_ns: int, expected: str) -> str:
    with open(path, "rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        got = digest.hexdigest()
    if got != expected:
        raise RuntimeError("Muse GGUF SHA256 mismatch: " + path)
    return path

def verify_asset(path: str, expected: str) -> str:
    p = Path(path).resolve(strict=True)
    stat = p.stat()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("Muse asset requires pinned SHA256")
    return _verified_digest(str(p), stat.st_size, stat.st_mtime_ns, expected)

def resolve_draft(config: Any) -> str:
    from huggingface_hub import hf_hub_download
    extra = config.extra
    revision = extra["draft_revision"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise RuntimeError("Muse draft requires immutable revision")
    path = hf_hub_download(repo_id=extra["draft_repo_id"], filename=extra["draft_filename"], revision=revision)
    return verify_asset(path, extra["draft_sha256"])

def draft_args(config: Any) -> list[str]:
    return ["--model-draft", resolve_draft(config), "--spec-type", "draft-dflash",
            "--spec-draft-n-max", "15", "--spec-draft-ngl", "auto"]

def uses_total_structured_generation_budget(config: Any, request: Any) -> bool:
    """Muse reasoning is mandatory even at low effort; its JSON size is not a total decode limit.

    Keep the host's finite schema proof for validation and admission, but let
    native Muse's total reasoning + final response use the actual runtime
    allowance. No other family, unbounded prompt, or native field/tool mode
    is reclassified by this policy.
    """
    metadata = getattr(request, "metadata", {}) or {}
    return bool(
        is_muse(config)
        and isinstance(metadata, Mapping)
        and not (getattr(request, "tools", ()) or ())
        and getattr(request, "response_format", None) == "json"
        and isinstance(getattr(request, "response_schema", None), Mapping)
        and (metadata.get("role") == "planner"
             or metadata.get("mmm_strict_structured_data") is True)
        and int(metadata.get("mmm_output_token_ceiling") or 0) > 0
    )


def apply_payload(payload: dict[str, Any], config: Any, request: Any) -> dict[str, Any]:
    # Muse supports these four effort levels, not Qwen's enable_thinking/preserve_thinking.
    metadata = getattr(request, "metadata", {}) or {}
    action = bool(getattr(request, "tools", ()) or getattr(request, "response_format", None) == "json"
                  or metadata.get("mmm_force_non_thinking") or metadata.get("mmm_strict_source_data")
                  or metadata.get("mmm_java_source_frame"))
    effort = "low" if action else str(config.extra.get("thinking_reasoning_effort", "xhigh"))
    if effort not in {"low","medium","high","xhigh"}:
        raise ValueError("unsupported Muse reasoning effort")
    payload["reasoning_effort"] = effort
    payload.pop("chat_template_kwargs", None)
    return payload
