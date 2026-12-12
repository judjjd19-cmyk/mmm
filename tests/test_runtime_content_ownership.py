"""Source actions must not create independent registry objects."""
from copy import deepcopy
from types import SimpleNamespace
import json

from minecraft_mod_ai.authored_production import _route_saved_interactions
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.implementation_fact import ImplementationFact
from minecraft_mod_ai.prompt_fact_types import FactType
from minecraft_mod_ai.runtime_content_ownership import interaction_fact_owners
from minecraft_mod_ai.source_ui_actions import native_action_contract
from minecraft_mod_ai.construction_direct_writer import _digest
from minecraft_mod_ai.source_ui_state_planning import PLAN_KEY
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS


def _fixture():
    group = "content_interactions_example"
    feature_ids = ("plant", "process")
    rows = [{"source_requirement_id": feature, "trigger": trigger,
             "server_action": {"intent": effect, "inputs": []},
             "client_feedback": "Show result"} for feature, trigger, effect in (
                 ("plant", "Player right-clicks a farmland block while holding a seed", "Plant seed"),
                 ("process", "Player right-clicks a placed processing block", "Process input"))]
    source = ("Implement the declared resources_and_ui.interactions obligation from the "
              "authoritative source_records supplied with this requirement.\n"
              "Authoritative authored source_records: " + json.dumps(rows, ensure_ascii=False, sort_keys=True))
    specification = {concern: [] for concern in DETAIL_RECORDS["resources_and_ui"]}
    specification.update(interactions=rows, inapplicable_concerns=[])
    plan = SimpleNamespace(
        requested_prompt="Plant and process resources",
        structured_sections={"resources_and_ui": {
            "specification": specification, "constraint_evidence_refs": [],
        }},
        typed_plan_ir={},
        request_scope={"requirements": [{"requirement_id": r, "statement": r,
                                        "implementation_role": "gameplay"} for r in feature_ids],
                       "behavior_requirements": [], PLAN_KEY: {}},
        content_design={
            "_request_runtime_owners": [
                {"feature_id": r, "owner_module": "feature_" + r,
                 "worksheet_record_refs": [f"resources_and_ui.interactions[{i}]"]}
                for i, r in enumerate(feature_ids)],
            "_content_requirements": [{"requirement_id": group,
                                       "coverage_ref": "resources_and_ui.interactions",
                                       "source_records": deepcopy(rows)}],
            "_content_entities": [{"entity_id": "process_action", "kind": "custom_block_behavior",
                                   "requirement_refs": [group]}]})
    for record in rows:
        native = native_action_contract(record)
        rid = record["source_requirement_id"]
        behavior = {"behavior_id": "action_" + rid, "requirement_id": rid,
                    "source_status": "grounded", "trigger": record["trigger"],
                    "effects": record["server_action"]["intent"]}
        plan.request_scope["behavior_requirements"].append(behavior)
        plan.request_scope[PLAN_KEY][native["action_id"]] = {
            "occurrence": native, "record_sha256": _digest(record),
            "behavior_id": behavior["behavior_id"], "resolved": {}}
    modules = (
        ProductionModule("seed_plot", "block", {"requirement_refs": ["plant"]}),
        ProductionModule("processing_station", "block", {"requirement_refs": ["process"]}),
        ProductionModule("process_action", "block", {"requirement_refs": [group],
                         "trigger": "use", "interaction": "process", "opens_gui": "panel"}),
        ProductionModule("panel", "gui", {"requirement_refs": [group]}),
    )
    facts = (
        ImplementationFact("seed_plot.exists", FactType.BLOCK_EXISTS, "seed_plot", parent_requirement="plant"),
        ImplementationFact("processing_station.exists", FactType.BLOCK_EXISTS, "processing_station",
                           parent_requirement="process"),
        ImplementationFact("panel.exists", FactType.GUI_EXISTS, "panel", parent_requirement=group),
        ImplementationFact("process_action.exists", FactType.CUSTOM_BLOCK_BEHAVIOR, "process_action",
                           parent_requirement=group, source_clause=source),
        ImplementationFact("process_action.interaction_owner", FactType.BLOCK_EXISTS, "process_action",
                           parent_requirement=group, source_clause=source),
        ImplementationFact("process_action.opens.panel", FactType.CONTENT_RELATION, "process_action",
                           object="panel", value={"relation": "opens"}, parent_requirement=group),
    )
    return plan, modules, facts


def test_exact_native_group_routes_and_retires_only_synthetic_owner():
    plan, modules, facts = _fixture()
    before = deepcopy(plan.content_design)
    assert interaction_fact_owners(plan, facts) == {
        "process_action.exists": ("feature_plant", "feature_process")}
    retained_modules, retained_facts = _route_saved_interactions(plan, modules, facts)
    assert {m.module_id for m in retained_modules} == {"seed_plot", "processing_station", "panel"}
    assert {f.fact_id for f in retained_facts} == {
        "seed_plot.exists", "processing_station.exists", "panel.exists"}
    assert plan.content_design == before


def test_partial_native_coverage_or_changed_receipt_cannot_waive_action():
    plan, modules, facts = _fixture()
    plan.content_design["_request_runtime_owners"][1]["worksheet_record_refs"] = []
    assert _route_saved_interactions(plan, modules, facts) == (modules, facts)
    plan, modules, facts = _fixture()
    next(iter(plan.request_scope[PLAN_KEY].values()))["record_sha256"] = "stale"
    assert _route_saved_interactions(plan, modules, facts) == (modules, facts)


def test_material_dependency_and_only_material_identity_survive_migration():
    plan, modules, facts = _fixture()
    dependent = ProductionModule("other", "item", {"target": "example:process_action"})
    retained_modules, retained_facts = _route_saved_interactions(plan, (*modules, dependent), facts)
    assert "process_action" in {m.module_id for m in retained_modules}
    assert "process_action.interaction_owner" in {f.fact_id for f in retained_facts}
    assert "process_action.exists" not in {f.fact_id for f in retained_facts}
    without_independent = tuple(f for f in facts if f.fact_id != "processing_station.exists")
    retained_modules, retained_facts = _route_saved_interactions(plan, modules, without_independent)
    assert "process_action" in {m.module_id for m in retained_modules}
    assert "process_action.interaction_owner" in {f.fact_id for f in retained_facts}
