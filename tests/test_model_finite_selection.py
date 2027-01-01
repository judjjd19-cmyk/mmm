"""Real router admission and canonical decoding of bounded selection ports."""
from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator, ValidationError

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.block_instance_sampling_plan import _choose_group
from minecraft_mod_ai.block_state_identity import _choose_aliases
from minecraft_mod_ai.model_adapters.base import ModelConfigurationError
from minecraft_mod_ai.model_finite_selection import membership_schema, selected_members
from minecraft_mod_ai.model_output_atomicity_contract import (
    assert_atomic_model_schema, effective_model_transport_schema,
)
from minecraft_mod_ai.model_router import ModelRouter
from minecraft_mod_ai.structured_output import StructuredOutputValidationError
from minecraft_mod_ai.native_inventory_plan import (
    OPERATIONS, bind_inventory_plan, checked_inventory_plan,
)


class Router(ModelRouter):
    """Use the real admission, budget, request and output-validation code."""
    def __init__(self, answer):
        self._agent_require_fresh_evidence = False
        self.answer = answer
        self.requests = []
        self.adapter = SimpleNamespace(generate=self._generate)

    def _generate(self, request):
        self.requests.append(request)
        return json.dumps(self.answer)

    def _generation_adapter(self, role):
        return SimpleNamespace(adapter="llama_cpp"), self.adapter

    @contextmanager
    def _generation_scope(self, config):
        yield


def _schema(ids):
    return {"type": "object", "properties": {"members": membership_schema(ids)},
            "required": ["members"], "additionalProperties": False}


@pytest.mark.parametrize("ids", [(), ("a",), ("a", "b", "c", "d"),
                                 tuple("node_" + str(i) for i in range(32))])
def test_real_router_admits_closed_membership(ids):
    answer = {"members": {key: i % 2 == 0 for i, key in enumerate(reversed(ids))}}
    schema = _schema(ids)
    assert_atomic_model_schema(schema, surface="finite-selection")
    wire = effective_model_transport_schema(schema)
    assert wire["properties"]["members"]["additionalProperties"] is False
    assert set(wire["properties"]["members"].get("required", ())) == set(ids)
    Draft202012Validator(wire).validate(answer)
    router = Router(answer)
    result = router.generate_structured_data("planner",
        [{"role": "user", "content": "Select from the supplied finite catalogue."}],
        data_name="finite-selection", parameters=schema)
    assert len(router.requests) == 1
    assert selected_members(ids, result["members"]) == [key for key in ids if answer["members"][key]]
    assert router.requests[0].metadata["mmm_output_token_ceiling"] > 0


@pytest.mark.parametrize("invalid", [
    {"a": True},
    {"a": True, "b": False, "unknown": True},
    {"a": "true", "b": False},
    {"a": 1, "b": False},
    ["a", "a"],
    None,
])
def test_unapproved_missing_duplicate_list_and_untyped_ports_reject(invalid):
    ids = ("a", "b")
    with pytest.raises(ValueError, match="MODEL_SELECTION_PORTS_INVALID"):
        selected_members(ids, invalid)
    with pytest.raises(ValidationError):
        Draft202012Validator(_schema(ids)).validate({"members": invalid})
    with pytest.raises(StructuredOutputValidationError):
        Router({"members": invalid}).generate_structured_data("planner",
            [{"role": "user", "content": "Select a subset."}],
            data_name="finite-selection-invalid", parameters=_schema(ids))


def test_host_catalogue_cannot_repeat_ids():
    for bad in (("a", "a"), ("",), ("a", 1), "ab"):
        with pytest.raises(ValueError, match="MODEL_SELECTION_CATALOG_INVALID"):
            membership_schema(bad)


def test_original_failure_before_model_and_corrected_group_after():
    # Four registered variants reproduce the failed transport shape.
    # Only the host enforces uniqueness. The native sampler never receives it.
    candidates = {key: {"entity_id": key, "kind": "block", "requirement_refs": ["req"]}
                  for key in ("a", "b", "c", "d")}
    row = {"behavior_id": "advance", "requirement_id": "req",
           "trigger": "Each placed instance is evaluated periodically.",
           "effects": "Advance its own stored counter."}
    legacy = {"type": "object", "properties": {"blocks": {
        "type": "array", "items": {"type": "string", "enum": sorted(candidates)},
        "uniqueItems": True, "maxItems": len(candidates)}},
        "required": ["blocks"], "additionalProperties": False}
    legacy_router = Router({"blocks": ["a", "a"]})
    legacy_messages = [{"role": "user", "content": "Select physical owners."}]
    with pytest.raises(ModelConfigurationError, match="MODEL_SCHEMA_HOST_ONLY_CONSTRAINT.*uniqueItems"):
        assert_atomic_model_schema(legacy, surface="legacy sampler")
    assert legacy_router.generate_structured_data(
        "planner", legacy_messages, data_name="legacy_group", parameters=legacy
    ) == {"blocks": ["a"]}
    assert len(legacy_router.requests) == 2
    assert all("uniqueItems" not in r.response_schema["properties"]["blocks"]
               for r in legacy_router.requests)
    router = Router({"blocks": dict.fromkeys(candidates, True)})
    assert _choose_group(router, row, candidates) == sorted(candidates)
    assert len(router.requests) == 1
    router.answer = {"blocks": dict.fromkeys(candidates, False)}
    assert _choose_group(router, row, candidates) == []
    assert len(router.requests) == 2


def test_alias_decision_uses_real_router_and_retains_canonical_receipt():
    group = {"variables": [{"name": name} for name in ("stored", "alias", "other")],
             "stored_names": ["stored"]}
    router = Router({"canonical": "stored", "aliases": {"alias": True, "other": False}})
    assert _choose_aliases(router, group) == {"canonical": "stored", "aliases": ["alias"]}
    router.answer = {"canonical": "stored", "aliases": {"alias": False, "other": False}}
    assert _choose_aliases(router, group) == {"canonical": "KEEP_SEPARATE", "aliases": []}
    router.answer = {"canonical": "KEEP_SEPARATE", "aliases": {"alias": True, "other": False}}
    with pytest.raises(StructuredOutputValidationError):
        _choose_aliases(router, group)


def test_inventory_decisions_use_real_router_and_replay_receipts():
    row = {"behavior_id": "transfer", "requirement_id": "req",
           "trigger": "Player right-clicks a placed block",
           "effects": "Consume the held input and deliver the output to inventory."}
    plan = AuthoredPlan("original", "design", request_scope={"behavior_requirements": [row]},
        structured_sections={"state_model": {"specification": {"variables": []}}})
    router = Router({"operations": {key: key != "consume_inventory" for key in OPERATIONS},
                     "delivery": "inventory_only"})
    updated = bind_inventory_plan(router, plan, "26.2")
    assert checked_inventory_plan(updated)["transfer"]["operations"] == ["consume_held", "grant_inventory"]
    assert checked_inventory_plan(updated)["transfer"]["delivery"] == "inventory_only"
    assert bind_inventory_plan(router, updated, "26.2") is updated
    assert len(router.requests) == 1
