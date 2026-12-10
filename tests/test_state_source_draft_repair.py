"""Replay the uploaded seasonal worksheet's structural failure classes."""
from copy import deepcopy
from dataclasses import dataclass
import pytest

from minecraft_mod_ai.state_source_draft_repair import (
    SOURCE_DRAFT, repair_source_state_drafts, assert_source_draft_owners,
    bind_source_draft_accesses, guard_nonboolean_refs,
)
from minecraft_mod_ai.authored_structured_design import normalize_structured_sections
from minecraft_mod_ai.typed_action_authoring import preflight_state_guard_semantics
from minecraft_mod_ai.request_runtime_ownership import author_runtime_ownership
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS


def ref(name, kind="state_ref"):
    return {"kind": kind, "name": name}


def write(value):
    return {"target": "current_season", "operator": "=", "value": value}


def literal(value):
    return {"kind": "literal", "value": value}


def fixture():
    spec = {key: [] for key in DETAIL_RECORDS["state_model"]}
    spec["inapplicable_concerns"] = []
    spec["variables"] = [{"name": "current_season", "owner": "world", "type": "string",
                          "unit": "unitless", "default": "spring",
                          "domain": "spring | summer | fall | winter"}]
    def transition(owner, trigger, context, mutation):
        return {"source_requirement_id": owner, "from_state": "idle", "to_state": "done",
                "trigger": trigger, "guard": {"kind": "and", "terms": [
                    ref(context, "context_ref"), ref("current_season")]}, "mutation": mutation}
    spec["transitions"] = [
        transition("crop", "Plant when seed season matches current season.", "held_seed_season_tag", []),
        transition("crop", "Accept the matching seed.", "held_seed_season_tag",
                   [write(ref("current_season", "context_ref"))]),
        {"source_requirement_id": "crop", "from_state": "idle", "to_state": "rejected",
         "trigger": "Reject mismatching seed", "guard": {"kind": "not", "term": ref("seed_matches", "context_ref")}, "mutation": []},
        transition("cook", "Open recipes matching current season.", "player_interacts_cooking_station", []),
        transition("cook", "Confirm cooking with evaluated seasonal ingredients.", "player_confirms_cook_action",
                   [write(ref("current_season"))]),
        {"source_requirement_id": "cook", "from_state": "done", "to_state": "idle",
         "trigger": "View dish", "guard": literal(True), "mutation": []},
    ]
    spec["updates"] = [
        {"source_requirement_id": "crop", "trigger": "Plant seed", "owner": "world", "mutation": []},
        {"source_requirement_id": "clock", "trigger": "Every 8 game days advance to next season; interaction only checks eligibility",
         "owner": "world", "mutation": [write(ref("current_season")), *[
             write(literal(value)) for value in ("summer", "fall", "winter", "spring")]]},
        {"source_requirement_id": "dish", "trigger": "Consume ingredients and produce dish", "owner": "world",
         "mutation": [write(ref("current_season")), write(ref("current_season"))]},
    ]
    behavior = {key: [] for key in DETAIL_RECORDS["behavior_contract"]}
    behavior["inapplicable_concerns"] = []
    behavior["outputs"] = [{"name": owner, "type": "effect", "visibility": "public",
                            "side_effect": owner + " source effect", "source_requirement_id": owner}
                           for owner in ("crop", "cook", "clock", "dish")]
    scope = {"requirements": [{"requirement_id": owner, "statement": owner + " feature",
                               "implementation_role": "gameplay"}
                              for owner in ("crop", "cook", "clock", "dish")]}
    return {"state_model": {"specification": spec, "constraint_evidence_refs": []},
            "behavior_contract": {"specification": behavior, "constraint_evidence_refs": []}}, scope


def test_six_source_drafts_are_repaired_without_inference_and_survive_normalization():
    sections, scope = fixture()
    original = deepcopy(sections)
    repaired = repair_source_state_drafts(sections, scope)
    assert sections == original
    s = repaired["state_model"]["specification"]
    assert [i for i,row in enumerate(s["transitions"]) if SOURCE_DRAFT in row] == [0, 1, 3, 4]
    assert [i for i,row in enumerate(s["updates"]) if SOURCE_DRAFT in row] == [1, 2]
    assert s["transitions"][2] == original["state_model"]["specification"]["transitions"][2]
    assert s["transitions"][5] == original["state_model"]["specification"]["transitions"][5]
    assert s["updates"][1][SOURCE_DRAFT]["required_state_writes"] == ["current_season"]
    assert s["transitions"][1][SOURCE_DRAFT]["required_state_writes"] == []
    assert s["updates"][2][SOURCE_DRAFT]["required_state_writes"] == []
    assert s["updates"][1]["mutation"] == []
    assert s["transitions"][0]["guard"] is None
    assert normalize_structured_sections(repaired) == repaired
    preflight_state_guard_semantics(repaired)
    assert repair_source_state_drafts(repaired, scope) is repaired
    owners = author_runtime_ownership(None, scope, repaired)
    assert_source_draft_owners(repaired, scope, owners)
    with pytest.raises(ValueError, match="STATE_SOURCE_DRAFT_OWNER_UNBOUND"):
        assert_source_draft_owners(repaired, scope, [])


