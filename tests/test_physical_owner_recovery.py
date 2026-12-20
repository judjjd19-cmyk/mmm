"""Physical catalogue repair must produce real, source-owned nodes."""
from copy import deepcopy

import pytest

from minecraft_mod_ai.physical_owner_recovery import (
    KEY, PhysicalHostSetUnresolved, catalogue_receipt, needs_physical_reauthoring,
    recover_owner_catalogue, relation_requirements,
)


def _source():
    entities = {
        "state": {"entity_id": "state", "kind": "block_entity", "role": "Placed instance state",
                  "requirement_refs": ["r"], "source_clauses": ["original"],
                  "implementation_obligations": ["Placed instance state"]},
        "unrelated": {"entity_id": "unrelated", "kind": "block", "role": "Unrelated object",
                      "requirement_refs": ["other"], "source_clauses": ["other"],
                      "implementation_obligations": ["Unrelated object"]},
    }
    owned = [
        {"requirement_id": "r", "requirement": "Grow a placed instance",
         "design_context": {"source_section": "request_scope"}},
        {"requirement_id": "other", "requirement": "Separate object",
         "design_context": {"source_section": "request_scope"}},
    ]
    physical = {"physical_instance_obligations": {"r": {
        "occurrences": {"server_tick": [{"source_requirement_id": "r", "trigger": "server_tick"}]},
        "source_records": [{"record_ref": "persistence.stored_state[0]",
                            "record": {"source_requirement_id": "r", "state": "growth"}}],
    }}}
    return entities, owned, physical


def _recover(entities, owned, physical, author):
    return recover_owner_catalogue(
        entities, PhysicalHostSetUnresolved("state"), owned, physical,
        author=author, collision_safe_id=lambda node, rid, graph: node["entity_id"],
        source_clause=lambda context: context["requirement"],
    )


def test_repair_is_source_scoped_and_transactional():
    entities, owned, physical = _source()
    original = deepcopy(entities)

    def author(context):
        assert context["requirement_id"] == "r"
        assert context["allowed_content_kinds"] == ["block"]
        assert context["minimum_entity_count"] == 0
        assert all(row["source_requirement_id"] == "r" for row in context["source_records"])
        assert context["design_context"]["unbound_state_type"]["entity_id"] == "state"
        return [{"entity_id": "plant", "kind": "block", "role": "Actual placed plant"}]

    result = _recover(entities, owned, physical, author)
    assert entities == original
    assert result["unrelated"] == original["unrelated"]
    assert result["state"] == original["state"]
    assert result["plant"]["requirement_refs"] == ["r"]
    assert result["plant"]["source_clauses"] == ["Grow a placed instance"]
    assert relation_requirements(owned, physical)[0]["source_records"][0]["trigger"] == "server_tick"
    assert "source_records" not in relation_requirements(owned, physical)[1]


def test_native_only_does_not_create_a_phantom_block():
    entities, owned, physical = _source()
    before = deepcopy(entities)
    with pytest.raises(PhysicalHostSetUnresolved, match="state"):
        _recover(entities, owned, physical, lambda context: [])
    assert entities == before


def test_invalid_owner_kind_does_not_modify_ledger():
    entities, owned, physical = _source()
    before = deepcopy(entities)
    with pytest.raises(ValueError, match="CONTENT_PHYSICAL_NONBLOCK_OWNER"):
        _recover(entities, owned, physical, lambda context: [
            {"entity_id": "plant", "kind": "block", "role": "Actual placed plant"},
            {"entity_id": "seed", "kind": "item", "role": "Seed"},
        ])
    assert entities == before


def test_receipt_rejects_implicit_or_missing_host_and_detects_drift():
    entities, owned, physical = _source()
    result = _recover(entities, owned, physical, lambda context: [
        {"entity_id": "plant", "kind": "block", "role": "Actual placed plant"}])
    design = {
        "_request_requirements": owned, "_content_entities": list(result.values()),
        "_physical_host_contracts": {"state": {"mode": "owned_block", "blocks": []}},
        "_content_relations": [],
    }
    assert needs_physical_reauthoring(design)
    with pytest.raises(PhysicalHostSetUnresolved):
        catalogue_receipt(design)
    design["_physical_host_contracts"]["state"] = {"mode": "existing_blocks", "blocks": ["plant"]}
    proof = {"attachment": "physical_block_entity_host",
             "contract": "mmm/content-edge-adjudication-v4",
             "requirement_id": "r", "source_clause": "Grow a placed instance"}
    design["_content_relations"].append({
        "source_id": "state", "target_id": "plant", "relation_type": "requires",
        "relation_evidence": proof,
    })
    design["modules"] = [{"module_id": "state", "kind": "block_entity"},
                         {"module_id": "plant", "kind": "block"}]
    design["_implementation_facts"] = [
        {"subject": "state", "fact_type": "BLOCK_ENTITY_EXISTS"},
        {"subject": "plant", "fact_type": "BLOCK_EXISTS"},
        {"subject": "state", "object": "plant", "fact_type": "CONTENT_RELATION",
         "value": {"relation": "requires", "relation_evidence": deepcopy(proof)}},
    ]
    design[KEY] = catalogue_receipt(design)
    assert not needs_physical_reauthoring(design)
    lowered_drift = deepcopy(design)
    lowered_drift["_implementation_facts"][-1]["value"]["relation_evidence"]["source_clause"] = "changed"
    assert needs_physical_reauthoring(lowered_drift)
    missing_producer = deepcopy(design)
    missing_producer["_implementation_facts"].pop(1)
    assert needs_physical_reauthoring(missing_producer)
    design["_content_relations"][0]["target_id"] = "unrelated"
    assert needs_physical_reauthoring(design)


