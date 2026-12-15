"""Resolve state planning gaps before the canonical Java state owner is built."""
import json

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.construction_behavior_state import reconcile_behavior_state
from minecraft_mod_ai.construction_planner import author_behavior_requirements
from minecraft_mod_ai.production_state_compiler import (
    compile_production_state_section,
    render_production_state_java,
)


@pytest.fixture(autouse=True)
def isolate_behavior_state_cache(monkeypatch):
    """Mock decisions must not share Colab production checkpoints.

    Checkpoint tests opt in explicitly with their own tmp_path. In particular,
    a Colab setup receipt otherwise enables caching even without a cache root.
    """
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


def new_state_decisions():
    return [{"binding": "new_scalar_state"}, {"owner": "server"}, {"type": "int"},
            {"unit": "charge"}, {"default": "0"}, {"domain": "nonnegative charge"}]


def test_missing_state_is_declared_before_production_and_original_is_preserved():
    original = plan(reads=["charge"], writes=["charge"])
    before = original.to_dict()
    router = BindingRouter(new_state_decisions())
    result = reconcile_behavior_state(router, original)
    state = compile_production_state_section(result)
    assert state["specification"]["variables"] == [variable(), variable("charge", "int") | {
        "unit": "charge", "domain": "nonnegative charge"}]
    java = render_production_state_java(state, package_name="example")
    assert "int readState_charge(" in java
    assert "writeState_charge(int value" in java
    assert original.to_dict() == before
    assert result.text == original.text
    assert len(router.calls) == 3


def test_world_observation_does_not_become_fake_persistent_scalar():
    original = plan(reads=["build_area_contents"], writes=["build_area_contents"])
    router = BindingRouter([{"binding": "world_state"}, {"observation": "actual blocks in the event world"}])
    result = reconcile_behavior_state(router, original)
    behavior = result.request_scope["behavior_requirements"][0]
    assert behavior["state_reads"] == behavior["state_writes"] == []
    assert behavior["runtime_state_reads"] == behavior["runtime_state_writes"] == ["build_area_contents"]
    assert result.structured_sections == original.structured_sections
    restored = author_behavior_requirements(result.request_scope, None)
    assert restored[0].runtime_state_writes == ("build_area_contents",)


def test_identifier_equivalent_alias_is_bound_by_host_without_model():
    router = BindingRouter()
    result = reconcile_behavior_state(router, plan(reads=["Credits"], writes=["Credits"]))
    assert result.request_scope["behavior_requirements"][0]["state_reads"] == ["credits"]
    assert router.calls == []
    binding = result.request_scope["behavior_state_bindings"]["Credits"]
    assert binding["state_name"] == "credits"
    assert binding["semantic_status"] == "host_verified_identifier_match"


def test_unrelated_reference_cannot_select_existing_canonical_state():
    router = BindingRouter([{"binding": "canonical_state"}])
    with pytest.raises(Exception):
        reconcile_behavior_state(router, plan(reads=["wallet"], writes=["wallet"]))
    assert router.calls[0][1]["properties"]["binding"]["enum"] == [
        "new_scalar_state", "world_state",
    ]


def test_replayed_unproven_alias_is_rejected():
    from minecraft_mod_ai.construction_behavior_state import _validate_replayed_binding
    with pytest.raises(ValueError, match="CANONICAL_MEANING_UNPROVEN"):
        _validate_replayed_binding("Wallet", {
            "original_name": "Wallet", "binding": "canonical_state", "state_name": "credits",
        }, [variable()])


def test_serialized_plan_cannot_bypass_alias_validation_on_fast_return():
    original = plan(reads=["credits"], writes=["credits"])
    original.request_scope["behavior_state_bindings"] = {
        "Wallet": {
            "original_name": "Wallet", "binding": "canonical_state",
            "state_name": "credits",
        },
    }
    with pytest.raises(ValueError, match="CANONICAL_MEANING_UNPROVEN"):
        reconcile_behavior_state(BindingRouter(), original)


def test_declared_state_keeps_exact_type_default_without_inference():
    original = plan(reads=["credits"], writes=["credits"], variables=[variable(default="12")])
    assert reconcile_behavior_state(BindingRouter(), original).to_dict() == original.to_dict()


