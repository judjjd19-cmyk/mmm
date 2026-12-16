"""Cross-scope logical state must not collide in the Java accessor namespace."""
from copy import deepcopy

import pytest

from minecraft_mod_ai.construction_behavior_state import (
    _canonical_targets, _explicit_state_identity, _runtime_owned_state_reference,
    _validate_replayed_binding, reconcile_behavior_state,
)
from minecraft_mod_ai.scoped_behavior_identity import (
    KEY, allocate_qualified_name, apply_decision, conflict_groups, conflicting_fields,
    replay_decisions, scoped_state_name,
)
from minecraft_mod_ai.authored_plan import AuthoredPlan


@pytest.fixture(autouse=True)
def isolate_behavior_state_cache(monkeypatch):
    monkeypatch.delenv("MMM_COLAB_SETUP_RECEIPT", raising=False)
    monkeypatch.delenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", raising=False)


def variable(name="credits", kind="long", default="0"):
    return {"name": name, "owner": "server", "type": kind,
            "unit": "units", "default": default, "domain": "nonnegative"}


def plan(reads=(), writes=(), variables=None):
    behavior = {"behavior_id": "b1", "requirement_id": "r1", "intent": "Change charge",
                "source_quote": "Change charge", "trigger": "player interaction",
                "effects": "Change charge", "state_reads": list(reads), "state_writes": list(writes)}
    return AuthoredPlan(
        requested_prompt="Change charge", text="Original saved design",
        structured_sections={"state_model": {"specification": {"variables": variables or [variable()]}}},
        request_scope={"requirements": [{"requirement_id": "r1", "statement": "Change charge"}],
                       "behavior_requirements": [behavior]},
    )


class BindingRouter:
    def __init__(self, decisions=()):
        self.decisions = iter(decisions)
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, parameters, messages))
        combined = {}
        for field in parameters["properties"]:
            value = next(self.decisions)
            assert set(value) == {field}
            combined.update(value)
        return combined


def scalar_decisions():
    return [{"type": "int"}, {"unit": "units"}, {"default": "0"}, {"domain": "nonnegative"}]


def test_same_leaf_distinct_owners_allocate_distinct_canonical_symbols():
    p = plan(reads=["block.count", "world.count"], writes=["block.count", "world.count"])
    result = reconcile_behavior_state(BindingRouter(scalar_decisions() * 2), p)
    rows = result.structured_sections["state_model"]["specification"]["variables"]
    block, world = scoped_state_name("block", "count"), scoped_state_name("world", "count")
    assert _canonical_targets("block.count", rows) == (block,)
    assert _canonical_targets("world:count", rows) == (world,)
    assert _canonical_targets("count", rows) == tuple(sorted((block, world)))
    assert result.request_scope["behavior_requirements"][0]["state_writes"] == [block, world]
    assert {r["owner"] for r in rows if r["name"] in {block, world}} == {"block", "world"}
    assert reconcile_behavior_state(BindingRouter(), result).to_dict() == result.to_dict()


def test_new_scope_preserves_existing_unqualified_storage():
    p = plan(writes=["block.count"], variables=[variable("count", "int") | {"owner": "world"}])
    result = reconcile_behavior_state(BindingRouter(scalar_decisions()), p)
    rows = result.structured_sections["state_model"]["specification"]["variables"]
    assert rows[0]["name"] == "count" and rows[0]["owner"] == "world"
    assert rows[1]["name"] == scoped_state_name("block", "count")
    assert _canonical_targets("world.count", rows) == ("count",)
    assert _canonical_targets("block.count", rows) == (rows[1]["name"],)
    with pytest.raises(ValueError, match="QUALIFIED_OWNER_DRIFT"):
        _validate_replayed_binding("world.count", {
            "original_name": "world.count", "binding": "new_scalar_state",
            "state_name": rows[1]["name"], "variable": rows[1],
        }, rows)


def test_allocation_is_order_independent_for_fresh_conflict():
    refs = ["world.charge", "block.charge"]
    conflicts = conflicting_fields(refs, _explicit_state_identity)
    first = [allocate_qualified_name(_explicit_state_identity(ref), [], conflicts) for ref in refs]
    second = [allocate_qualified_name(_explicit_state_identity(ref), [], conflicts) for ref in reversed(refs)]
    assert first == list(reversed(second))
    assert len(set(first)) == 2
    assert len(scoped_state_name("block", "x" * 128)) <= 128


def _grouped_plan():
    p = plan(writes=["world.tally"])
    row = p.request_scope["behavior_requirements"][0]
    row.update(intent="Record a successful operation", effects="Increment the shared tally.")
    p.request_scope["behavior_requirements"].append({
        **deepcopy(row), "behavior_id": "b2", "state_writes": ["block.tally"]})
    p.structured_sections["behavior_contract"] = {"specification": {
        "outputs": [{"source_requirement_id": "r1", "side_effect": "Increment tally for the current world."}]}}
    return p


def _groups(p):
    return conflict_groups(p.request_scope, p.structured_sections,
        p.structured_sections["state_model"]["specification"]["variables"],
        identity=_explicit_state_identity, canonical_targets=_canonical_targets,
        native_reference=_runtime_owned_state_reference)


def test_same_logical_value_is_resolved_before_storage_declaration():
    p = _grouped_plan()
    before = p.to_dict()
    group = next(iter(_groups(p).values()))
    witness = next(iter(group["witnesses"]))
    router = BindingRouter([{"resolution": "share:world.tally"}, {"witness": witness}, *scalar_decisions()])
    result = reconcile_behavior_state(router, p)
    rows = result.structured_sections["state_model"]["specification"]["variables"]
    assert [row["name"] for row in rows] == ["credits", "tally"]
    assert rows[-1]["owner"] == "world"
    assert [row["state_writes"] for row in result.request_scope["behavior_requirements"]] == [["tally"], ["tally"]]
    assert result.request_scope[KEY]
    assert p.to_dict() == before
    assert reconcile_behavior_state(BindingRouter(), result).to_dict() == result.to_dict()


def test_source_evidence_cannot_be_borrowed_from_another_requirement():
    p = _grouped_plan()
    p.structured_sections["behavior_contract"]["specification"]["outputs"][0]["source_requirement_id"] = "other"
    assert _groups(p) == {}


def test_unknown_or_drifted_owner_receipt_is_rejected():
    p = _grouped_plan()
    key, group = next(iter(_groups(p).items()))
    witness = next(iter(group["witnesses"]))
    decision = {"resolution": "share:world.tally", "witness": witness}
    p.request_scope[KEY] = {key: {"group": group, "decision": decision}}
    assert apply_decision(p.request_scope, group, decision)
    p.structured_sections["behavior_contract"]["specification"]["outputs"][0]["side_effect"] = "Different tally."
    with pytest.raises(ValueError, match="WITNESS_DRIFT"):
        replay_decisions(p.request_scope, p.structured_sections, _explicit_state_identity)


def test_unqualified_writer_cannot_bind_to_first_scope_by_sort_order():
    p = plan(writes=["block.count", "count", "world.count"])
    with pytest.raises(ValueError, match="CANONICAL_IDENTIFIER_AMBIGUOUS: count"):
        reconcile_behavior_state(BindingRouter(scalar_decisions() * 2), p)


def test_native_scope_cannot_be_disguised_as_generated_storage():
    row = variable(scoped_state_name("world", "time"), "long") | {"owner": "world"}
    assert _runtime_owned_state_reference("world.time", [row])
    assert _runtime_owned_state_reference("time", [row])