def test_explicit_host_policy_survives_input_projection():
    from minecraft_mod_ai.task_template_input import task_context

    template = {"input_schema": {"type": "object", "properties": {}}}
    context = {"require_explicit_physical_hosts": True, "foreign": "discard"}
    assert task_context(template, context) == {"require_explicit_physical_hosts": True}


def test_physical_catalogue_closes_before_dependent_resource_authoring():
    from minecraft_mod_ai.physical_owner_recovery import close_owner_catalogue

    entities, owned, physical = _source()
    before = deepcopy(entities)
    phases = []

    def validate(context):
        assert context["physical_hosts_only"]
        assert context["require_explicit_physical_hosts"]
        phases.append(("validate", tuple(context["entity_ids"])))
        if "plant" not in context["entity_ids"]:
            raise PhysicalHostSetUnresolved("state")

    def author(context):
        phases.append(("author", context["requirement_id"]))
        return [{"entity_id": "plant", "kind": "block", "role": "Actual placed plant"}]

    closed = close_owner_catalogue(
        entities, owned, physical, "Grow a placed instance", validate=validate,
        author=author, collision_safe_id=lambda node, rid, graph: node["entity_id"],
        source_clause=lambda context: context["requirement"])
    assert list(closed) == ["state", "unrelated", "plant"]
    assert [phase[0] for phase in phases] == ["validate", "author", "validate"]
    assert entities == before


def test_recovery_context_falls_back_to_execution_behaviors_when_physical_obligations_absent():
    entities, owned, _ = _source()
    constraints = {"resource_execution_behaviors": [
        {"requirement_id": "r", "record": {"source_requirement_id": "r", "operation": "grow_step"}},
        {"requirement_id": "other", "record": {"source_requirement_id": "other", "operation": "unrelated"}},
    ]}
    seen = []

    def author(context):
        seen.append(context["source_records"])
        return [{"entity_id": "plant", "kind": "block", "role": "Actual placed plant"}]

    result = recover_owner_catalogue(
        entities, PhysicalHostSetUnresolved("state"), owned, constraints,
        author=author, collision_safe_id=lambda node, rid, graph: node["entity_id"],
        source_clause=lambda context: context["requirement"],
    )
    assert "plant" in result
    assert seen == [[{"source_requirement_id": "r", "operation": "grow_step"}]]


def test_close_owner_catalogue_retires_misclassified_runtime_subsystem_and_fails_closed_otherwise():
    from minecraft_mod_ai.physical_owner_recovery import close_owner_catalogue

    entities, owned, physical = _source()
    entities["state"]["role"] = "Server-side mod subsystem registered at mod_initialize on built-in blocks."
    before = deepcopy(entities)

    class Adjudicator:
        def __init__(self, decision):
            self.decision = decision
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, parameters))
            return {"classification": self.decision}

    def always_unresolved(context):
        if "state" in context["entity_ids"]:
            raise PhysicalHostSetUnresolved("state")

    retire_router = Adjudicator("runtime_subsystem_not_block_entity")
    retired = close_owner_catalogue(
        entities, owned, physical, "Grow a placed instance",
        validate=always_unresolved, author=lambda context: [],
        collision_safe_id=lambda node, rid, graph: node["entity_id"],
        source_clause=lambda context: context["requirement"],
        router=retire_router,
    )
    assert "state" not in retired and "unrelated" in retired
    assert entities == before
    assert retire_router.calls[0][0] == "adjudicate_unbound_block_entity_state"

    fail_router = Adjudicator("missing_physical_block_host")
    with pytest.raises(PhysicalHostSetUnresolved, match="state"):
        close_owner_catalogue(
            entities, owned, physical, "Grow a placed instance",
            validate=always_unresolved, author=lambda context: [],
            collision_safe_id=lambda node, rid, graph: node["entity_id"],
            source_clause=lambda context: context["requirement"],
            router=fail_router,
        )


