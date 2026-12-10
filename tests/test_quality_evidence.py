from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest

from minecraft_mod_ai.production_contract import (
    ProductionContractError,
    compile_production_contract,
    evaluate_quality_contract,
)
from minecraft_mod_ai.quality_evidence import compile_quality_evidence

PROPOSAL_HASH = "sha256:" + "a" * 64


def _digest(character: str) -> str:
    return "sha256:" + character * 64


def _research_design() -> dict:
    return {
        "title": "Evidence fixture",
        "_technology_radar": {
            "schema_version": "mmm/technology-radar-page-v1",
            "aggregate_schema_version": "mmm/technology-radar-aggregate-v1",
            "radar_sha256": _digest("b"),
            "requirements": [{"requirement_id": "fabric-target"}],
            "pagination": {
                "offset": 0,
                "page_size": 50,
                "returned": 1,
                "total_requirements": 1,
                "next_cursor": "",
                "pages_collected": 1,
                "complete": True,
            },
            "collection_receipt": {
                "schema_version": "mmm/technology-page-collection-receipt-v1",
                "page_count": 1,
                "pages_sha256": _digest("c"),
            },
        },
        "_ecosystem_discovery": {
            "schema_version": "mmm/ecosystem-seed-bundle-v1",
            "aggregate_schema_version": "mmm/ecosystem-seed-aggregate-v1",
            "status": "available",
            "route_sha256": _digest("d"),
            "route_count": 2,
            "processed_route_count": 2,
            "remaining_route_count": 0,
            "next_route_cursor": "",
            "routes_complete": True,
            "errors": [],
            "collection_receipt": {
                "schema_version": "mmm/ecosystem-route-collection-receipt-v1",
                "route_page_count": 1,
                "route_pages_sha256": _digest("e"),
            },
        },
        "_technical_evidence": {
            "schema_version": "mmm/central-evidence-graph-v1",
            "evidence_sha256": _digest("f"),
            "domains": [{"domain_id": "fabric"}],
            "unresolved_official_domains": [],
        },
    }


def _module(module_id: str, kind: str = "item") -> dict:
    return {
        "module_id": module_id,
        "kind": kind,
        "config": {},
        "depends_on": [],
        "required_gates": [],
    }


def _compile(
    design: dict,
    *,
    prompt: str = "Add one independently tested item.",
    modules: list[dict] | None = None,
    assets: list[dict] | None = None,
):
    return compile_production_contract(
        requested_prompt=prompt,
        game_design=design,
        research_brief=None,
        modules=modules or [_module("tested_item")],
        assets=assets or [],
        acceptance_tests=[],
    )


def _baseline_inputs(tmp_path: Path, *, acceptance_tests=()) -> dict:
    report = tmp_path / "gametest.xml"
    report.write_text(
        '<testsuite tests="2" failures="0" errors="0" skipped="0">'
        '<testcase name="registry"/><testcase name="behavior"/>'
        "</testsuite>",
        encoding="utf-8",
    )
    jar = tmp_path / "mod.jar"
    jar.write_bytes(b"independently validated jar")
    inputs = {
        "source_validation": {
            "status": "PASS",
            "checks_run": 18,
            "findings": [],
            "observed_at": "2026-08-02T01:00:00+09:00",
        },
        "build_report": {
            "status": "PASS",
            "gradle_version": "8.5",
            "commands": [
                {"name": "clean_build", "exit_code": 0, "timed_out": False},
                {"name": "gametest", "exit_code": 0, "timed_out": False},
            ],
            "jar_path": str(jar),
            "gametest_report": str(report),
            "gametest_report_sha256": (
                "sha256:" + hashlib.sha256(report.read_bytes()).hexdigest()
            ),
            "observed_at": "2026-08-02T01:01:00+09:00",
        },
        "jar_validation": {
            "status": "PASS",
            "checks_run": 12,
            "findings": [],
        },
        "runtime_receipt": {
            "status": "PASS",
            "artifact_sha256": _digest("a"),
            "prepared": {
                "schema_version": "mmm/runtime-instance-v1",
                "minecraft_version": "1.20.1",
                "disposable": True,
            },
            "server": {
                "schema_version": "mmm/runtime-status-v1",
                "server_running": True,
                "server_log_lines": 34,
            },
        },
        "playtest_receipt": {
            "schema_version": "mmm/playtest-result-v3",
            "status": "PASS",
            "artifact_sha256": _digest("a"),
            "interaction_count": 1,
            "assertion_count": 1,
            "results": [
                {"action": "connect", "result": {"connected": True}},
                {"action": "use_item", "result": {"used": "example_item"},
                 "timestamp": "2026-08-02T00:00:01Z"},
                {"action": "wait_for",
                 "params": {"condition": {"type": "healthy"}},
                 "result": {"matched": True, "type": "healthy"},
                 "precondition": {"matched": False, "type": "healthy"}},
            ],
        },
    }
    if acceptance_tests:
        playtest = inputs["playtest_receipt"]
        # Every public acceptance claim must be tied to its own actual
        # interaction and matched wait_for observation, not an overall PASS.
        names = list(acceptance_tests)
        interaction, assertion = playtest["results"][1:]
        playtest["results"] = playtest["results"][:1]
        playtest["acceptance_tests"] = names
        playtest["covered_acceptance_tests"] = names
        playtest["acceptance_test_results"] = []
        for name in names:
            observed = {**copy.deepcopy(assertion), "acceptance_test": name}
            playtest["results"].extend([copy.deepcopy(interaction), observed])
            playtest["acceptance_test_results"].append({
                "test": name, "status": "PASS", "evidence": observed["result"],
            })
        playtest["interaction_count"] = playtest["assertion_count"] = len(names)
    return inputs


