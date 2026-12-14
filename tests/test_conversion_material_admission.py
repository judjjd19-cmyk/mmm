"""Material authority regression independent of individual gameplay domains."""
from copy import deepcopy

import pytest

from minecraft_mod_ai import conversion_material_admission as admission


def source():
    return {
        "original_requirement": "Convert a carried material at a placed processor.",
        "exact_source_record": {"kind": "registry", "purpose": "Material and output mapping"},
        "source_execution_behaviors": [{"record": {"trigger": "Use placed processor"}}],
        "source_registry_definitions": [],
        "materialized_item_targets": [
            {"id": "raw", "kind": "item"}, {"id": "processor", "kind": "block"},
            {"id": "finished", "kind": "item"}],
    }


def row():
    return {"kind": "crafting_recipe", "execution_owner": "runtime_action",
            "ingredients": ["raw", "raw", "processor"],
            "result": {"new_item_id": "record_entry", "role": "Data descriptor"},
            "runtime_details": "Processor must be present"}


def test_data_only_never_becomes_material(monkeypatch):
    monkeypatch.setattr(admission, "generate_fixed_template_value",
                        lambda *args, **kwargs: {"resource_role": "read_only_data"})
    progress = {}
    original = [row()]
    assert admission.admit_runtime_material_rows(None, source(), original, progress=progress) == []
    assert original == [row()]
    monkeypatch.setattr(admission, "generate_fixed_template_value",
                        lambda *a, **k: pytest.fail("receipt must replay"))
    assert admission.admit_runtime_material_rows(None, source(), original, progress=progress) == []


def test_nonconsumed_context_is_not_debited_and_descriptor_is_repaired(monkeypatch):
    answers = iter([
        {"resource_role": "material_transfer"},
        {"0": {"inputs": ["consumed_item", "consumed_item", "nonconsumed_context"],
               "output": "wrong_material"}},
        {"0": {"result": "finished", "runtime_details": "Processor must be present"}},
        {"0": {"inputs": ["consumed_item", "consumed_item"], "output": "produced_item"}},
    ])
    monkeypatch.setattr(admission, "generate_fixed_template_value",
                        lambda *args, **kwargs: next(answers))
    original = [row()]
    accepted = admission.admit_runtime_material_rows(None, source(), original)
    assert accepted == [{**row(), "ingredients": ["raw", "raw"], "result": "finished"}]
    assert original == [row()]
    assert next(answers, None) is None


def test_rejected_repair_is_not_published(monkeypatch):
    answers = iter([
        {"resource_role": "material_transfer"},
        {"0": {"inputs": ["consumed_item", "consumed_item", "nonconsumed_context"],
               "output": "wrong_material"}},
        {"0": {"result": "finished", "runtime_details": "Processor must be present"}},
        {"0": {"inputs": ["consumed_item", "consumed_item"], "output": "wrong_material"}},
    ])
    monkeypatch.setattr(admission, "generate_fixed_template_value",
                        lambda *args, **kwargs: next(answers))
    progress = {}
    with pytest.raises(ValueError, match="MATERIAL_TRANSFER_PORT_REPAIR_UNRESOLVED"):
        admission.admit_runtime_material_rows(None, source(), [row()], progress=progress)
    assert progress == {}


def test_receipt_is_bound_to_all_rows_not_only_risky_ports(monkeypatch):
    calls = []
    def author(*args, **kwargs):
        calls.append(1)
        return {"resource_role": "read_only_data"}
    monkeypatch.setattr(admission, "generate_fixed_template_value", author)
    progress = {}
    native = {"kind": "crafting_recipe", "execution_owner": "vanilla_recipe",
              "ingredients": ["raw"], "result": "finished", "runtime_details": ""}
    assert admission.admit_runtime_material_rows(
        None, source(), [row(), native], progress=progress) == [native]
    modified = {**native, "ingredients": ["raw", "raw"]}
    assert admission.admit_runtime_material_rows(
        None, source(), [row(), modified], progress=progress) == [modified]
    assert len(calls) == 2



def test_all_existing_item_mapping_still_requires_resource_authority(monkeypatch):
    original = [{**row(), "ingredients": ["raw"], "result": "finished"}]
    monkeypatch.setattr(admission, "generate_fixed_template_value",
                        lambda *a, **k: {"resource_role": "read_only_data"})
    assert admission.admit_runtime_material_rows(None, source(), original) == []


def test_final_port_gate_checks_only_changed_rows_and_never_accepts_context(monkeypatch):
    original = [("runtime_action", "crafting_recipe", ["raw"], "finished", ""),
                ("runtime_action", "crafting_recipe", ["raw"], "finished", "other")]
    changed = [("runtime_action", "crafting_recipe", ["processor"], "finished", ""),
               original[1]]
    seen = []
    def roles(router, src, rows):
        seen.append(rows)
        return {"0": {"inputs": ["nonconsumed_context"], "output": "produced_item"}}
    monkeypatch.setattr(admission, "_roles", roles)
    admission.verify_changed_material_ports(None, source(), original, original)
    assert seen == []
    with pytest.raises(ValueError, match="FINAL_PORT_REPAIR_UNRESOLVED"):
        admission.verify_changed_material_ports(None, source(), original, changed)
    assert list(seen[0]) == ["0"]



def test_ambiguous_data_resource_cannot_publish_native_recipe_either(monkeypatch):
    native = {"kind": "crafting_recipe", "execution_owner": "vanilla_recipe",
              "ingredients": ["raw"], "result": "finished", "runtime_details": ""}
    data_source = {**source(), "source_execution_behaviors": [],
                   "source_registry_definitions": []}
    calls = []
    def answer(*args, **kwargs):
        calls.append(1)
        return {"resource_role": "read_only_data"}
    monkeypatch.setattr(admission, "generate_fixed_template_value", answer)
    progress = {}
    assert admission.admit_runtime_material_rows(
        None, data_source, [native], progress=progress) == [native]
    assert not calls
    assert admission.admit_runtime_material_rows(
        None, data_source, [native], progress=progress,
        require_resource_authority=True) == []
    assert len(calls) == 1
    assert admission.admit_runtime_material_rows(
        None, data_source, [native], progress=progress,
        require_resource_authority=True) == []
    assert len(calls) == 1


def test_generic_resource_owner_is_resolved_before_recipe_authoring(monkeypatch):
    from minecraft_mod_ai.source_recipe_collection import materialize_recipe_collection
    class Router:
        def generate_text(self, *args, **kwargs):
            raise AssertionError("The router must not generate recipe rows")
    seen = []
    def answer(*args, **kwargs):
        import json
        payload = json.loads(args[2][-1]["content"])
        assert payload["candidate_rows"] == {}
        seen.append(payload["source"]["exact_source_record"])
        return {"resource_role": "read_only_data"}
    monkeypatch.setattr(admission, "generate_fixed_template_value", answer)
    entities = {"raw": {"kind": "item", "role": "raw material"}}
    before = deepcopy(entities)
    record = {"kind": "registry", "purpose": "Configuration lookup",
              "source_requirement_id": "r"}
    transfers, progress = {}, {}
    for _ in range(2):
        assert materialize_recipe_collection(
            record, "Process raw material according to configuration", entities,
            source_record_index=0, router=Router(), require_resource_authority=True,
            runtime_conversions=transfers, progress=progress) == []
    assert entities == before and transfers == {}
    assert seen == [record]
    assert len(progress) == 1
