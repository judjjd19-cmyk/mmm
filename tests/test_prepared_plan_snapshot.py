"""Failures before graph compilation still retain accepted production authoring."""
from types import SimpleNamespace
import json
import zipfile
import pytest
from minecraft_mod_ai.prepared_plan_snapshot import prepared_plan_snapshot, persist_prepared_plan
from minecraft_mod_ai.production_result_recovery import restore_plan_or_result
from minecraft_mod_ai.authored_plan import AuthoredPlan


def test_latest_prepared_stage_is_preserved_on_exception():
    saved = []
    a = SimpleNamespace(typed_plan_ir={"modules": [1]})
    b = SimpleNamespace(typed_plan_ir={"modules": [1, 2]})
    with pytest.raises(RuntimeError, match="compiler"):
        with prepared_plan_snapshot(saved.append):
            persist_prepared_plan(a)
            persist_prepared_plan(b)
            raise RuntimeError("compiler")
    persist_prepared_plan(a)
    assert saved == [a, b]


def test_pre_graph_zip_prefers_prepared_plan_and_does_not_invent_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(AuthoredPlan, "from_dict", staticmethod(
        lambda raw: SimpleNamespace(typed_plan_ir=raw["typed_plan_ir"])))
    raw = {"schema_version": "mmm/authored-plan-v2", "requested_prompt": "Build a machine",
           "typed_plan_ir": {}, "existing_input_sha256": ""}
    prepared = {**raw, "typed_plan_ir": {"modules": ["generated"]}}
    archive = tmp_path / "production-logs.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("plan/proposal.json", json.dumps(raw))
        z.writestr("plan/prepared-proposal.json", json.dumps(prepared))
    result = restore_plan_or_result(archive, workspace_root=tmp_path / "work",
                                     run_name="run", output_root=tmp_path / "output")
    assert json.loads(result.read_text()) == prepared
    assert not (tmp_path / "work").exists()


def test_recovery_rejects_prepared_plan_for_different_input(tmp_path, monkeypatch):
    monkeypatch.setattr(AuthoredPlan, "from_dict", staticmethod(
        lambda raw: SimpleNamespace(typed_plan_ir=raw["typed_plan_ir"])))
    raw = {"schema_version": "mmm/authored-plan-v2", "requested_prompt": "A",
           "typed_plan_ir": {}, "existing_input_sha256": ""}
    prepared = {**raw, "requested_prompt": "B", "typed_plan_ir": {"modules": [1]}}
    archive = tmp_path / "production-logs.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("plan/proposal.json", json.dumps(raw))
        z.writestr("plan/prepared-proposal.json", json.dumps(prepared))
    with pytest.raises(ValueError, match="RECOVERY_INPUT_IDENTITY_MISMATCH"):
        restore_plan_or_result(archive, workspace_root=tmp_path / "work",
                               run_name="run", output_root=tmp_path / "output")