@pytest.mark.parametrize("new_candidate", [False, True])
@pytest.mark.parametrize("runtime", [False, True])
def test_gameplay_storage_uses_parent_lifetime_and_rolls_back_rejected_blocks(new_candidate, runtime):
    import json
    from minecraft_mod_ai.physical_owner_recovery import close_owner_catalogue

    entities, owned, physical = _source()
    owned.append({"requirement_id": "entry", "requirement": "Update a tile",
                  "design_context": {"source_section": "integration",
                                     "gameplay_record": {"source_requirement_id": "r"}}})
    entities["state"]["requirement_refs"] = ["entry"]
    entities["machine"] = {"entity_id": "machine", "kind": "block", "role": "Placed machine",
                           "requirement_refs": ["r"], "implementation_obligations": ["Placed machine"],
                           "source_clauses": ["Grow a placed instance"]}
    lifetime = physical["physical_instance_obligations"]["r"]["source_records"][0]["record"]
    lifetime["scope"] = "world records keyed by dimension and tile"
    physical["resource_execution_behaviors"] = [
        {"requirement_id": "other", "record": {"scope": "unrelated"}}]
    before = deepcopy((entities, owned, physical))
    attempted = []
    discoveries = []
    decisions = []

    def select(context):
        states = [n for n in context["entities"] if n["kind"] == "block_entity"]
        if states:
            assert states[0]["requirement_refs"] == ["entry", "r"]
            assert lifetime in context["requirements"][0]["source_records"]
            attempted.append(set(context["entity_ids"]))
            raise PhysicalHostSetUnresolved("state")

    def discover(context):
        discoveries.append(context["requirement_id"])
        rows = [{"entity_id": "machine", "kind": "block", "role": "Reworded description"}]
        if new_candidate:
            rows.append({"entity_id": "unused", "kind": "block", "role": "Rejected candidate"})
        return rows

    class Classifier:
        def generate_structured_data(self, role, messages, **kwargs):
            payload = json.loads(messages[-1]["content"])
            assert lifetime in payload["behavior_records"]
            assert {"scope": "unrelated"} not in payload["behavior_records"]
            decisions.append(kwargs["data_name"])
            return {"classification": ("runtime_subsystem_not_block_entity" if runtime
                                       else "missing_physical_block_host")}

    def close():
        return close_owner_catalogue(
            entities, owned, physical, "Update a tile", validate=select, author=discover,
            collision_safe_id=lambda node, rid, graph: node["entity_id"],
            source_clause=lambda ctx: ctx["requirement"], router=Classifier())

    if runtime:
        assert close() == {k: v for k, v in entities.items() if k != "state"}
    else:
        with pytest.raises(PhysicalHostSetUnresolved, match="state"):
            close()
    assert attempted == [set(entities)] + ([set(entities) | {"unused"}] if new_candidate else [])
    assert discoveries == ["r"]
    assert decisions == ["adjudicate_unbound_block_entity_state"]
    assert (entities, owned, physical) == before


def test_parent_storage_witness_can_bind_a_real_block_without_recovery(monkeypatch):
    from minecraft_mod_ai import design_record_runtime as runtime
    from minecraft_mod_ai.content_relation_adjudication import resolve_physical_relation_phase
    from minecraft_mod_ai.physical_owner_recovery import close_owner_catalogue, relation_context

    entities, owned, physical = _source()
    owned.append({"requirement_id": "entry", "requirement": "Use the machine",
                  "design_context": {"gameplay_record": {"source_requirement_id": "r"}}})
    entities["state"]["requirement_refs"] = ["entry"]
    entities["machine"] = {"entity_id": "machine", "kind": "block", "role": "Placed machine",
                           "requirement_refs": ["r"], "implementation_obligations": ["Placed machine"]}
    storage = physical["physical_instance_obligations"]["r"]["source_records"][0]["record"]
    storage["scope"] = "The placed machine stores growth in its block entity."

    def choose(*args, **kwargs):
        witnesses = kwargs["selector_context"]["physical_host_selection"]["witnesses"]
        assert all(w["requirement_id"] != "other" for w in witnesses.values())
        witness = next(k for k, w in witnesses.items() if w["text"] == storage["scope"])
        return {"blocks": {"machine": True, "unrelated": False}, "witness": witness}

    def select(context):
        graph = {node["entity_id"]: node for node in context["entities"]}
        edges, contracts = resolve_physical_relation_phase(
            object(), {}, context, graph, progress=None, checkpoint=None)
        assert contracts["state"]["blocks"] == ["machine"]
        assert edges[0]["relation_evidence"]["requirement_id"] == "r"

    monkeypatch.setattr(runtime, "_relation_selector", choose)
    result = close_owner_catalogue(
        entities, owned, physical, "Grow", validate=select, author=lambda ctx: pytest.fail(),
        collision_safe_id=None, source_clause=lambda ctx: ctx["requirement"])
    assert result["state"]["requirement_refs"] == ["entry", "r"]
    assert entities["state"]["requirement_refs"] == ["entry"]
    select(relation_context("Grow", result, owned, physical, explicit=True))
