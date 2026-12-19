"""End-to-end 4-stage MMM v2 runner + CompleteModAISession bridge."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .behavior_author import author_all_hooks
from .compiler import CompiledModV2, compile_mod_spec_v2
from .repair_loop import CompileResult, RepairOutcome, compile_and_repair_v2
from .spec import validate_mod_spec_v2
from .spec_author import author_mod_spec_v2


@dataclass(frozen=True)
class V2RunConfig:
    minecraft_version: str = "26.2"
    loader: str = "fabric"
    mod_id: str | None = None
    run_build: bool = True
    run_gametest: bool = False
    max_repair_rounds: int = 3
    prepare_scaffold_fn: Callable[..., Path] | None = None
    gradle_runner: Any | None = None


@dataclass(frozen=True)
class V2RunResult:
    status: str
    mod_id: str
    project_root: str
    jar_path: str | None
    spec: dict[str, Any]
    compiled_java_files: tuple[str, ...]
    compiled_resource_files: tuple[str, ...]
    repair_rounds: int
    repaired_hooks: tuple[str, ...]
    build_report: dict[str, Any] | None
    unresolved_gates: tuple[str, ...]
    error: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["schema_version"] = "mmm/v2-run-result-v1"
        return payload


def _default_prepare_scaffold(
    project_root: Path,
    *,
    mod_id: str,
    display_name: str,
    package_name: str,
    minecraft_version: str,
    loader: str,
    cache_root: Path,
) -> Path:
    from ..fabric_official_template_provider import bootstrap_fabric_project
    from ..platform_catalog import adapter_for_target

    if project_root.exists() and (project_root / "build.gradle").is_file():
        return project_root
    adapter = adapter_for_target(minecraft_version, loader)
    mini_spec = SimpleNamespace(
        mod_id=mod_id,
        mod_name=display_name,
        package_name=package_name,
    )
    bootstrap_fabric_project(
        project_root=project_root,
        spec=mini_spec,
        adapter=adapter,
        cache_root=cache_root,
    )
    return project_root


def _read_build_log(report: Any) -> str:
    chunks: list[str] = []
    if getattr(report, "error", None):
        chunks.append(str(report.error))
    for cmd in getattr(report, "commands", ()) or ():
        log_path = getattr(cmd, "log_path", None)
        if log_path and Path(str(log_path)).is_file():
            chunks.append(Path(str(log_path)).read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


def _default_gradle_runner() -> Any:
    from ..runner import GradleRunner, production_gradle_cache_dir

    return GradleRunner(cache_dir=production_gradle_cache_dir())


def _compile_with_gradle(gradle_runner: Any) -> Callable[[Path], CompileResult]:
    def _run(project_root: Path) -> CompileResult:
        report = gradle_runner.compile_java(project_root)
        return CompileResult(passed=bool(report.passed()), log_text=_read_build_log(report))

    return _run


def _save_spec_receipt(project_root: Path, spec: Mapping[str, Any], compiled: CompiledModV2) -> None:
    meta_dir = project_root / ".minecraft_ai"
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / "mod-spec-v2.json").write_text(
        json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (meta_dir / "v2-compiled-manifest.json").write_text(
        json.dumps(
            {
                "mod_id": compiled.mod_id,
                "package_name": compiled.package_name,
                "main_class": compiled.main_class,
                "gametest_class": compiled.gametest_class,
                "java_files": list(compiled.java_files),
                "resource_files": list(compiled.resource_files),
                "hook_files": compiled.hook_files,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _finalize_build(
    project_root: Path,
    spec: dict[str, Any],
    compiled: CompiledModV2,
    outcome: RepairOutcome,
    *,
    run_build: bool,
    run_gametest: bool,
    gradle_runner: Any,
) -> V2RunResult:
    if not run_build:
        return V2RunResult(
            status="SOURCE_ONLY",
            mod_id=spec["mod_id"],
            project_root=str(project_root),
            jar_path=None,
            spec=spec,
            compiled_java_files=compiled.java_files,
            compiled_resource_files=compiled.resource_files,
            repair_rounds=outcome.rounds_used,
            repaired_hooks=outcome.repaired_hooks,
            build_report=None,
            unresolved_gates=("build:skipped",),
        )
    if not outcome.passed:
        return V2RunResult(
            status="COMPILE_FAILED",
            mod_id=spec["mod_id"],
            project_root=str(project_root),
            jar_path=None,
            spec=spec,
            compiled_java_files=compiled.java_files,
            compiled_resource_files=compiled.resource_files,
            repair_rounds=outcome.rounds_used,
            repaired_hooks=outcome.repaired_hooks,
            build_report={"status": "FAILED", "errors": outcome.last_errors},
            unresolved_gates=("compile:failed",),
            error="V2_COMPILE_FAILED",
        )
    report = gradle_runner.build(project_root, run_gametest=run_gametest)
    report_dict = report.to_dict() if hasattr(report, "to_dict") else {"status": str(report.status)}
    jar_path = getattr(report, "jar_path", None)
    passed = bool(report.passed())
    gates: list[str] = []
    if not passed:
        gates.append("build:failed")
    if not run_gametest:
        gates.append("runtime:not-verified")
    status = "VERIFIED_BUILD" if (passed and run_gametest) else ("BUILD_ONLY" if passed else "BUILD_FAILED")
    return V2RunResult(
        status=status,
        mod_id=spec["mod_id"],
        project_root=str(project_root),
        jar_path=str(jar_path) if jar_path else None,
        spec=spec,
        compiled_java_files=compiled.java_files,
        compiled_resource_files=compiled.resource_files,
        repair_rounds=outcome.rounds_used,
        repaired_hooks=outcome.repaired_hooks,
        build_report=report_dict,
        unresolved_gates=tuple(gates),
        error=None if passed else str(getattr(report, "error", "Gradle build failed")),
    )


def run_v2_pipeline(
    prompt: str,
    *,
    router: Any,
    workspace_root: str | Path,
    run_name: str = "v2-run",
    config: V2RunConfig | None = None,
    spec_override: Mapping[str, Any] | None = None,
) -> V2RunResult:
    """Execute the 4-stage MMM v2 Direct-Spec Compiler end-to-end."""
    cfg = config or V2RunConfig()
    spec = (
        validate_mod_spec_v2(spec_override)
        if spec_override is not None
        else author_mod_spec_v2(router, prompt, mod_id=cfg.mod_id)
    )
    resolved_mod_id = spec["mod_id"]
    package_name = f"ai.minecraft.generated.{resolved_mod_id}"
    ws_root = Path(workspace_root).expanduser().resolve()
    project_root = ws_root / Path(run_name).name / "workspaces" / resolved_mod_id
    cache_root = ws_root / ".cache/platform-bootstrap"

    scaffold_fn = cfg.prepare_scaffold_fn or _default_prepare_scaffold
    scaffold_fn(
        project_root,
        mod_id=resolved_mod_id,
        display_name=spec["display_name"],
        package_name=package_name,
        minecraft_version=cfg.minecraft_version,
        loader=cfg.loader,
        cache_root=cache_root,
    )

    compiled = compile_mod_spec_v2(spec, project_root, package_name=package_name)
    _save_spec_receipt(project_root, spec, compiled)
    author_all_hooks(router, spec, compiled, project_root)

    if not cfg.run_build:
        noop = RepairOutcome(passed=True, rounds_used=0, repaired_hooks=(), last_errors={}, last_log="")
        return _finalize_build(
            project_root, spec, compiled, noop,
            run_build=False, run_gametest=False, gradle_runner=None,
        )

    runner = cfg.gradle_runner or _default_gradle_runner()
    outcome = compile_and_repair_v2(
        router,
        spec,
        compiled,
        project_root,
        compile_fn=_compile_with_gradle(runner),
        max_rounds=cfg.max_repair_rounds,
    )
    return _finalize_build(
        project_root, spec, compiled, outcome,
        run_build=True, run_gametest=cfg.run_gametest, gradle_runner=runner,
    )


def to_complete_pipeline_result(v2_result: V2RunResult) -> Any:
    """Adapt V2RunResult to CompletePipelineResult for Colab/session compatibility."""
    from ..complete_orchestrator import CompletePipelineResult

    spec_hash = "sha256:" + hashlib.sha256(
        json.dumps(v2_result.spec, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return CompletePipelineResult(
        schema_version="mmm/complete-pipeline-v2",
        status=v2_result.status,
        project_root=v2_result.project_root,
        release_zip=None,
        jar_path=v2_result.jar_path,
        complete_proposal_hash=spec_hash,
        source_validation={
            "pipeline": "v2",
            "mod_id": v2_result.mod_id,
            "java_files": list(v2_result.compiled_java_files),
            "resource_files": list(v2_result.compiled_resource_files),
            "repair_rounds": v2_result.repair_rounds,
            "repaired_hooks": list(v2_result.repaired_hooks),
        },
        build_report=v2_result.build_report,
        jar_validation=None,
        module_receipts=tuple(
            {"module_id": h["id"], "kind": "v2_hook", "event": h["event"], "status": v2_result.status}
            for h in v2_result.spec.get("hooks", ())
        ),
        asset_receipt={"resource_count": len(v2_result.compiled_resource_files)},
        blockbench_receipts=(),
        runtime_receipt=None,
        playtest_receipt=None,
        visual_receipt=None,
        distribution_receipt=None,
        unresolved_gates=v2_result.unresolved_gates,
        release_ready=v2_result.status == "VERIFIED_BUILD",
        work_graph_hash=spec_hash,
        work_ledger_path="",
        run_resumed=False,
    )


def run_session_v2(
    session: Any,
    prompt: str,
    *,
    run_name: str = "complete-run",
    source_only: bool = False,
    run_gametest: bool = False,
    max_repair_rounds: int = 3,
    spec_override: Mapping[str, Any] | None = None,
) -> Any:
    """Bridge CompleteModAISession directly into MMM v2."""
    cfg = V2RunConfig(
        minecraft_version=session.minecraft_version or "26.2",
        loader=session.loader or "fabric",
        run_build=not source_only,
        run_gametest=run_gametest,
        max_repair_rounds=max_repair_rounds,
    )
    v2_result = run_v2_pipeline(
        prompt,
        router=session.router,
        workspace_root=session.workspace_root,
        run_name=run_name,
        config=cfg,
        spec_override=spec_override,
    )
    return session._persist_result_artifacts(to_complete_pipeline_result(v2_result), run_name=run_name)
