"""Mandatory cheap real regression gate before hours of Minecraft model work.

Runs the tests that exercise observed 26-34 production failures plus durable
inference and runtime re-entry. No LLM, server, Gradle or Minecraft is invoked.
A PASS certifies only these offline contracts, not a successful mod build.
"""
from __future__ import annotations

import os
import tempfile
import xml.etree.ElementTree as ET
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
    # Real typed collections and finite transitions are executable state
    # contracts, not arbitrary string placeholders. Validate the Java owner.
    "tests/test_production_state_compiler.py",
    "tests/test_host_typed_state_access.py",
    "tests/test_runtime_source_scheduler.py",
    "tests/test_runtime_registry_projection.py",
    "tests/test_registry_membership_constraints.py",
    "tests/test_host_authored_data_producer.py",
    "tests/test_generation_output_budget_structural.py",
    "tests/test_host_owned_source_production.py",
    "tests/test_complete_concern_authoring.py",
    # Guarantee every host-packed prose page stays inside the real decoder
    # bound, and that model-facing/accepted field schemas remain separate.
    "tests/test_worksheet_atomic_chunker.py",
    # Cross-language prose field saturation and source-ownership recovery.
    "tests/test_worksheet_semantic_completion.py",
    "tests/test_worksheet_atomic_proposition.py",
    "tests/test_worksheet_symbolic_expression.py",
    "tests/test_worksheet_causal_effects.py",
    "tests/test_worksheet_value_origins.py",
    "tests/test_unbounded_worksheet_continuation.py",
    "tests/test_planner_effective_decoder_budget.py",
    "tests/test_host_clock_schedule.py",
    "tests/test_host_tick_activation.py",
    "tests/test_host_rule_observation.py",
    # These source-bound predicate tests were previously omitted from the
    # mandatory preflight, letting a bad rule loop consume hundreds of model
    # requests before the first executable construction gate.
    "tests/test_host_rule_program.py",
    "tests/test_host_rule_provenance.py",
    "tests/test_host_rule_source_plans.py",
    "tests/test_source_owned_hook.py",
    "tests/test_source_owned_runtime_producers.py",
    "tests/test_source_owned_host_integration.py",
    "tests/test_host_trigger_runtime_coverage.py",
    "tests/test_source_platform_source_verifier.py",
    "tests/test_source_platform_production.py",
    "tests/test_first_pass_java_source.py",
    "tests/test_host_field_initializer.py",
    "tests/test_source_owned_producer_graph.py",
    # Source-record assignments must materialize independent work; generic
    # atomic source tests guard loss, duplicate effects and content skipping.
    "tests/test_source_platform_atomic_work.py",
    "tests/test_callback_state_scope_provenance.py",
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
    # Retired texture producers and their obsolete caches must stay unreachable.
    "tests/test_ai_texture_generation_retirement.py",
    # A registry can own multiple recipes; every produced recipe must be
    # attached to real item IDs and compile to the target version's resource.
    # A request-scope feature may not erase its concrete entrypoint/step DAG.
    "tests/test_authored_content_discovery_order.py",
    "tests/test_authored_gameplay_gui_floor.py",
    "tests/test_optional_resource_definition_contract.py",
    "tests/test_resource_leaf_pipeline.py",
    # Real failed Colab production: bounded Java decoder loops and durable
    # inference replay must pass before the first model construction step.
    "tests/test_java_json_decode_loop_recovery.py",
    "tests/test_construction_java_member_journal.py",
    "tests/test_llama_completion_liveness_contract.py",
    "tests/test_java_fragment_grammar.py",
    "tests/test_playtest_acceptance_binding.py",
    "tests/test_production_ci_e2e_gate.py",
    "tests/test_feature_source_work_graph.py",
    "tests/test_request_action_repair.py",
    "tests/test_feature_source_owned_dispatch.py",
    "tests/test_generated_java_source_handoff.py",
    # The new producer recovery and ABI contracts must run on fresh Colab
    # installs too, not only in the remote CI runner.
    "tests/test_generation_source_recovery.py",
    "tests/test_source_producer_abi.py",
    "tests/test_source_atom_retrieval_scope.py",
    "tests/test_source_cross_side_reads.py",
    "tests/test_incremental_java_producer_route.py",
    "tests/test_host_typed_member_author.py",
    "tests/test_typed_repair_context.py",
    "tests/test_typed_callback_and_incremental_types.py",
    "tests/test_incremental_java_calls.py",
    "tests/test_construction_host_member_repair.py",
    "tests/test_source_platform_data_compiler.py",
)