def _compile_call(compiled, design: dict, inputs: dict, **overrides):
    values = {
        "game_design": design,
        "source_validation": inputs.get("source_validation"),
        "build_report": inputs.get("build_report"),
        "jar_validation": inputs.get("jar_validation"),
        "module_receipts": inputs.get("module_receipts", ()),
        "asset_receipt": inputs.get("asset_receipt"),
        "blockbench_receipts": inputs.get("blockbench_receipts", ()),
        "runtime_receipt": inputs.get("runtime_receipt"),
        "playtest_receipt": inputs.get("playtest_receipt"),
        "visual_receipt": inputs.get("visual_receipt"),
    }
    values.update(overrides)
    return compile_quality_evidence(
        compiled.contract,
        PROPOSAL_HASH,
        **values,
    )


def test_integrated_build_gametest_counts_as_correctness_evidence(
    tmp_path: Path,
) -> None:
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    build = inputs["build_report"]
    build["commands"] = [
        {
            "name": "clean_build",
            "exit_code": 0,
            "timed_out": False,
        },
        {
            "name": "incremental_build",
            "command": ("gradle", "--daemon", "build", "--stacktrace"),
            "exit_code": 0,
            "timed_out": False,
        },
    ]
    build["gametest_mode"] = "integrated_build"
    build["gametest_task"] = "runGameTest"

    evidence = _compile_call(compiled, design, inputs)

    assert "correctness" in evidence
    refs = evidence["correctness"]["evidence_refs"]
    assert any(ref.startswith("fabric-gametest:") for ref in refs)


def test_integrated_build_without_real_build_task_is_not_gametest_evidence(
    tmp_path: Path,
) -> None:
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    build = inputs["build_report"]
    build["commands"] = [
        {
            "name": "clean_build",
            "exit_code": 0,
            "timed_out": False,
        },
        {
            "name": "incremental_build",
            "command": ("gradle", "--daemon", "compileJava", "--stacktrace"),
            "exit_code": 0,
            "timed_out": False,
        },
    ]
    build["gametest_mode"] = "integrated_build"
    build["gametest_task"] = "runGameTest"

    evidence = _compile_call(compiled, design, inputs)

    assert "correctness" not in evidence


