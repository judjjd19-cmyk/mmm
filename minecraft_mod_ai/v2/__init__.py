"""MMM v2: 4-Stage Direct-Spec Compiler for Minecraft 26.2 Fabric mods."""
from __future__ import annotations

from .behavior_author import HOOK_BODY_SCHEMA, author_all_hooks, author_single_hook
from .compiler import CompiledModV2, compile_mod_spec_v2, render_hook_java
from .fabric_events import FABRIC_26_2_EVENTS, OFFICIAL_26_2_API_CHEATSHEET, FabricEventContract
from .repair_loop import CompileResult, RepairOutcome, compile_and_repair_v2, parse_javac_errors
from .runner import V2RunConfig, V2RunResult, run_session_v2, run_v2_pipeline, to_complete_pipeline_result
from .spec import (
    MOD_SPEC_V2_SCHEMA,
    SUPPORTED_CODECS,
    SUPPORTED_EVENTS,
    SUPPORTED_STATE_TYPES,
    ModSpecV2Error,
    validate_mod_spec_v2,
)
from .spec_author import author_mod_spec_v2, normalize_mod_id

__all__ = [
    "CompiledModV2",
    "CompileResult",
    "FABRIC_26_2_EVENTS",
    "FabricEventContract",
    "HOOK_BODY_SCHEMA",
    "MOD_SPEC_V2_SCHEMA",
    "ModSpecV2Error",
    "OFFICIAL_26_2_API_CHEATSHEET",
    "RepairOutcome",
    "SUPPORTED_CODECS",
    "SUPPORTED_EVENTS",
    "SUPPORTED_STATE_TYPES",
    "V2RunConfig",
    "V2RunResult",
    "author_all_hooks",
    "author_mod_spec_v2",
    "author_single_hook",
    "compile_and_repair_v2",
    "compile_mod_spec_v2",
    "normalize_mod_id",
    "parse_javac_errors",
    "render_hook_java",
    "run_session_v2",
    "run_v2_pipeline",
    "to_complete_pipeline_result",
    "validate_mod_spec_v2",
]
