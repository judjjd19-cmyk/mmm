"""Unverified build scope cannot weaken the approved runtime proof contract."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.complete_orchestrator import CompleteExecutionOptions
from minecraft_mod_ai.complete_preflight_contract import validate_external_execution_preflight
from minecraft_mod_ai.complete_runtime_evidence import (
    persisted_runtime_evidence,
    runtime_verification_passed,
)


def _options(**changes):
    settings = dict(
        run_runtime=False, run_client=False, run_mineflayer=False,
        run_visual_review=False, run_blockbench=True, run_jdt=False,
        allow_unverified_build=True,
    )
    settings.update(changes)
    return CompleteExecutionOptions(**settings)


def test_build_only_explicitly_accepted_without_claiming_runtime_evidence():
    proposal = SimpleNamespace(external_runtime_required=True, modules=())
    options = _options()
    options.validate()
    validate_external_execution_preflight(proposal, options)
    assert not runtime_verification_passed(
        required=proposal.external_runtime_required, runtime_receipt=None,
        playtest_receipt=None, visual_receipt=None,
    )
    assert persisted_runtime_evidence(
        None, required=True, artifact_sha256="sha256:" + "0" * 64
    )["status"] == "REQUIRED_NOT_RUN"


def test_missing_explicit_opt_out_still_rejected():
    proposal = SimpleNamespace(external_runtime_required=True, modules=())
    with pytest.raises(Exception, match="external runtime verification"):
        validate_external_execution_preflight(
            proposal, _options(allow_unverified_build=False)
        )


@pytest.mark.parametrize("field", [
    "run_runtime", "run_client", "run_mineflayer", "run_visual_review",
])
def test_build_only_refuses_partial_runtime_verification(field):
    proposal = SimpleNamespace(external_runtime_required=True, modules=())
    options = _options(**{field: True})
    with pytest.raises(Exception, match="allow_unverified_build"):
        options.validate()
    with pytest.raises(Exception, match="Unverified build scope"):
        validate_external_execution_preflight(proposal, options)


def test_build_only_cannot_publish_or_use_non_boolean_flag():
    with pytest.raises(Exception, match="cannot be published"):
        _options(publish_provider="modrinth", publish_project_id="demo").validate()
    with pytest.raises(Exception, match="must be boolean"):
        _options(allow_unverified_build="True").validate()


def test_notebook_scope_selected_and_checked_before_model_calls():
    notebook = json.loads(
        (Path(__file__).resolve().parents[1] /
         "M.M.M_Make_Mincraft_Mode_Colab.ipynb").read_text(encoding="utf-8")
    )
    cells = {item.get("id"): "".join(item.get("source", ())) for item in notebook["cells"]}
    settings, build = cells["configuration"], cells["build"]
    ast.parse(settings)
    ast.parse(build)
    assert "ALLOW_UNVERIFIED_BUILD = True" in settings
    assert "UNVERIFIED_BUILD_SCOPE_CONFLICT" in settings
    assert "RUNTIME_EVIDENCE_PREFLIGHT" in settings
    assert "allow_unverified_build=ALLOW_UNVERIFIED_BUILD" in build
    assert "SERVER_MINEFLAYER_OBSERVATION" in build


def test_production_status_preserves_unverified_evidence_and_release_gate():
    source = (Path(__file__).resolve().parents[1] /
              "minecraft_mod_ai" / "complete_orchestrator.py").read_text(encoding="utf-8")
    assert "unresolved.append('runtime:verification-incomplete')" in source
    assert "not normalized_unresolved" in source
    assert "if options.publish_provider and (not release_ready):" in source
    assert "status='VERIFIED' if release_ready else 'BUILT_WITH_UNRESOLVED_GATES'" in source


def test_server_plus_mineflayer_can_observe_without_client_or_visual(tmp_path):
    launcher = tmp_path / "fabric-server-launch.jar"
    launcher.write_bytes(b"test-launcher")
    proposal = SimpleNamespace(external_runtime_required=True, modules=(),
                               acceptance_tests=())
    options = _options(
        run_runtime=True, run_mineflayer=True, eula_accepted=True,
        server_launcher=str(launcher),
        playtest_actions=({"action": "wait_for", "params": {
            "condition": {"type": "inventory_contains", "item": "demo:test"}}},),
    )
    options.validate()
    validate_external_execution_preflight(proposal, options)
    assert not runtime_verification_passed(
        required=True, runtime_receipt=None, playtest_receipt=None,
        visual_receipt=None,
    )