def _verified_pytest_results(junit: Path) -> tuple[int, int, int]:
    """Count executed passing tests from pytest JUnit, never console formatting."""
    if not junit.is_file():
        raise RuntimeError("PRODUCTION_OFFLINE_TESTS_JUNIT_MISSING: no pytest evidence")
    try:
        root = ET.parse(junit).getroot()
    except (OSError, ET.ParseError) as exc:
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TESTS_JUNIT_INVALID: " + type(exc).__name__
        ) from exc

    def tag_name(node: ET.Element) -> str:
        return node.tag.rsplit("}", 1)[-1]

    if tag_name(root) not in {"testsuites", "testsuite"}:
        raise RuntimeError("PRODUCTION_OFFLINE_TESTS_JUNIT_INVALID: unexpected root")
    cases = [node for node in root.iter() if tag_name(node) == "testcase"]
    skipped = failed = 0
    for case in cases:
        outcome = {tag_name(child) for child in case}
        skipped += "skipped" in outcome
        failed += bool(outcome & {"failure", "error"})
    passed = len(cases) - skipped - failed
    if failed:
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TESTS_JUNIT_INCONSISTENT: pytest exit=0 "
            + "but " + str(failed) + " failed/error case(s)"
        )
    if passed < 1:
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TESTS_NO_PASS: pytest exit=0 but JUnit has "
            + f"{len(cases)} test(s), {skipped} skipped, 0 passed"
        )
    return passed, skipped, len(cases)


def _pytest_failure_summary(junit: Path, *, limit: int = 12000) -> str:
    """Preserve every failing test identity even when pytest stdout is truncated."""
    if not junit.is_file():
        return "JUnit results absent"
    try:
        root = ET.parse(junit).getroot()
    except (OSError, ET.ParseError) as exc:
        return "JUnit results unreadable: " + type(exc).__name__
    failures = []
    for case in root.iter():
        if case.tag.rsplit("}", 1)[-1] != "testcase":
            continue
        failed = [child for child in case
                  if child.tag.rsplit("}", 1)[-1] in {"failure", "error"}]
        if not failed:
            continue
        name = str(case.get("classname") or "") + "::" + str(case.get("name") or "")
        # The END of a Python traceback contains the actual exception.
        detail = "\n".join(
            str(row.get("message") or "") + "\n" + str(row.text or "")[-1800:]
            for row in failed
        )
        failures.append(name + "\n" + detail)
    if not failures:
        return "JUnit reported no test failures"
    result = "FAILURE_CASES=" + str(len(failures)) + "\n" + "\n".join(
        item[:2500] for item in failures)
    return result[:limit]