def test_baseline_receipts_are_objective_stable_and_evaluator_compatible(
    tmp_path: Path,
) -> None:
    design = _research_design()
    prompt = "Research official Fabric compatibility, then add one independently tested item."
    feature = "add one independently tested item"
    start = prompt.index(feature)
    design["authored_plan"] = {
        "text": "Implement and test the item on the researched Fabric target.",
        "request_scope": {"requested_prompt": prompt, "requirements": [{
            "requirement_id": "source_tested_item", "statement": feature,
            "source_span": {"text": feature, "start": start, "end": start + len(feature)},
        }]},
    }
    module = _module("tested_item")
    module["config"]["requirement_refs"] = ["source_tested_item"]
    compiled = _compile(design, prompt=prompt, modules=[module])
    inputs = _baseline_inputs(tmp_path, acceptance_tests=compiled.acceptance_tests)
    first = _compile_call(compiled, design, inputs)
    assert set(first) == {"correctness", "build", "research", "runtime"}
    assert all(value["status"] == "PASS" for value in first.values())
    assert all(value["producer"] != value["verified_by"] for value in first.values())
    assert all("+00:00" in value["observed_at"] for value in first.values())

    changed_time = copy.deepcopy(inputs)
    changed_time["source_validation"]["observed_at"] = "2026-08-03T22:30:00-04:00"
    changed_time["build_report"]["observed_at"] = "2026-08-04T03:00:00+00:00"
    changed_time["playtest_receipt"]["results"][1]["timestamp"] = (
        "2030-01-01T00:00:00Z"
    )
    second = _compile_call(compiled, design, changed_time)
    assert {key: value["receipt_id"] for key, value in first.items()} == {
        key: value["receipt_id"] for key, value in second.items()
    }
    assert {key: value["evidence_refs"] for key, value in first.items()} == {
        key: value["evidence_refs"] for key, value in second.items()
    }
    report = evaluate_quality_contract(compiled.contract, first, PROPOSAL_HASH)
    assert report["overall_status"] == "PASS", [
        (item["dimension_id"], item["status"], item["reason"])
        for item in report["dimensions"]
    ]

    # The identical independent receipts cannot certify a plan whose
    # authored source requirement lost its implementation owner.
    missing = _compile(design, prompt=prompt, modules=[_module("tested_item")])
    rejected = evaluate_quality_contract(missing.contract, first, PROPOSAL_HASH)
    correctness = next(row for row in rejected["dimensions"] if row["dimension_id"] == "correctness")
    assert correctness["status"] == "MISSING"
    assert "direct implementation bindings" in correctness["reason"]


@pytest.mark.parametrize(
    "mutator",
    [
        lambda design: design["_technology_radar"]["pagination"].update(
            {"complete": False, "next_cursor": "next"}
        ),
        lambda design: design["_ecosystem_discovery"]["errors"].append(
            {"provider": "modrinth", "error_type": "timeout"}
        ),
        lambda design: design["_technical_evidence"][
            "unresolved_official_domains"
        ].append("networking"),
    ],
)
def test_research_pass_requires_exhaustion_and_no_unresolved_evidence(
    tmp_path: Path,
    mutator,
) -> None:
    design = _research_design()
    mutator(design)
    compiled = _compile(design, prompt="Research official Fabric compatibility, then add one independently tested item.")
    evidence = _compile_call(compiled, design, _baseline_inputs(tmp_path))
    assert "research" not in evidence


def test_completion_claim_is_not_evidence_and_large_receipt_sets_are_exhausted() -> None:
    design = {"title": "Scale test"}
    compiled = _compile(design, prompt="Run a game-scale performance workload.")
    performance = {
        "schema_version": "mmm/performance-validation-v1",
        "status": "PASS",
        "sample_count": 10000,
        "skipped_work_count": 0,
        "budgets": {
            "tick_ms": {"observed": 42, "limit": 50, "comparison": "lte"}
        },
    }
    receipts = tuple(
        {"module_id": f"module_{index:05d}", "records": []}
        for index in range(10000)
    ) + ({"nested": {"performance_validation": performance}},)
    empty_inputs = {
        "source_validation": None,
        "build_report": None,
        "jar_validation": None,
        "runtime_receipt": None,
        "playtest_receipt": None,
        "module_receipts": receipts,
    }
    evidence = _compile_call(compiled, design, empty_inputs)
    assert set(evidence) == {"performance"}
    assert evidence["performance"]["producer"] != evidence["performance"]["verified_by"]

    claimed = copy.deepcopy(performance)
    claimed["complete"] = True
    rejected = _compile_call(
        compiled,
        design,
        {
            **empty_inputs,
            "module_receipts": ({"performance_validation": claimed},),
        },
    )
    assert "performance" not in rejected


def test_game_design_must_match_the_contract_binding(tmp_path: Path) -> None:
    design = _research_design()
    compiled = _compile(design)
    changed = copy.deepcopy(design)
    changed["title"] = "Different design"
    with pytest.raises(ProductionContractError, match="game_design"):
        _compile_call(compiled, changed, _baseline_inputs(tmp_path))


