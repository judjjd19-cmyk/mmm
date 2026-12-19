"""Stage 3: Bounded per-hook Java method body authoring."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .compiler import CompiledModV2, render_hook_java
from .fabric_events import FABRIC_26_2_EVENTS, OFFICIAL_26_2_API_CHEATSHEET

_IMPORT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)+$")
_ALLOWED_IMPORT_PREFIXES = (
    "java.",
    "net.minecraft.",
    "net.fabricmc.",
    "com.mojang.",
)

HOOK_BODY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "extra_imports": {
            "type": "array",
            "maxItems": 20,
            "items": {"type": "string", "pattern": _IMPORT_RE.pattern},
        },
        "body": {"type": "string", "minLength": 1, "maxLength": 6000},
    },
    "required": ["extra_imports", "body"],
    "additionalProperties": False,
}

_HOOK_VALIDATOR = Draft202012Validator(HOOK_BODY_SCHEMA)

_SYSTEM_PROMPT = (
    "Implement ONLY the Java statements inside the given static handle(...) method body for a Fabric 26.2 mod.\n"
    "Rules:\n"
    '- Return JSON {"extra_imports": [...], "body": "..."}.\n'
    "- Do NOT include package declarations, class headers, method headers, or outer braces in body.\n"
    "- Use ONLY Minecraft 26.2 Official mappings and the generated ModBlocks/ModItems/ModState/ModEffects/ModDataComponents APIs.\n"
    "- NEVER use Yarn names (e.g. ActionResult, ServerWorld, World, Text.literal, Identifier.of) or old ResourceLocation.\n"
    "- Always guard client side when mutating server state: if (level.isClientSide()) return ...;\n"
    "- Ensure every code path returns a value matching return_type (when non-void)."
)


def _filter_imports(raw_imports: list[str], package_name: str) -> tuple[str, ...]:
    prefixes = (*_ALLOWED_IMPORT_PREFIXES, package_name + ".")
    return tuple(
        sorted({
            imp.strip()
            for imp in raw_imports
            if isinstance(imp, str)
            and _IMPORT_RE.fullmatch(imp.strip())
            and imp.strip().startswith(prefixes)
        })
    )


def author_single_hook(
    router: Any,
    spec: Mapping[str, Any],
    hook: Mapping[str, Any],
    compiled: CompiledModV2,
    project_root: Path,
    *,
    role: str = "coder",
    compiler_errors: list[str] | None = None,
    attempt: int = 0,
) -> str:
    """Author or repair one hook handler file and write it to disk."""
    contract = FABRIC_26_2_EVENTS[hook["event"]]
    rel_path = compiled.hook_files[hook["id"]]
    file_path = project_root / rel_path
    payload: dict[str, Any] = {
        "hook": dict(hook),
        "method_signature": f"public static {contract.return_type} handle({contract.param_list})",
        "default_return": contract.default_return,
        "generated_mod_api": compiled.api_summary,
        "official_api_reference": OFFICIAL_26_2_API_CHEATSHEET,
    }
    if compiler_errors:
        payload["previous_java_source"] = file_path.read_text(encoding="utf-8") if file_path.is_file() else ""
        payload["javac_errors"] = compiler_errors[:20]

    data_name = f"v2_hook_{hook['id']}" + (f"_repair_{attempt}" if attempt else "")
    reply = router.generate_structured_data(
        role,
        [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        data_name=data_name,
        parameters=HOOK_BODY_SCHEMA,
    )
    _HOOK_VALIDATOR.validate(reply)
    extra_imports = _filter_imports(reply["extra_imports"], compiled.package_name)
    source = render_hook_java(
        compiled.package_name,
        hook,
        body=reply["body"],
        extra_imports=extra_imports,
        has_components=bool(spec["data_components"]),
        has_effects=bool(spec["status_effects"]),
        has_block_entities=any(b.get("has_block_entity") for b in spec["blocks"]),
    )
    file_path.write_text(source, encoding="utf-8", newline="\n")
    return rel_path


def author_all_hooks(
    router: Any,
    spec: Mapping[str, Any],
    compiled: CompiledModV2,
    project_root: str | Path,
    *,
    role: str = "coder",
    max_workers: int = 4,
) -> dict[str, str]:
    """Author all hook bodies concurrently (1 LLM call per hook)."""
    root = Path(project_root).expanduser().resolve()
    hooks = list(spec["hooks"])
    if not hooks:
        return {}
    workers = max(1, min(int(max_workers), len(hooks)))
    if workers == 1:
        only = hooks[0]
        return {only["id"]: author_single_hook(router, spec, only, compiled, root, role=role)}
    written: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            hook["id"]: pool.submit(author_single_hook, router, spec, hook, compiled, root, role=role)
            for hook in hooks
        }
        for hid, fut in futures.items():
            written[hid] = fut.result()
    return written
