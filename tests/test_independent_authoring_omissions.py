"""Exhausted model authoring of one independent unit is not a full-run result."""

from copy import deepcopy

import pytest

from minecraft_mod_ai import content_design_graph, source_recipe_collection
from minecraft_mod_ai.structured_output import StructuredOutputValidationError


def _resource_context():
    return (
        {"data_resources": [
            {"kind": "runtime_conversion", "purpose": purpose,
             "source_requirement_id": owner}
            for owner, purpose in (
                ("r1", "first physical mapping"),
                ("r2", "second physical mapping"),
                ("r3", "third physical mapping"),
            )
        ]},
        [{"requirement_id": r, "requirement": f"Implement {r}"}
         for r in ("r1", "r2", "r3")],
    )


def _install_producers(monkeypatch, failure):
    monkeypatch.setattr(content_design_graph, "_typed_resource_definition_kind",
                        lambda *_a, **_k: "runtime_conversion")
    calls = []

    def materialize(row, _statement, entities, *, source_record_index,
                    runtime_conversions, **_kwargs):
        owner = row["source_requirement_id"]
        calls.append(owner)
        # Exercise rollback even when a producer made in-memory mutations
        # before its final validation failed.
        entities["item_" + owner] = {"kind": "item", "requirement_refs": [owner]}
        runtime_conversions[str(source_record_index)] = [{"result": "item_" + owner}]
        if owner == "r2":
            raise failure
        return [{"entity_id": "recipe_" + owner, "kind": "item",
                 "requirement_refs": [owner]}]

    monkeypatch.setattr(source_recipe_collection, "materialize_recipe_collection", materialize)
    return calls


def test_invalid_independent_producer_rolls_back_only_its_unit_and_keeps_next(monkeypatch):
    failure = StructuredOutputValidationError(output='{"units":[{},{}]}',
                                               errors=['$["units"] has non-unique elements'])
    failure.repair_attempts = 1
    calls = _install_producers(monkeypatch, failure)
    host, requirements = _resource_context()
    original = deepcopy(host)
    entities = {"existing": {"kind": "item", "requirement_refs": []}}
    conversions, omitted = {}, []
    created = content_design_graph._materialize_authored_resource_definitions(
        entities, host, requirements, router=object(), runtime_conversions=conversions,
        omissions=omitted,
    )
    assert calls == ["r1", "r2", "r3"]
    assert created == ("recipe_r1", "recipe_r3")
    assert set(entities) == {"existing", "item_r1", "recipe_r1", "item_r3", "recipe_r3"}
    assert set(conversions) == {"0", "2"}
    assert host == original
    assert len(omitted) == 1
    assert omitted[0]["source_ref"] == "resources_and_ui.data_resources[1]"
    assert omitted[0]["source_requirement_id"] == "r2"
    assert omitted[0]["status"] == "OMITTED_AFTER_AUTHORING_FAILURE"
    assert omitted[0]["failure_type"] == "StructuredOutputValidationError"

    from minecraft_mod_ai.authoring_omissions import KEY, authoring_omission_evidence
    design = {"authored_plan": {"content_design": {KEY: omitted}}}
    receipts, gates = authoring_omission_evidence(design)
    assert receipts == omitted
    assert len(gates) == 1 and "authoring:" in gates[0]
    assert receipts[0]["source_record_sha256"]


def test_runtime_or_integrity_failure_is_not_reclassified_as_optional(monkeypatch):
    failure = OSError("disk failure")
    calls = _install_producers(monkeypatch, failure)
    host, requirements = _resource_context()
    entities, conversions, omitted = {}, {}, []
    with pytest.raises(OSError, match="disk failure"):
        content_design_graph._materialize_authored_resource_definitions(
            entities, host, requirements, router=object(), runtime_conversions=conversions,
            omissions=omitted,
        )
    assert calls == ["r1", "r2"]
    assert "item_r1" in entities and "item_r2" not in entities
    assert omitted == []


def test_old_strict_caller_cannot_accidentally_suppress_model_error(monkeypatch):
    failure = StructuredOutputValidationError(output="", errors=["invalid"])
    calls = _install_producers(monkeypatch, failure)
    host, requirements = _resource_context()
    with pytest.raises(StructuredOutputValidationError):
        content_design_graph._materialize_authored_resource_definitions(
            {}, host, requirements, router=object(), runtime_conversions={},
        )
    assert calls == ["r1", "r2"]


def test_exhausted_model_decoder_is_local_but_persisted_integrity_is_not():
    from json import JSONDecodeError
    from minecraft_mod_ai.authoring_omissions import recoverable_independent_authoring_error
    from minecraft_mod_ai.recipe_source_contract import TransferContractRejected

    decode = JSONDecodeError("invalid", "{", 1)
    assert not recoverable_independent_authoring_error(decode)
    decode.repair_attempts = 1
    assert recoverable_independent_authoring_error(decode)
    assert not recoverable_independent_authoring_error(TransferContractRejected("SOURCE_TRANSFER_RECEIPT_DRIFT"))
    assert recoverable_independent_authoring_error(TransferContractRejected("SOURCE_TRANSFER_REVIEW_REJECTED: coverage"))
    assert not recoverable_independent_authoring_error(content_design_graph.SlotFillError(
        "CONTENT_RESOURCE_SOURCE_IDENTITY_CONFLICT: existing"))


def test_persisted_omission_is_not_a_release_gate_pass_or_a_completed_cache():
    from minecraft_mod_ai.authoring_omissions import (
        KEY, authoring_omission_evidence, make_authoring_omission, needs_authoring_retry,
    )
    omitted = make_authoring_omission(
        "design/decision", "request1", {"statement": "a requested feature"},
        StructuredOutputValidationError(output="", errors=["invalid"]),
    )
    content = {KEY: [omitted]}
    assert needs_authoring_retry(content)
    assert not needs_authoring_retry({})
    receipts, gates = authoring_omission_evidence({"authored_plan": {"content_design": content}})
    assert len(receipts) == len(gates) == 1
    tampered = deepcopy(content)
    tampered[KEY][0]["source_record"]["statement"] = "different feature"
    with pytest.raises(ValueError, match="AUTHORING_OMISSION"):
        authoring_omission_evidence({"authored_plan": {"content_design": tampered}})
