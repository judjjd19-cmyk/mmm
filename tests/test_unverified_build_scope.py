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
    assert 'VERIFICATION_MODE = "Build only (JAR + GameTest)"' in settings
    assert "_VERIFICATION_PROFILES" in settings
    assert "ALLOW_UNVERIFIED_BUILD, RUN_RUNTIME, RUN_CLIENT, RUN_MINEFLAYER, RUN_VISUAL_REVIEW" in settings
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


def test_old_colab_notebook_with_disabled_external_checks_gets_real_build_scope(
    monkeypatch, capsys,
):
    from minecraft_mod_ai.colab_unverified_scope_compat import (
        normalize_legacy_colab_build_scope,
    )
    monkeypatch.setenv("MMM_COLAB_SETUP_RECEIPT", "real-colab-setup")
    old_options = _options(allow_unverified_build=False)
    recovered = normalize_legacy_colab_build_scope(old_options)
    assert recovered is not old_options
    assert recovered.allow_unverified_build is True
    assert recovered.run_runtime is False
    assert recovered.run_mineflayer is False
    assert recovered.run_visual_review is False
    assert recovered.publish_provider is None
    proposal = SimpleNamespace(external_runtime_required=True, modules=())
    recovered.validate()
    validate_external_execution_preflight(proposal, recovered)
    assert not runtime_verification_passed(
        required=True, runtime_receipt=None, playtest_receipt=None,
        visual_receipt=None,
    )
    assert "UNVERIFIED first build candidate" in capsys.readouterr().out


def test_unverified_scope_is_not_inferred_outside_colab(monkeypatch):
    from minecraft_mod_ai.colab_unverified_scope_compat import (
        normalize_legacy_colab_build_scope,
    )
    monkeypatch.delenv("MMM_COLAB_SETUP_RECEIPT", raising=False)
    strict = _options(allow_unverified_build=False)
    assert normalize_legacy_colab_build_scope(strict) is strict
    proposal = SimpleNamespace(external_runtime_required=True, modules=())
    with pytest.raises(Exception, match="external runtime verification"):
        validate_external_execution_preflight(proposal, strict)


@pytest.mark.parametrize("changed", [
    {"run_runtime": True, "run_mineflayer": True},
    {"run_client": True},
    {"run_visual_review": True},
    {"publish_provider": "modrinth", "publish_project_id": "demo"},
    {"source_only": True},
])
def test_colab_recovery_never_bypasses_partial_checks_or_publication(
    monkeypatch, changed,
):
    from minecraft_mod_ai.colab_unverified_scope_compat import (
        normalize_legacy_colab_build_scope,
    )
    monkeypatch.setenv("MMM_COLAB_SETUP_RECEIPT", "receipt")
    options = _options(allow_unverified_build=False, **changed)
    assert normalize_legacy_colab_build_scope(options) is options


def test_new_notebook_explicit_unverified_flag_stays_unchanged(monkeypatch):
    from minecraft_mod_ai.colab_unverified_scope_compat import (
        normalize_legacy_colab_build_scope,
    )
    monkeypatch.setenv("MMM_COLAB_SETUP_RECEIPT", "receipt")
    modern = _options()
    assert normalize_legacy_colab_build_scope(modern) is modern


def test_public_api_normalizes_before_scaffold_and_generation():
    source = (Path(__file__).resolve().parents[1] /
              "minecraft_mod_ai" / "api.py").read_text(encoding="utf-8")
    assert source.index(
        "selected = normalize_legacy_colab_build_scope(selected)"
    ) < source.index("with _production_target_scope(self):", source.index("def build("))
    assert "selected.validate()" in source


def test_old_colab_options_are_normalized_on_actual_session_build_path(monkeypatch, tmp_path):
    """Replay the 31st log's public call without Minecraft, model or network."""
    from contextlib import nullcontext
    from minecraft_mod_ai import api as public_api

    monkeypatch.setenv("MMM_COLAB_SETUP_RECEIPT", '{"setup":"colab"}')
    monkeypatch.setattr(public_api, "_validate_internal_engine_preflight",
                        lambda: None)
    monkeypatch.setattr(public_api, "_production_target_scope",
                        lambda _session: nullcontext())
    monkeypatch.setattr(public_api, "_bound_platform_for_preflight",
                        lambda _session, _proposal: None)
    monkeypatch.setattr(public_api, "_prepare_production_scaffold",
                        lambda _session, _proposal, _platform: None)

    class _Approved:
        modules = ()

        @staticmethod
        def calculate_hash():
            return "approved-hash"

        def to_dict(self):
            return {"approval_hash": self.calculate_hash()}

    approved = _Approved()
    monkeypatch.setattr(public_api, "_production_proposal",
                        lambda _session, _proposal: approved)

    class _RecordingOrchestrator:
        def __init__(self):
            self.options = None
        def execute(self, proposal, **kwargs):
            assert proposal is approved
            assert kwargs["approval_hash"] == "approved-hash"
            self.options = kwargs["options"]
            return SimpleNamespace(status="BUILT_WITH_UNRESOLVED_GATES")

    session = public_api.CompleteModAISession.__new__(
        public_api.CompleteModAISession
    )
    session.output_root = tmp_path
    session.orchestrator = _RecordingOrchestrator()
    session.existing_input = None
    monkeypatch.setattr(session, "_persist_result_artifacts",
                        lambda result, run_name: result)
    reply = public_api.CompleteChatReply(
        message="approved", approval_hash="approved-hash",
        complete_proposal=approved,
    )
    result = session.build(
        reply, run_name="old-notebook", options=_options(
            allow_unverified_build=False
        ),
    )
    assert result.status == "BUILT_WITH_UNRESOLVED_GATES"
    assert session.orchestrator.options.allow_unverified_build is True
    assert session.orchestrator.options.run_runtime is False
    assert session.orchestrator.options.publish_provider is None