def _validate_repository_python_syntax(root: Path) -> None:
    """Compile every source from bytes; never trust cached .pyc or hide errors.

    A green previous checkpoint cannot prove a newly uploaded source file is
    parseable. Inspect all modules and preserve concrete filenames/locations,
    including when more than one file was corrupted during source transport.
    No code is executed by compile().
    """
    failures: list[str] = []
    for folder in ("minecraft_mod_ai", "tools", "tests"):
        base = root / folder
        if not base.is_dir():
            failures.append(folder + ": missing source directory")
            continue
        for path in sorted(base.rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            try:
                compile(path.read_bytes(), relative, "exec", dont_inherit=True)
            except SyntaxError as exc:
                details = f"{relative}:{exc.lineno}:{exc.offset}: {exc.msg}"
                if exc.text:
                    details += " | " + exc.text.strip()[:250]
                failures.append(details)
            except (OSError, UnicodeError, ValueError) as exc:
                failures.append(
                    relative + ": " + type(exc).__name__ + ": " + str(exc))
    if failures:
        raise RuntimeError("PRODUCTION_OFFLINE_SYNTAX_FAILED:\n"
                           + "\n".join(failures))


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
    _validate_repository_python_syntax(root)
    # The earlier 46-file monolithic pytest could exceed 300 seconds even
    # when every test passed; its outer timeout then reported a misleading
    # production blocker. Partition by *test module*, preserve the exact
    # required test set, and verify every JUnit receipt separately.
    # No skipped module or synthetic green receipt can satisfy this gate.
    # Each batch is a bounded atomic receipt; 22-module batches repeatedly
    # exceeded the existing 300-second limit under real Windows/Java load.
    # Eight modules preserve the exact mandatory coverage with spare headroom.
    batch_size = 8
    batches = tuple(
        tuple(test_paths[offset:offset + batch_size])
        for offset in range(0, len(test_paths), batch_size)
    )
    if not batches or tuple(path for batch in batches for path in batch) != test_paths:
        raise RuntimeError("PRODUCTION_OFFLINE_PREFLIGHT_BATCH_COVERAGE_DRIFT")
    passed = skipped = total = 0
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="mmm-offline-pytest-") as reports_dir:
        for number, batch in enumerate(batches, 1):
            junit = Path(reports_dir) / ("results-" + str(number) + ".xml")
            command = [
                python_executable, "-m", "pytest", "--noconftest",
                "-o", "addopts=", "-q", "--junitxml", str(junit), *batch,
            ]
            print(
                "PRODUCTION_OFFLINE_PREFLIGHT: batch_start="
                + str(number) + "/" + str(len(batches))
                + " modules=" + str(len(batch)),
                flush=True,
            )
            try:
                finished = subprocess.run(
                    command, cwd=root, capture_output=True, text=True,
                    encoding="utf-8", errors="replace",
                    timeout=timeout_seconds, check=False,
                    env={
                        **os.environ,
                        "PYTHONUTF8": "1",
                        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                        "PYTEST_ADDOPTS": "",
                        # Offline pytest must never restore or publish real
                        # Colab/production model decisions. A shared state
                        # cache can cause test order to rewrite player scope:
                        # two tests with identical requests legitimately mock
                        # opposite model answers. Give each batch a disposable
                        # sandbox; individual tests also isolate their own
                        # semantic journals when testing conflicting choices.
                        "MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT": str(
                            Path(reports_dir) / "behavior-cache" / str(number)),
                    },
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(
                    "PRODUCTION_OFFLINE_TESTS_UNAVAILABLE_OR_TIMED_OUT: "
                    + "TimeoutExpired batch=" + str(number)
                    + " modules=" + repr(batch)
                ) from exc
            except OSError as exc:
                raise RuntimeError(
                    "PRODUCTION_OFFLINE_TESTS_UNAVAILABLE_OR_TIMED_OUT: "
                    + type(exc).__name__ + " batch=" + str(number)
                    + " modules=" + repr(batch)
                ) from exc
            if finished.returncode:
                summary = _pytest_failure_summary(junit)
                tail = (finished.stdout + "\n" + finished.stderr)[-1800:]
                detail = (
                    "batch=" + str(number) + "/" + str(len(batches))
                    + " exit=" + str(finished.returncode)
                    + "\n" + summary + "\n" + tail
                )
                failures.append(detail)
                print("PRODUCTION_OFFLINE_PREFLIGHT: batch_fail=" + detail, flush=True)
                # Independent pytest processes do not depend on a preceding
                # batch's success. Collect all failing modules in this run,
                # then fail the gate once. A failed batch contributes no PASS.
                continue
            batch_passed, batch_skipped, batch_total = _verified_pytest_results(junit)
            passed += batch_passed
            skipped += batch_skipped
            total += batch_total
            print(
                "PRODUCTION_OFFLINE_PREFLIGHT: batch_pass="
                + str(number) + "/" + str(len(batches))
                + " passed=" + str(batch_passed)
                + " skipped=" + str(batch_skipped),
                flush=True,
            )
    if failures:
        raise RuntimeError(
            "PRODUCTION_OFFLINE_TESTS_FAILED: " + failures[0]
            + ("\n" + "\n".join(failures[1:]) if len(failures) > 1 else "")
            + "\nfailed_batches=" + str(len(failures)) + "/" + str(len(batches))
        )
    if passed < 1 or total != passed + skipped:
        raise RuntimeError("PRODUCTION_OFFLINE_PREFLIGHT_UNVERIFIED_TEST_AGGREGATE")

    print(
        "PRODUCTION_OFFLINE_PREFLIGHT: status=PASS "
        + "test_modules=" + str(len(test_paths))
        + f" result={passed} passed, {skipped} skipped ({total} cases)"
        + " (not Minecraft E2E or gameplay certification)", flush=True,
    )


__all__ = ["run_offline_production_preflight"]
