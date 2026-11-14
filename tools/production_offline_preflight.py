"""Mandatory cheap real regression gate before hours of Minecraft model work.

Runs the tests that exercise observed 26-34 production failures plus durable
inference and runtime re-entry. No LLM, server, Gradle or Minecraft is invoked.
A PASS certifies only these offline contracts, not a successful mod build.
"""
from __future__ import annotations

import compileall
import os
import re
import subprocess
import sys
from pathlib import Path

_PRODUCTION_SMOKE_TESTS = (
    "tests/test_unverified_build_scope.py",
    "tests/test_host_generator_catalog_migration.py",
    "tests/test_host_runtime_integrity_drift.py",
    "tests/test_shared_target_retained_materialization.py",
    "tests/test_canonical_generator_scope_preflight.py",
    "tests/test_source_runtime_values.py",
    "tests/test_construction_behavior_state.py",
    "tests/test_host_rule_provenance.py",
    "tests/test_feature_execution_route.py",
    "tests/test_generation_evidence_controller.py",
    "tests/test_state_symbol_table_and_concern_validation.py",
    "tests/test_planner_state_authoring.py",
    "tests/test_state_atomic_schema_consistency.py",
    # Small-model bad-but-JSON-valid decisions and streaming non-progress paths.
    "tests/test_relation_matrix_batching.py",
    "tests/test_content_relation_capability_contract.py",
    "tests/test_llama_semantic_progress_watchdog.py",
    "tests/test_llama_completion_liveness_contract.py",
    "tests/test_incremental_java_semantic_liveness.py",
    "tests/test_host_callback_repair.py",
    "tests/test_runtime_gameplay_feedback_loop.py",
    "tests/test_colab_main_freshness.py",
    "tests/test_production_offline_preflight.py",
    # Graph/ledger/repair/compilation boundary: anticipates failures after the
    # first 120 jobs, not just failures at session initialization.
    "tests/test_artifact_checkpoint_concurrency.py",
    "tests/test_artifact_graph_executor.py",
    "tests/test_artifact_graph_event_driven.py",
    "tests/test_artifact_graph_execution_lifecycle.py",
    "tests/test_artifact_materializer.py",
    "tests/test_artifact_java_source_ports.py",
    "tests/test_execution_feedback_replan_contract.py",
    "tests/test_production_checkpoint_fingerprint.py",
    "tests/test_complete_final_validation_contract.py",
    "tests/test_playtest_acceptance_binding.py",
    "tests/test_production_ci_e2e_gate.py",
    "tests/test_feature_source_work_graph.py",
    "tests/test_request_action_repair.py",
    "tests/test_feature_source_owned_dispatch.py",
    "tests/test_generated_java_source_handoff.py",
    # Observability and cross-process journal replay are production safety
    # requirements, not optional post-hoc diagnostics.
    "tests/test_root_cause_observability.py",
    "tests/test_construction_journal_concurrent_replay.py",
    "tests/test_construction_java_member_journal.py",
    "tests/test_small_model_agent_policy_verification.py",
    "tests/test_verifier_receipt_truth_contract.py",
)


def run_offline_production_preflight(
    repository: str | Path,
    *,
    python_executable: str = sys.executable,
    test_paths: tuple[str, ...] = _PRODUCTION_SMOKE_TESTS,
    timeout_seconds: int = 300,
) -> None:
    """Fail before model inference if host contracts cannot pass real pytest.

    Missing tests or unavailable pytest are failures, never silent skips.
    Syntax checks cover *all* Python authoring sources, not only the twelve
    modules covered by the cheaper closure-scope guard.
    """
    root = Path(repository).resolve()
    missing = [name for name in test_paths if not (root / name).is_file()]
    if missing:
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TEST_FILES_MISSING: " + ", ".join(missing)
        )
    for folder in ("minecraft_mod_ai", "tools", "tests"):
        path = root / folder
        if not path.is_dir() or not compileall.compile_dir(
            str(path), quiet=2, force=True,
        ):
            raise RuntimeError("PRODUCTION_OFFLINE_SYNTAX_FAILED: " + folder)
    command = [
        python_executable, "-m", "pytest", "--noconftest", "-q",
        *test_paths,
    ]
    try:
        finished = subprocess.run(
            command, cwd=root, capture_output=True, text=True,
            timeout=timeout_seconds, check=False,
            env={**os.environ, "PYTHONUTF8": "1",
                 "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                 "PYTEST_ADDOPTS": ""},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TESTS_UNAVAILABLE_OR_TIMED_OUT: "
            + type(exc).__name__
        ) from exc
    if finished.returncode:
        detail = (finished.stdout + "\n" + finished.stderr)[-5000:]
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TESTS_FAILED: exit="
            + str(finished.returncode) + "\n" + detail
        )
    if re.search(r"\b[1-9][0-9]* passed\b", finished.stdout) is None:
        raise RuntimeError("PRODUCTION_OFFLINE_TESTS_NO_PASS: actual pytest executed no passing tests")
    # A nonzero successful-test count does not certify that the remaining
    # critical regressions ran. Reject even a single skipped/xfail/deselected
    # critical case rather than displaying a misleading green preflight.
    if re.search(r"\b[1-9][0-9]* (?:skipped|xfailed|xpassed|deselected)\b", finished.stdout):
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TESTS_INCOMPLETE: " + finished.stdout[-5000:]
        )
    summary = next(
        (line.strip() for line in reversed(finished.stdout.splitlines())
         if " passed" in line or " failed" in line),
        "pytest_exit_0",
    )[:160]
    print(
        "PRODUCTION_OFFLINE_PREFLIGHT: status=PASS "
        + "test_modules=" + str(len(test_paths))
        + " result=" + summary
        + " (not Minecraft E2E or gameplay certification)", flush=True,
    )


__all__ = ["run_offline_production_preflight"]