def test_quality_gap_diagnostics_identify_missing_clean_build_and_gametest(
    tmp_path: Path,
) -> None:
    design = {"title": "Verified item"}
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    # A passing Gradle build is not a clean-build receipt; GameTest is valid.
    build = inputs["build_report"]
    build["commands"] = [
        {"name": "incremental_build", "command": ("gradle", "build"), "exit_code": 0, "timed_out": False},
        {"name": "gametest", "exit_code": 0, "timed_out": False},
    ]
    reasons: dict[str, str] = {}
    evidence = _compile_call(compiled, design, inputs, missing_reasons=reasons)
    assert "build" not in evidence
    assert "correctness" not in evidence
    assert "clean Gradle build receipt" in reasons["build"]
    assert "clean Gradle build receipt" in reasons["correctness"]
    assert "passing structured GameTest report" not in reasons["correctness"]

    # With a genuine clean-build command the baseline source/build/GameTest
    # adapter can issue receipts; research is still absent, never auto-passed.
    build["commands"][0]["name"] = "clean_build"
    evidence = _compile_call(compiled, design, inputs)
    assert "build" in evidence
    assert "correctness" in evidence
    assert "research" not in evidence


def test_quality_gap_diagnostics_never_replace_missing_runtime_evidence(
    tmp_path: Path,
) -> None:
    design = {"title": "Verified item"}
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    inputs["runtime_receipt"] = None
    inputs["playtest_receipt"] = None
    reasons: dict[str, str] = {}
    evidence = _compile_call(compiled, design, inputs, missing_reasons=reasons)
    assert "runtime" not in evidence
    assert "Minecraft runtime and interactive playtest" in reasons["runtime"]



def test_runtime_quality_cannot_promote_failed_wait_for_with_overall_pass(
    tmp_path: Path,
) -> None:
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path, acceptance_tests=compiled.acceptance_tests)

    # Control: a real matched wait_for is eligible for runtime evidence.
    assert "runtime" in _compile_call(compiled, design, inputs)

    falsified = copy.deepcopy(inputs)
    falsified["playtest_receipt"]["results"][2]["result"]["matched"] = False
    assert falsified["playtest_receipt"]["status"] == "PASS"
    assert "runtime" not in _compile_call(compiled, design, falsified)

    missing = copy.deepcopy(inputs)
    missing["playtest_receipt"]["results"].pop(2)
    missing["playtest_receipt"]["results"].append({"action": "inventory"})
    assert "runtime" not in _compile_call(compiled, design, missing)

    failed_runtime = copy.deepcopy(inputs)
    failed_runtime["runtime_receipt"]["status"] = "FAIL"
    assert "runtime" not in _compile_call(compiled, design, failed_runtime)

    mismatched = copy.deepcopy(inputs)
    mismatched["runtime_receipt"]["artifact_sha256"] = _digest("a")
    mismatched["playtest_receipt"]["artifact_sha256"] = _digest("b")
    assert "runtime" not in _compile_call(compiled, design, mismatched)

    missing_artifact = copy.deepcopy(inputs)
    missing_artifact["runtime_receipt"].pop("artifact_sha256")
    missing_artifact["playtest_receipt"].pop("artifact_sha256")
    assert "runtime" not in _compile_call(compiled, design, missing_artifact)

    failed_result = copy.deepcopy(inputs)
    failed_result["playtest_receipt"]["results"][1]["status"] = "FAIL"
    assert "runtime" not in _compile_call(compiled, design, failed_result)

    failed_acceptance = copy.deepcopy(inputs)
    failed_acceptance["playtest_receipt"]["acceptance_test_results"] = [{
        "test": "visible player effect", "status": "FAIL", "evidence": {},
    }]
    assert "runtime" not in _compile_call(compiled, design, failed_acceptance)


def test_runtime_quality_binds_public_acceptance_before_pass(tmp_path: Path) -> None:
    from minecraft_mod_ai.quality_evidence import _runtime_evidence

    inputs = _baseline_inputs(tmp_path)
    runtime = inputs["runtime_receipt"]
    playtest = inputs["playtest_receipt"]
    assert _runtime_evidence(runtime, playtest, ()) is not None
    assert _runtime_evidence(runtime, playtest, ("observed expected effect",)) is None

    bound = copy.deepcopy(playtest)
    bound["acceptance_tests"] = ["observed expected effect"]
    bound["covered_acceptance_tests"] = ["observed expected effect"]
    bound["acceptance_test_results"] = [{
        "test": "observed expected effect",
        "status": "PASS",
        "evidence": {"matched": True, "type": "healthy"},
    }]
    bound["results"][2]["acceptance_test"] = "observed expected effect"
    assert _runtime_evidence(runtime, bound, ("observed expected effect",)) is not None
    bound["acceptance_test_results"][0]["status"] = "FAIL"
    assert _runtime_evidence(runtime, bound, ("observed expected effect",)) is None



