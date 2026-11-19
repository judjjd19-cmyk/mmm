"""Release attestation must require the actual host GameTest identity."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.complete_orchestrator import (
    CompleteProductionOrchestrator,
    file_sha256,
)


def _build(tmp_path, testcase_name, classname=""):
    report = tmp_path / "gametest-report.xml"
    klass = ' classname="' + classname + '"' if classname else ""
    report.write_text(
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        + '<testcase name="' + testcase_name + '"' + klass + '/>'
        + '</testsuite>',
        encoding="utf-8",
    )
    return {
        "status": "PASS",
        "gametest_mode": "integrated_build",
        "gametest_task": "runGameTest",
        "commands": [{
            "name": "incremental_build",
            "command": ["gradle", "build"], "exit_code": 0,
            "timed_out": False,
        }],
        "gametest_report": str(report),
        "gametest_report_sha256": file_sha256(report),
    }


@pytest.mark.parametrize("fake_name", [
    "demo_gametest:unrelated_bad_test_generated_registries_are_live",
    "demo_gametest:another_mod_game_tests_generated_registries_are_live",
    "demo:demo_mod_game_tests_generated_registries_are_live",
    "demo_gametest:demo_mod_game_tests_generated_registries_are_live_extra",
    "generatedRegistriesAreLive",
])
def test_wrong_native_or_unbound_case_cannot_prove_required_gameplay(fake_name, tmp_path):
    assert not CompleteProductionOrchestrator._gametest_receipt_passed(
        _build(tmp_path, fake_name), SimpleNamespace(mod_id="demo"),
    )


@pytest.mark.parametrize("valid_name", [
    "demo_gametest:demo_mod_game_tests_generated_registries_are_live",
    "DemoModGameTests.generatedRegistriesAreLive",
])
def test_exact_native_or_class_method_case_is_passed(valid_name, tmp_path):
    assert CompleteProductionOrchestrator._gametest_receipt_passed(
        _build(tmp_path, valid_name), SimpleNamespace(mod_id="demo"),
    )


def test_historical_split_class_and_method_must_have_class_identity(tmp_path):
    assert CompleteProductionOrchestrator._gametest_receipt_passed(
        _build(tmp_path, "generatedRegistriesAreLive", "example.DemoModGameTests"),
        SimpleNamespace(mod_id="demo"),
    )


def test_real_fabric_26_2_generated_host_case_name_is_supported(tmp_path):
    # Actual XML identity observed in Minecraft 26.2 running the M.M.M
    # generated Fabric 0.19.5 scaffold and dedicated GameTest mod.
    name = (
        "mmmsourceprobe_gametest:"
        "mmmsourceprobe_mod_game_tests_generated_registries_are_live"
    )
    assert CompleteProductionOrchestrator._gametest_receipt_passed(
        _build(tmp_path, name), SimpleNamespace(mod_id="mmmsourceprobe"),
    )