def test_non_source_predicate_and_overwritten_enum_remain_rejected():
    sections, scope = fixture()
    assert repair_source_state_drafts(sections, {"requirements": []}) is sections
    with pytest.raises(ValueError, match="STATE_GUARD_NONBOOLEAN"):
        preflight_state_guard_semantics(sections)
    sections["state_model"]["specification"]["transitions"] = []
    with pytest.raises(ValueError, match="STATE_ENUM_OVERWRITTEN"):
        preflight_state_guard_semantics(sections)


def test_boolean_and_comparison_not_rejected():
    assert guard_nonboolean_refs(ref("enabled"), {"enabled": "boolean"}) == []
    assert guard_nonboolean_refs({"kind": "compare", "op": "==", "left": ref("season"),
                                  "right": literal("summer")}, {"season": "string"}) == []


def test_source_accesses_reach_actual_behavior_without_fake_writes():
    sections, scope = fixture()
    sections = repair_source_state_drafts(sections, scope)
    scope["behavior_requirements"] = [{"requirement_id": row["requirement_id"],
                                      "behavior_id": row["requirement_id"], "state_reads": [],
                                      "state_writes": []} for row in scope["requirements"]]
    @dataclass
    class Plan:
        structured_sections: dict
        request_scope: dict
    result = bind_source_draft_accesses(Plan(sections, scope), None)
    by_id = {row["behavior_id"]: row for row in result.request_scope["behavior_requirements"]}
    assert by_id["clock"]["state_writes"] == ["current_season"]
    assert by_id["crop"]["state_writes"] == []
    assert by_id["cook"]["state_writes"] == []
    assert by_id["dish"]["state_writes"] == []
    assert by_id["crop"]["state_reads"] == ["current_season"]



def test_production_java_compiles_mixed_host_and_native_rows_without_noop_callbacks():
    from minecraft_mod_ai.production_state_compiler import render_production_state_java
    sections, scope = fixture()
    repaired = repair_source_state_drafts(sections, scope)
    owners = author_runtime_ownership(None, scope, repaired)
    assert_source_draft_owners(repaired, scope, owners)
    code = render_production_state_java(repaired["state_model"], package_name="proof.generated")
    # Exact previously failing production compiler path, not just normalization.
    spec = repaired["state_model"]["specification"]
    for concern in ("transitions", "updates"):
        for row in spec[concern]:
            if SOURCE_DRAFT in row:
                assert row["trigger"] not in code
            else:
                assert row["trigger"] in code
    assert code.count("$mmmTransitions.add(new $mmmTransition(") == 2
    assert code.count("$mmmUpdates.add(new $mmmTriggeredAction(") == 1
    assert '$mmmDeclaredTypes.put("current_season", "string")' in code


def test_all_native_rows_still_render_state_owner_and_no_executable_transition():
    from minecraft_mod_ai.production_state_compiler import render_production_state_java
    sections, scope = fixture()
    repaired = repair_source_state_drafts(sections, scope)
    spec = repaired["state_model"]["specification"]
    for key in ("transitions", "updates"):
        spec[key] = [row for row in spec[key] if SOURCE_DRAFT in row]
    code = render_production_state_java(repaired["state_model"], package_name="proof.generated")
    assert "$mmmTransitions.add(new $mmmTransition(" not in code
    assert "$mmmUpdates.add(new $mmmTriggeredAction(" not in code
    assert "getState(" in code and "setState(" in code


def test_unmarked_null_and_forged_draft_never_compile():
    from minecraft_mod_ai.production_state_compiler import render_production_state_java
    sections, scope = fixture()
    repaired = repair_source_state_drafts(sections, scope)
    spec = repaired["state_model"]["specification"]
    forged = deepcopy(repaired)
    forged["state_model"]["specification"]["transitions"][0][SOURCE_DRAFT]["required_state_reads"] = []
    with pytest.raises(ValueError, match="STATE_SOURCE_DRAFT_RECEIPT_INVALID"):
        render_production_state_java(forged["state_model"], package_name="proof.generated")
    del spec["transitions"][0][SOURCE_DRAFT]
    with pytest.raises(ValueError, match="canonical condition must be an object"):
        render_production_state_java(repaired["state_model"], package_name="proof.generated")