def test_runtime_quality_requires_actual_interaction_and_bound_assertion(tmp_path):
    from minecraft_mod_ai.quality_evidence import _runtime_evidence

    evidence = _baseline_inputs(tmp_path)
    runtime = evidence["runtime_receipt"]
    playtest = evidence["playtest_receipt"]
    assert _runtime_evidence(runtime, playtest) is not None

    no_action = copy.deepcopy(playtest)
    no_action["results"][1] = {"action": "inventory", "result": {}}
    assert _runtime_evidence(runtime, no_action) is None

    fake_count = copy.deepcopy(playtest)
    fake_count["assertion_count"] = 3
    assert _runtime_evidence(runtime, fake_count) is None

    failed_nested_effect = copy.deepcopy(playtest)
    failed_nested_effect["results"][1]["result"] = {"success": False}
    assert _runtime_evidence(runtime, failed_nested_effect) is None

    fake_acceptance = copy.deepcopy(playtest)
    fake_acceptance["acceptance_tests"] = ["mining actually grants ore"]
    fake_acceptance["covered_acceptance_tests"] = ["mining actually grants ore"]
    fake_acceptance["acceptance_test_results"] = [{
        "test": "mining actually grants ore",
        "status": "PASS",
        "evidence": {"matched": True},
    }]
    # A PASS claim disconnected from any physical wait_for is not accepted.
    assert _runtime_evidence(
        runtime, fake_acceptance, ("mining actually grants ore",)
    ) is None

@pytest.mark.parametrize("bad_findings", [
    ["an unparsed validator error"], [False], [{}],
    [{"severity": "critical", "code": "UNSAFE"}],
    [{"severity": "error", "code": "FAIL"}],
    [{"severity": "unknown", "code": "UNCHECKED"}],
])
def test_validation_receipts_reject_malformed_or_blocking_findings(tmp_path, bad_findings):
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)

    inputs["source_validation"]["findings"] = bad_findings
    source_evidence = _compile_call(compiled, design, inputs)
    assert "correctness" not in source_evidence

    inputs = _baseline_inputs(tmp_path)
    inputs["jar_validation"]["findings"] = bad_findings
    jar_evidence = _compile_call(compiled, design, inputs)
    assert "build" not in jar_evidence


def test_validation_receipts_preserve_nonblocking_warning(tmp_path):
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    inputs["source_validation"]["findings"] = [
        {"code": "DEPRECATED_API", "severity": "warning", "path": "src", "message": "API warning"},
    ]
    evidence = _compile_call(compiled, design, inputs)
    assert "correctness" in evidence


def test_quality_does_not_ignore_malformed_build_commands(tmp_path):
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    inputs["build_report"]["commands"].append("unparsed failed command")
    evidence = _compile_call(compiled, design, inputs)
    assert "correctness" not in evidence
    assert "build" not in evidence

@pytest.mark.parametrize("declared_count", ["0", "1", "3", "unknown"])
def test_gametest_junit_claim_cannot_disagree_with_actual_testcase_nodes(
    tmp_path: Path, declared_count: str
) -> None:
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    path = Path(inputs["build_report"]["gametest_report"])
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace('tests="2"', f'tests="{declared_count}"'), encoding="utf-8")
    # Bind the altered XML to a fresh hash to isolate the test-count gate.
    inputs["build_report"]["gametest_report_sha256"] = (
        "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    )
    evidence = _compile_call(compiled, design, inputs)
    assert "correctness" not in evidence


def test_gametest_quality_rejects_report_modified_after_successful_build(tmp_path):
    design = _research_design()
    compiled = _compile(design)
    inputs = _baseline_inputs(tmp_path)
    assert "correctness" in _compile_call(compiled, design, inputs)
    path = Path(inputs["build_report"]["gametest_report"])
    path.write_text(path.read_text() + " ", encoding="utf-8")
    assert "correctness" not in _compile_call(compiled, design, inputs)
    inputs["build_report"].pop("gametest_report_sha256")
    assert "correctness" not in _compile_call(compiled, design, inputs)

def test_runtime_evidence_accepts_verified_disconnect_not_failed_disconnect(tmp_path):
    from minecraft_mod_ai.quality_evidence import _runtime_evidence

    inputs = _baseline_inputs(tmp_path)
    runtime = inputs["runtime_receipt"]
    playtest = inputs["playtest_receipt"]
    playtest["results"].append({
        "action": "disconnect", "result": {"disconnected": True},
    })
    assert _runtime_evidence(runtime, playtest) is not None
    playtest["results"][-1]["result"]["disconnected"] = False
    assert _runtime_evidence(runtime, playtest) is None