def test_reconciled_round_trip_does_not_infer_or_declare_state_twice():
    result = reconcile_behavior_state(BindingRouter(new_state_decisions()), plan(writes=["charge"]))
    restored = AuthoredPlan.from_dict(json.loads(json.dumps(result.to_dict())))
    assert reconcile_behavior_state(BindingRouter(), restored).to_dict() == restored.to_dict()


def test_binding_checkpoint_restores_completed_choices(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    original = plan(writes=["charge"])
    first = reconcile_behavior_state(BindingRouter(new_state_decisions()), original)
    second = reconcile_behavior_state(BindingRouter(), original)
    assert first.to_dict() == second.to_dict()


def test_new_state_cannot_encode_an_aggregate_in_a_scalar_default():
    decisions = new_state_decisions()
    decisions[2] = {"type": "string"}
    decisions[4] = {"default": '{"hidden":"collection"}'}
    with pytest.raises(Exception, match="default|pattern"):
        reconcile_behavior_state(BindingRouter(decisions), plan(writes=["charge"]))



def test_reject_control_plane_label_as_new_scalar_owner():
    router = BindingRouter([
        {"binding": "new_scalar_state"},
        {"owner": "new_scalar_state"}, {"type": "int"},
    ])
    with pytest.raises(Exception):
        reconcile_behavior_state(router, plan(writes=["charge"]))
    assert len(router.calls) == 2
    choices = router.calls[1][1]["properties"]["owner"]["enum"]
    assert "new_scalar_state" not in choices
    assert "world_state" not in choices
    assert {"server", "player", "world", "entity"}.issubset(choices)


def test_scalar_owner_uses_constrained_schema_and_keeps_reference():
    router = BindingRouter([
        {"binding": "new_scalar_state"},
        {"owner": "player"},
        {"type": "int"}, {"unit": "charge"}, {"default": "0"},
        {"domain": "charge"},
    ])
    result = reconcile_behavior_state(router, plan(writes=["charge"]))
    variable_row = result.structured_sections["state_model"]["specification"]["variables"][-1]
    assert variable_row["owner"] == "player"
    assert variable_row["name"] == "charge"
    assert len(router.calls) == 3
    assert result.request_scope["behavior_requirements"][0]["state_writes"] == ["charge"]


def test_missing_read_only_state_cannot_be_invented_as_stored_value():
    router = BindingRouter()
    result = reconcile_behavior_state(router, plan(reads=["items in nearby containers"]))
    assert router.calls == []
    assert result.structured_sections == plan(reads=["items in nearby containers"]).structured_sections
    behavior = result.request_scope["behavior_requirements"][0]
    assert behavior["state_reads"] == []
    assert behavior["runtime_state_reads"] == ["items in nearby containers"]
    record = result.request_scope["behavior_state_bindings"]["items in nearby containers"]
    assert record["binding"] == "world_state"
    assert record["semantic_status"] == "host_classified_unbound_read"


def test_write_only_state_still_declares_real_scalar():
    router = BindingRouter(new_state_decisions())
    result = reconcile_behavior_state(router, plan(writes=["charge"]))
    assert result.request_scope["behavior_requirements"][0]["state_writes"] == ["charge"]
    assert result.structured_sections["state_model"]["specification"]["variables"][-1]["name"] == "charge"


def test_saved_control_plane_owner_cannot_be_reused():
    from minecraft_mod_ai.construction_behavior_state import _validate_replayed_binding
    with pytest.raises(ValueError, match="BEHAVIOR_STATE_OWNER_CONTROL_LABEL"):
        _validate_replayed_binding("charge", {
            "original_name": "charge", "binding": "new_scalar_state",
            "state_name": "charge",
            "variable": {"name": "charge", "owner": "world_state"},
        }, [variable()])


def test_final_state_validation_uses_inner_specification_not_wrapper():
    from minecraft_mod_ai.authored_structured_design import normalize_structured_sections
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    specification = {concern: [] for concern in DETAIL_RECORDS["state_model"]}
    specification["variables"] = [
        {**variable(name="capacity", kind="int"), "default": "not_a_number"}
    ]
    specification["inapplicable_concerns"] = []
    section = {"state_model": {
        "specification": specification, "constraint_evidence_refs": [],
    }}
    with pytest.raises(ValueError, match="STRUCTURED_STATE_VARIABLE_DEFAULT"):
        normalize_structured_sections(section)



def test_model_receives_only_the_unbound_requirement_context():
    router = BindingRouter(new_state_decisions())
    reconcile_behavior_state(router, plan(writes=["charge"]))
    payload = json.loads(router.calls[0][2][1]["content"])
    assert payload["original_state_reference"] == "charge"
    assert "required_uses" in payload
    # Canonical names were resolved by the host already. Never stream every
    # unrelated generated scalar back into the small model's prompt.
    assert "canonical_variables" not in payload


def test_new_scalar_owner_accepts_project_defined_runtime_identity():
    custom = variable()
    custom["owner"] = "guild"
    router = BindingRouter([
        {"binding": "new_scalar_state"}, {"owner": "guild"}, {"type": "int"},
        {"unit": "charge"}, {"default": "0"}, {"domain": "nonnegative"},
    ])
    result = reconcile_behavior_state(
        router, plan(writes=["charge"], variables=[custom]),
    )
    assert result.structured_sections["state_model"]["specification"]["variables"][-1]["owner"] == "guild"
    assert "guild" in router.calls[1][1]["properties"]["owner"]["enum"]



def test_prose_cannot_become_custom_owner_or_enter_owner_choices():
    prior = [variable("credits"), variable("territory")]
    prior[0]["owner"] = "available planets"
    prior[1]["owner"] = "player_currency/resources"
    router = BindingRouter([
        {"binding": "new_scalar_state"}, {"owner": "server"},
        {"type": "int"}, {"unit": "charge"}, {"default": "0"},
        {"domain": "nonnegative"},
    ])
    result = reconcile_behavior_state(
        router, plan(writes=["charge"], variables=prior),
    )
    allowed = router.calls[1][1]["properties"]["owner"]["enum"]
    assert "available planets" not in allowed
    assert "player_currency/resources" not in allowed
    assert result.structured_sections["state_model"]["specification"]["variables"][-1]["owner"] == "server"


def test_replayed_description_owner_is_invalid():
    from minecraft_mod_ai.construction_behavior_state import _validate_replayed_binding
    with pytest.raises(ValueError, match="BEHAVIOR_STATE_OWNER_CONTROL_LABEL"):
        _validate_replayed_binding("charge", {
            "original_name": "charge", "binding": "new_scalar_state",
            "state_name": "charge",
            "variable": {"name": "charge", "owner": "available planets"},
        }, [variable()])



def test_invalid_state_binding_is_not_saved_before_validation(tmp_path, monkeypatch):
    import minecraft_mod_ai.construction_behavior_state as state
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    original = plan(writes=["charge"])

    monkeypatch.setattr(state, "_binding", lambda *args, **kwargs: {
        "original_name": "charge", "binding": "world_state", "observation": "",
    })
    with pytest.raises(ValueError, match="BEHAVIOR_STATE_WORLD_OBSERVATION_REQUIRED"):
        reconcile_behavior_state(BindingRouter(), original)
    # An invalid model decision must not poison the replayed checkpoint.
    assert not list(tmp_path.rglob("state-bindings/*.json"))

    monkeypatch.setattr(state, "_binding", lambda *args, **kwargs: {
        "original_name": "charge", "binding": "world_state",
        "observation": "actual runtime observation",
    })
    resolved = reconcile_behavior_state(BindingRouter(), original)
    assert resolved.request_scope["behavior_state_bindings"]["charge"][
        "observation"] == "actual runtime observation"
    assert list(tmp_path.rglob("state-bindings/*.json"))



def test_journaled_scalar_group_does_not_replay_partial_invalid_decisions(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    original = plan(reads=["charge"], writes=["charge"])
    spec = {"language": "java", "target_path": "src/main/java/example/State.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}

    bad = new_state_decisions()
    bad[2] = {"type": "string"}
    bad[4] = {"default": '{"accidentally":"serialized_collection"}'}
    first = BindingRouter(bad)
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError
    with pytest.raises((ValueError, StructuredOutputValidationError)):
        reconcile_behavior_state(
            JournaledConstructionRouter(first, tmp_path, spec, context),
            original)
    assert not list(tmp_path.rglob("state-bindings/*.json"))

    second = BindingRouter(new_state_decisions())
    accepted = reconcile_behavior_state(
        JournaledConstructionRouter(second, tmp_path, spec, context),
        original)
    assert accepted.structured_sections["state_model"]["specification"][
        "variables"][-1]["name"] == "charge"
    assert len(second.calls) == 3
    assert list(tmp_path.rglob("state-bindings/*.json"))


def test_new_consumer_reuses_saved_opaque_scalar_without_redeclaration():
    from copy import deepcopy
    from dataclasses import replace
    reference = "delivery quota"
    first = reconcile_behavior_state(BindingRouter(new_state_decisions()), plan(writes=[reference]))
    scope = deepcopy(first.request_scope)
    writer = scope["behavior_requirements"][0]
    name = writer["state_writes"][0]
    assert name.startswith("state_")
    scope["behavior_requirements"].append({**writer, "behavior_id": "b2",
                                          "state_reads": [reference], "state_writes": []})
    router = BindingRouter()
    second = reconcile_behavior_state(router, replace(first, request_scope=scope))
    assert router.calls == []
    assert second.structured_sections == first.structured_sections
    assert second.request_scope["behavior_requirements"][1]["state_reads"] == [name]
    assert second.request_scope["behavior_state_bindings"] == first.request_scope["behavior_state_bindings"]


def test_new_consumer_reuses_exact_saved_runtime_observation():
    from copy import deepcopy
    from dataclasses import replace
    reference = "build_area_contents"
    first = reconcile_behavior_state(
        BindingRouter([{"binding": "world_state"}, {"observation": "actual blocks in the event world"}]),
        plan(writes=[reference]))
    scope = deepcopy(first.request_scope)
    scope["behavior_requirements"].append({"behavior_id": "b2", "requirement_id": "r1",
        "intent": "Read build area", "source_quote": "Change charge",
        "trigger": "player interaction", "effects": "Read build area",
        "state_reads": [reference], "state_writes": []})
    router = BindingRouter()
    second = reconcile_behavior_state(router, replace(first, request_scope=scope))
    assert router.calls == []
    assert second.request_scope["behavior_requirements"][1]["runtime_state_reads"] == [reference]
    assert second.request_scope["behavior_state_bindings"] == first.request_scope["behavior_state_bindings"]
    assert second.structured_sections == first.structured_sections


def test_saved_canonical_binding_reclassifies_runtime_refs_without_inference():
    from dataclasses import replace
    from copy import deepcopy
    original = plan(reads=["Credits"], writes=["Credits"])
    first = reconcile_behavior_state(BindingRouter(), original)
    scope = deepcopy(first.request_scope)
    behavior = scope["behavior_requirements"][0]
    behavior["state_reads"] = []
    behavior["state_writes"] = ["credits"]
    behavior["runtime_state_reads"] = ["Credits", "unbound_native_observation"]
    behavior["runtime_state_writes"] = ["Credits"]
    stale = replace(first, request_scope=scope)
    before = deepcopy(stale.to_dict())
    router = BindingRouter()
    result = reconcile_behavior_state(router, stale)
    actual = result.request_scope["behavior_requirements"][0]
    assert actual["state_reads"] == actual["state_writes"] == ["credits"]
    assert actual["runtime_state_reads"] == ["unbound_native_observation"]
    assert actual["runtime_state_writes"] == []
    assert result.typed_plan_ir == first.typed_plan_ir
    assert stale.to_dict() == before
    assert router.calls == []
    assert reconcile_behavior_state(router, result).to_dict() == result.to_dict()


def test_state_binding_cache_cannot_redirect_declared_state(tmp_path, monkeypatch):
    import minecraft_mod_ai.construction_behavior_state as state
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    original = plan(reads=["credits"], writes=["charge"])
    original_read = state._read_checkpoint
    def load(path, identity):
        result = original_read(path, identity)
        return {**result, "credits": json.dumps({
            "original_name": "credits", "binding": "world_state", "observation": "wrong owner"})}
    monkeypatch.setattr(state, "_read_checkpoint", load)
    resolved = reconcile_behavior_state(BindingRouter(new_state_decisions()), original)
    behavior = resolved.request_scope["behavior_requirements"][0]
    assert behavior["state_reads"] == ["credits"]
    assert behavior.get("runtime_state_reads", []) == []
    assert "credits" not in resolved.request_scope["behavior_state_bindings"]

def test_writer_declared_before_lexically_earlier_alias(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    p = plan(reads=["Charge"], writes=["charge"])
    router = BindingRouter(new_state_decisions())
    result = reconcile_behavior_state(router, p)
    row = result.request_scope["behavior_requirements"][0]
    assert row["state_reads"] == row["state_writes"] == ["charge"]
    assert not row.get("runtime_state_reads")
    assert len(router.calls) == 3
    replay = reconcile_behavior_state(BindingRouter(), p)
    assert replay.to_dict() == result.to_dict()


def test_existing_runtime_alias_is_restored_without_model():
    p = plan(variables=[variable("work_progress", "int") | {"owner": "block"}])
    behavior = p.request_scope["behavior_requirements"][0]
    ref = "block.work_progress"
    behavior["runtime_state_reads"] = [ref]
    p.request_scope["behavior_state_bindings"] = {
        ref: {"original_name": ref, "binding": "world_state", "observation": ref,
              "semantic_status": "host_classified_unbound_read"},
    }
    router = BindingRouter()
    result = reconcile_behavior_state(router, p)
    row = result.request_scope["behavior_requirements"][0]
    assert row["state_reads"] == ["work_progress"]
    assert row["runtime_state_reads"] == []
    assert result.request_scope["behavior_state_bindings"][ref]["binding"] == "canonical_state"
    assert router.calls == []


def test_qualified_field_declares_exact_owner_and_reuses_field():
    p = plan(reads=["WorkProgress"], writes=["block.work_progress"])
    router = BindingRouter([{"type": "int"},
                            {"unit": "steps"}, {"default": "0"}, {"domain": "nonnegative"}])
    result = reconcile_behavior_state(router, p)
    row = result.request_scope["behavior_requirements"][0]
    assert row["state_reads"] == row["state_writes"] == ["work_progress"]
    fields = result.structured_sections["state_model"]["specification"]["variables"]
    assert fields[-1] == {"name": "work_progress", "owner": "block", "type": "int",
                          "unit": "steps", "default": "0", "domain": "nonnegative"}


def test_qualified_field_cannot_select_same_name_on_other_scope():
    from minecraft_mod_ai.construction_behavior_state import _canonical_targets
    fields = [variable("work_progress", "int") | {"owner": "player"}]
    assert _canonical_targets("block.work_progress", fields) == ()
    assert _canonical_targets("player.work_progress", fields) == ("work_progress",)


def test_pinned_runtime_observation_is_not_promoted():
    p = plan()
    row = p.request_scope["behavior_requirements"][0]
    row["runtime_state_reads"] = ["credits"]
    p.request_scope["behavior_state_bindings"] = {
        "credits": {"original_name": "credits", "binding": "world_state",
                    "observation": "credits", "semantic_status": "host_classified_unbound_read",
                    "verified_symbol_ref": "actual:live:getCredits"},
    }
    result = reconcile_behavior_state(BindingRouter(), p)
    assert result.request_scope["behavior_requirements"][0]["runtime_state_reads"] == ["credits"]
    assert result.request_scope["behavior_requirements"][0]["state_reads"] == []



def test_legacy_scope_placeholder_with_writer_materializes_concrete_block_field():
    ref = "supported_owner_scope.work_progress"
    original = plan(reads=[ref], writes=[ref])
    router = BindingRouter([{"owner": "block"}, {"type": "int"},
                            {"unit": "steps"}, {"default": "0"}, {"domain": "nonnegative"}])
    result = reconcile_behavior_state(router, original)
    row = result.request_scope["behavior_requirements"][0]
    assert row["state_reads"] == row["state_writes"] == ["work_progress"]
    assert result.structured_sections["state_model"]["specification"]["variables"][-1] == {
        "name": "work_progress", "owner": "block", "type": "int",
        "unit": "steps", "default": "0", "domain": "nonnegative"}
    assert original.request_scope["behavior_requirements"][0]["state_reads"] == [ref]
    assert reconcile_behavior_state(BindingRouter(), result).to_dict() == result.to_dict()


def test_saved_placeholder_writer_is_reopened_without_losing_readers():
    ref = "supported_owner_scope.work_progress"
    original = plan()
    behavior = original.request_scope["behavior_requirements"][0]
    behavior.update(runtime_state_reads=[ref], runtime_state_writes=[ref])
    original.request_scope["behavior_state_bindings"] = {ref: {
        "original_name": ref, "binding": "world_state", "observation": "unverified runtime owner",
        "semantic_status": "model_authored_unverified"}}
    before = original.to_dict()
    result = reconcile_behavior_state(BindingRouter([
        {"owner": "block"}, {"type": "long"}, {"unit": "ticks"},
        {"default": "0"}, {"domain": "nonnegative"}]), original)
    row = result.request_scope["behavior_requirements"][0]
    assert row["state_reads"] == row["state_writes"] == ["work_progress"]
    assert row["runtime_state_reads"] == row["runtime_state_writes"] == []
    assert original.to_dict() == before
    assert reconcile_behavior_state(BindingRouter(), result).to_dict() == result.to_dict()


def test_placeholder_read_without_writer_does_not_invent_storage():
    ref = "supported_owner_scope.work_progress"
    router = BindingRouter()
    result = reconcile_behavior_state(router, plan(reads=[ref]))
    row = result.request_scope["behavior_requirements"][0]
    assert row["runtime_state_reads"] == [ref]
    assert row["state_reads"] == []
    assert router.calls == []


def test_placeholder_cannot_replace_pinned_source():
    ref = "supported_owner_scope.work_progress"
    original = plan()
    original.request_scope["behavior_requirements"][0]["runtime_state_writes"] = [ref]
    original.request_scope["behavior_state_bindings"] = {ref: {
        "original_name": ref, "binding": "world_state", "observation": "existing API",
        "verified_symbol_ref": "pinned:owner"}}
    with pytest.raises(ValueError, match="PLACEHOLDER_PINNED_OWNER"):
        reconcile_behavior_state(BindingRouter(), original)


def test_placeholder_cannot_become_native_state_clone():
    ref = "supported_owner_scope.health"
    with pytest.raises(ValueError, match="PLACEHOLDER_NATIVE_COLLISION"):
        reconcile_behavior_state(BindingRouter([{"owner": "player"}]), plan(writes=[ref]))


@pytest.mark.parametrize("scope", ["block", "player", "world"])
def test_saved_qualified_writer_reopens_without_native_producer(scope):
    ref = scope + ".work_progress"
    original = plan()
    behavior = original.request_scope["behavior_requirements"][0]
    behavior.update(runtime_state_reads=[ref], runtime_state_writes=[ref])
    original.request_scope["behavior_state_bindings"] = {ref: {
        "original_name": ref, "binding": "world_state", "observation": "invented field",
        "semantic_status": "model_authored_unverified"}}
    before = original.to_dict()
    result = reconcile_behavior_state(BindingRouter([
        {"type": "int"}, {"unit": "steps"}, {"default": "0"}, {"domain": "nonnegative"}]), original)
    row = result.request_scope["behavior_requirements"][0]
    assert row["state_reads"] == row["state_writes"] == ["work_progress"]
    assert row["runtime_state_reads"] == row["runtime_state_writes"] == []
    assert result.structured_sections["state_model"]["specification"]["variables"][-1]["owner"] == scope
    assert original.to_dict() == before
    assert reconcile_behavior_state(BindingRouter(), result).to_dict() == result.to_dict()


@pytest.mark.parametrize("ref,pinned", [("player.inventory", False), ("block.work_progress", True)])
def test_qualified_native_or_pinned_writer_is_not_cloned(ref, pinned):
    original = plan()
    row = original.request_scope["behavior_requirements"][0]
    row["runtime_state_writes"] = [ref]
    original.request_scope["behavior_state_bindings"] = {ref: {
        "original_name": ref, "binding": "world_state", "observation": ref,
        "semantic_status": "model_authored_unverified", **({"verified_symbol_ref": "real:api"} if pinned else {})}}
    result = reconcile_behavior_state(BindingRouter(), original)
    assert result.to_dict() == original.to_dict()