def test_collection_scalar_equality_requires_native_owner_and_preserves_real_guard():
    from minecraft_mod_ai.production_state_compiler import render_production_state_java
    sections, scope = fixture()
    spec = sections["state_model"]["specification"]
    spec["variables"] = [{"name": "records", "owner": "server", "type": "map",
                          "unit": "unitless", "default": "{}", "domain": "map of machine records"}]
    bad = {"source_requirement_id": "crop", "from_state": "before", "to_state": "after",
           "trigger": "Native update of one record", "guard": {
               "kind": "compare", "op": "==", "left": ref("records"), "right": literal("active")},
           "mutation": [{"target": "records", "operator": "=", "value": ref("event.records", "context_ref")}]}
    valid = {**bad, "trigger": "Explicit absence check", "guard": {
        "kind": "compare", "op": "==", "left": ref("records"), "right": literal(None)},
        "mutation": []}
    spec["transitions"], spec["updates"] = [bad, valid], []
    with pytest.raises(ValueError, match="STATE_GUARD_INCOMPATIBLE_COMPARISON"):
        preflight_state_guard_semantics(sections)
    repaired = repair_source_state_drafts(sections, scope)
    rows = repaired["state_model"]["specification"]["transitions"]
    assert rows[0][SOURCE_DRAFT]["required_state_reads"] == ["records"]
    assert rows[0][SOURCE_DRAFT]["required_state_writes"] == ["records"]
    assert rows[1] == valid
    preflight_state_guard_semantics(repaired)
    code = render_production_state_java(repaired["state_model"], package_name="proof.generated")
    assert "Native update of one record" not in code
    assert "Explicit absence check" in code

def test_deferred_source_accesses_transfer_from_raw_remainder_to_late_real_owner():
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    from minecraft_mod_ai.construction_source_remainders import _eligible_remainder
    sections, scope = fixture()
    sections = repair_source_state_drafts(sections, scope)
    scope["behavior_requirements"] = [
        {"requirement_id": row["requirement_id"], "behavior_id": row["requirement_id"],
         "state_reads": [], "state_writes": []} for row in scope["requirements"]]
    raw = BehaviorRequirement("raw", "crop", "Plant the crop", "Plant the crop",
                              "", "Plant the crop", ("current_season",), (),
                              "source_preserved_unresolved").to_dict()
    owner = BehaviorRequirement("actual-native-owner", "crop", "Plant seed", "Plant the crop",
                                "Player right-clicks a block", "Place the seed").to_dict()
    scope["behavior_requirements"] = [
        row for row in scope["behavior_requirements"] if row["requirement_id"] != "crop"
    ] + [raw, owner]
    plan = AuthoredPlan("Plant the crop", "Design", structured_sections=sections,
                        request_scope=scope)
    before = plan.to_dict()
    fixed = bind_source_draft_accesses(plan, None)
    by_id = {row["behavior_id"]: row for row in fixed.request_scope["behavior_requirements"]}
    assert _eligible_remainder(BehaviorRequirement(**by_id["raw"]))
    assert by_id["actual-native-owner"]["state_reads"] == ["current_season"]
    assert by_id["actual-native-owner"]["state_writes"] == []
    assert plan.to_dict() == before
    assert bind_source_draft_accesses(fixed, None).to_dict() == fixed.to_dict()


def test_unresolved_remainder_without_late_owner_is_not_a_state_producer():
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    sections, scope = fixture()
    sections = repair_source_state_drafts(sections, scope)
    raw = BehaviorRequirement("raw", "crop", "Plant", "Plant", "", "Plant",
                              source_status="source_preserved_unresolved").to_dict()
    scope["behavior_requirements"] = [raw]
    plan = AuthoredPlan("Plant", "Design", structured_sections=sections, request_scope=scope)
    fixed = bind_source_draft_accesses(plan, None)
    assert fixed.request_scope["behavior_requirements"] == [raw]



def test_legacy_raw_access_restored_before_state_and_source_reconciliation():
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    from minecraft_mod_ai.construction_source_remainders import _eligible_remainder
    from minecraft_mod_ai.state_source_draft_repair import restore_source_draft_remainders

    sections, scope = fixture()
    sections = repair_source_state_drafts(sections, scope)
    raw = BehaviorRequirement("legacy-raw", "crop", "Original text", "Original text",
                              "", "Original text", ("current_season",), (),
                              "source_preserved_unresolved").to_dict()
    unknown = {**raw, "behavior_id": "unknown-raw", "state_reads": ["foreign_state"]}
    actual = BehaviorRequirement("real", "crop", "Plant seed", "Original text",
                                 "Player uses a seed", "Plant seed",
                                 ("current_season",)).to_dict()
    scope["behavior_requirements"] = [raw, unknown, actual]
    plan = AuthoredPlan("Original text", "Design", structured_sections=sections,
                        request_scope=scope)
    before = deepcopy(plan.to_dict())
    fixed = restore_source_draft_remainders(plan)
    rows = fixed.request_scope["behavior_requirements"]
    assert _eligible_remainder(BehaviorRequirement(**rows[0]))
    assert rows[1:] == [unknown, actual]
    assert fixed.structured_sections == sections
    assert plan.to_dict() == before
    assert restore_source_draft_remainders(fixed) is fixed
