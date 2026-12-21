"""Regression tests for request-source anchored behavior construction.

The motivating real-model failure normalized consecutive spaces in a user
quote. These tests assert provenance, not a gameplay-specific special case.
"""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from minecraft_mod_ai.construction_planner import (
    author_behavior_requirements,
    bind_behavior_scope,
    plan_construction_tasks,
)
from minecraft_mod_ai.request_scope import _source_quote_bounds


def _page(*, intent="", quote="", status="behavior"):
    return {
        "status": status,
        "intent": intent,
        "source_quote": quote,
        "trigger": "Player action" if intent else "",
        "effects": "Requested state changes" if intent else "",
        "state_reads": [],
        "state_writes": [],
    }


class PageRouter:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.calls = 0

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert role == "planner"
        assert data_name == "construction_behavior_next"
        assert "source_text" in messages[-1]["content"]
        self.calls += 1
        return next(self.pages)


def _scope(source):
    return {
        "schema_version": "mmm/request-scope-v1",
        "requested_prompt": source,
        "requirements": [{
            "requirement_id": "req-one",
            "statement": "Compact paraphrase of the original requirement",
            "source_span": {"text": source, "start": 0, "end": len(source)},
            "implementation_role": "gameplay",
            "source_recovery": True,
        }],
    }


def test_quote_resolves_exact_unicode_source_slice_even_when_model_collapses_whitespace():
    source = "부품을  구입하고\t추가 기능을 설치한다"
    quote = "부품을 구입하고 추가 기능을 설치한다"
    bounds = _source_quote_bounds(source, quote)
    assert bounds == (0, len(source))
    router = PageRouter([_page(intent="Purchase parts", quote=quote), _page(status="complete")])
    saved = bind_behavior_scope(_scope(source), router)
    assert saved["behavior_requirements"][0]["source_quote"] == source
    assert saved["requirements"][0]["source_span"]["text"] == source
    assert router.calls == 2


def test_production_scope_reuses_saved_behavior_without_more_model_calls():
    source = "Gather resources; trade for spacecraft parts."
    router = PageRouter([
        _page(intent="Gather materials", quote="Gather resources"),
        _page(intent="Buy parts", quote="trade for spacecraft parts"),
        _page(status="complete"),
    ])
    scoped = bind_behavior_scope(_scope(source), router)
    assert len(scoped["behavior_requirements"]) == 2
    assert len({b["behavior_id"] for b in scoped["behavior_requirements"]}) == 2
    assert router.calls == 3
    replay = bind_behavior_scope(deepcopy(scoped), None)
    assert replay == scoped
    tasks = plan_construction_tasks(replay, (), {}, None)
    ids = {task.task_id for task in tasks}
    for behavior in scoped["behavior_requirements"]:
        assert behavior["behavior_id"] + ".logic" in ids
        assert behavior["behavior_id"] + ".verify" in ids


def test_unanchored_model_answer_preserves_original_but_does_not_claim_grounded():
    scope = _scope("Collect minerals")
    router = PageRouter([_page(intent="Unrequested power", quote="Install a fictional device")])
    result = author_behavior_requirements(scope, router)
    assert len(result) == 1
    assert result[0].source_quote == "Collect minerals"
    assert result[0].source_status == "source_preserved_unresolved"
    assert result[0].trigger == ""


def test_repeated_english_intent_with_distinct_source_spans_is_valid():
    scope = _scope("Gather resources; gather more resources")
    router = PageRouter([
        _page(intent="Gather resources", quote="Gather resources"),
        _page(intent="Gather resources", quote="gather more resources"),
        _page(status="complete"),
    ])
    result = author_behavior_requirements(scope, router)
    assert len(result) == 2
    assert result[0].behavior_id != result[1].behavior_id
    assert all(row.source_status == "grounded" for row in result)


def test_duplicate_model_action_stops_without_requery_or_losing_remaining_original_text():
    source = "Collect minerals; trade minerals for fuel"
    router = PageRouter([
        _page(intent="Collect", quote="Collect minerals"),
        _page(intent="Collect", quote="Collect minerals"),
    ])
    result = author_behavior_requirements(_scope(source), router)
    assert router.calls == 2
    assert len([r for r in result if r.source_status == "grounded"]) == 1
    unhandled = [r for r in result if r.source_status == "source_preserved_unresolved"]
    assert unhandled
    assert any("trade minerals for fuel" in r.source_quote for r in unhandled)


def test_full_span_duplicate_is_a_single_action_not_an_exception():
    source = "Collect and trade minerals"
    router = PageRouter([
        _page(intent="Collect and trade minerals", quote=source),
        _page(intent="Collect and trade minerals", quote=source),
    ])
    result = author_behavior_requirements(_scope(source), router)
    assert router.calls == 2
    assert len(result) == 1
    assert result[0].source_status == "grounded"


def test_new_production_run_reuses_completed_behavior_checkpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    original = _scope("Collect minerals and build a ship")
    router = PageRouter([
        _page(intent="Build a ship after mining", quote=original["requested_prompt"]),
        _page(status="complete"),
    ])
    first = bind_behavior_scope(original, router)
    assert router.calls == 2
    no_more_model_calls = PageRouter([])
    second = bind_behavior_scope(original, no_more_model_calls)
    assert second == first
    assert no_more_model_calls.calls == 0


def test_unresolved_source_cannot_be_marked_runtime_verified_even_with_pass_receipt():
    from minecraft_mod_ai.construction_coverage import requirement_completion

    receipt = {
        "requirement_id": "req-one",
        "source_sha256": "source-digest",
        "behaviors": [
            {"behavior_id": "grounded", "source_status": "grounded"},
            {"behavior_id": "unresolved", "source_status": "source_preserved_unresolved"},
        ],
    }
    events = [
        {"behavior_id": bid, "source_sha256": "source-digest",
         "status": "PASS", "trigger_observed": True,
         "effect_observed": True, "state_observed": True}
        for bid in ("grounded", "unresolved")
    ]
    result = requirement_completion(receipt, events)
    assert result["status"] == "SOURCE_REVIEW_REQUIRED"
    assert result["source_review_required_ids"] == ["unresolved"]


def test_identical_user_phrases_in_two_source_positions_are_distinct_anchors():
    original = "collect; collect"
    router = PageRouter([
        _page(intent="Collect", quote="collect"),
        _page(intent="Collect", quote="collect"),
        _page(status="complete"),
    ])
    result = author_behavior_requirements(_scope(original), router)
    assert [row.source_quote for row in result] == ["collect", "collect"]
    assert result[0].behavior_id != result[1].behavior_id
    assert all(row.source_status == "grounded" for row in result)


def test_shared_scope_writes_different_requirements_without_stale_map_conflicts(monkeypatch, tmp_path):
    from minecraft_mod_ai.construction_behavior_checkpoint import BehaviorPlanningCheckpoint
    from minecraft_mod_ai.construction_task import BehaviorRequirement

    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    base = _scope("Collect ore; trade ore")
    base["requirements"] = [
        {"requirement_id": "req-collect", "statement": "Collect ore"},
        {"requirement_id": "req-trade", "statement": "Trade ore"},
    ]
    first, second = base["requirements"]
    router = PageRouter([])
    a = BehaviorPlanningCheckpoint(base, router)
    b = BehaviorPlanningCheckpoint(base, router)  # Two snapshots precede either write.
    collected = BehaviorRequirement(
        "behavior-collect", "req-collect", "Collect ore", "Collect ore",
        "Player mines", "Ore gained",
    )
    traded = BehaviorRequirement(
        "behavior-trade", "req-trade", "Trade ore", "Trade ore",
        "Player trades", "Currency gained",
    )
    with a.claim():
        a.save(first, [collected])
    with b.claim():
        b.save(second, [traded])
    c = BehaviorPlanningCheckpoint(base, router)
    assert [x.behavior_id for x in c.load(first)] == ["behavior-collect"]
    assert [x.behavior_id for x in c.load(second)] == ["behavior-trade"]
    assert len(list((tmp_path / "v3").rglob("*.json"))) == 2


def test_v2_checkpoint_is_migrated_without_model_requests(monkeypatch, tmp_path):
    from minecraft_mod_ai.construction_behavior_checkpoint import (
        BehaviorPlanningCheckpoint, _digest,
    )
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    import json

    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    scope = _scope("Collect ore")
    parent = scope["requirements"][0]["requirement_id"]
    behavior = BehaviorRequirement(
        "behavior-existing", parent, "Collect ore", "Collect ore",
        "Player mines", "Ore gained",
    )
    old_identity = _digest({
        "schema": "mmm/behavior-plan-checkpoint-v2",
        "prompt": scope["requested_prompt"],
        "requirements": scope["requirements"],
        "model_id": "",
    })
    rows = {parent: [behavior.to_dict()]}
    legacy = {
        "schema": "mmm/behavior-plan-checkpoint-v2",
        "identity": old_identity,
        "rows": rows,
        "digest": _digest(rows),
    }
    old_path = tmp_path / (old_identity + ".json")
    old_path.write_text(json.dumps(legacy), encoding="utf-8")
    router = PageRouter([])
    restored = bind_behavior_scope(scope, router)
    assert router.calls == 0
    assert restored["behavior_requirements"] == rows[parent]
    assert json.loads(old_path.read_text(encoding="utf-8")) == legacy
    v3 = BehaviorPlanningCheckpoint(scope, router)
    assert v3.load(scope["requirements"][0])[0].behavior_id == "behavior-existing"


def test_behavior_checkpoint_detects_real_accepted_record_conflict(monkeypatch, tmp_path):
    from minecraft_mod_ai.construction_behavior_checkpoint import BehaviorPlanningCheckpoint
    from minecraft_mod_ai.construction_task import BehaviorRequirement

    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    scope = _scope("Collect ore")
    requirement = scope["requirements"][0]
    checkpoint = BehaviorPlanningCheckpoint(scope, PageRouter([]))
    a = BehaviorRequirement("behavior-a", "req-one", "Mine ore", "Collect ore", "Mine", "Ore")
    b = BehaviorRequirement("behavior-b", "req-one", "Mine ore", "Collect ore", "Mine", "Ore")
    with checkpoint.claim():
        checkpoint.save(requirement, [a])
        checkpoint.save(requirement, [a])
        with pytest.raises(ValueError, match="DIFFERENT_ACCEPTED_RECORD"):
            checkpoint.save(requirement, [b])
    assert checkpoint.load(requirement)[0].behavior_id == "behavior-a"


def test_behavior_receipt_serializes_tuple_references_as_json_arrays():
    from minecraft_mod_ai.construction_task import BehaviorRequirement

    behavior = BehaviorRequirement(
        "behavior-collect", "req-one", "Collect ore", "Collect ore",
        "Player mines", "Ore gained",
        state_reads=("inventory",), state_writes=("ore_counter",),
    )
    row = behavior.to_dict()
    assert row["state_reads"] == ["inventory"]
    assert row["state_writes"] == ["ore_counter"]
    # Disk reads must compare equal to freshly serialized accepted values.
    assert row == json.loads(json.dumps(row))


def test_short_source_can_author_many_distinct_actions_and_dependencies():
    from minecraft_mod_ai.model_output_atomicity_contract import effective_model_transport_schema
    from jsonschema import Draft202012Validator
    source = "Implement the complete crafting system."
    names = ["data dependency " + str(i) for i in range(12)] + ["x" * 150]
    pages = []
    for i in range(40):
        page = _page(intent=f"Independent action {i}", quote=source)
        page["state_reads"] = names
        page["state_writes"] = names
        if i == 0:
            page["effects"] = "x" * 500
        pages.append(page)
    pages.append({"status": "complete"})

    class ValidatingRouter(PageRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            row = super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)
            Draft202012Validator(effective_model_transport_schema(parameters)).validate(row)
            return row

    router = ValidatingRouter(pages)
    result = author_behavior_requirements(_scope(source), router)
    assert len(result) == 40
    assert router.calls == 41
    assert all(r.state_reads == tuple(names) and r.state_writes == tuple(names) for r in result)
    assert result[0].effects == "x" * 500


def _overlapping_scope():
    source = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
    scope = _scope(source)
    scope["requirements"] = [
        {"requirement_id": "farming", "statement": "Grow different crops each season",
         "source_span": {"text": source, "start": 0, "end": len(source)},
         "implementation_role": "gameplay"},
        {"requirement_id": "cooking", "statement": "Cook using seasonal crops",
         "source_span": {"text": source, "start": 0, "end": len(source)},
         "implementation_role": "gameplay"},
    ]
    return scope


class RemainderRouter(PageRouter):
    def __init__(self, pages, *, decline=False):
        super().__init__(pages)
        self.decline = decline
        self.reviews = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        if data_name != "construction_source_remainder_disposition":
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)
        payload = json.loads(messages[-1]["content"])
        choices = parameters["properties"]["decision"]["enum"]
        self.reviews.append((payload, choices))
        return {"decision": choices[0] if self.decline else choices[1]}


def test_compound_multilingual_remainders_have_owners_not_fake_callbacks(monkeypatch, tmp_path):
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    scope = _overlapping_scope()
    router = RemainderRouter([
        _page(intent="Grow crops", quote="계절마다 다른 작물을 재배하고"),
        _page(status="complete"),
        _page(intent="Cook", quote="계절마다 다른 작물을 재배하고 요리하는"),
        _page(status="complete"),
    ])
    bound = bind_behavior_scope(scope, router)
    assert len(router.reviews) == 2
    assert len(bound["behavior_requirements"]) == 2
    assert all(r["source_status"] == "grounded" for r in bound["behavior_requirements"])
    audit = bound["behavior_source_remainders"]
    assert [r["disposition"] for r in audit] == [
        "covered_by_grounded_behavior", "non_executable_context"]
    assert audit[0]["owner_requirement_id"] == "cooking"
    for entry in audit:
        raw = entry["source_behavior"]
        assert raw["source_status"] == "source_preserved_unresolved"
        assert scope["requested_prompt"][entry["source_start"]:entry["source_end"]] == raw["source_quote"].strip()
        assert entry["semantic_status"] == "model_adjudicated_runtime_unverified"
    task_ids = {task.behavior_id for task in plan_construction_tasks(bound, (), {}, None)}
    assert task_ids == {r["behavior_id"] for r in bound["behavior_requirements"]}
    assert not task_ids.intersection(r["source_behavior"]["behavior_id"] for r in audit)
    assert bind_behavior_scope(deepcopy(bound), None) == bound


def test_saved_unresolved_rows_are_reconciled_without_reauthoring_grounded_rows(monkeypatch, tmp_path):
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    scope = _overlapping_scope()
    pages = [
        _page(intent="Grow crops", quote="계절마다 다른 작물을 재배하고"),
        _page(status="complete"),
        _page(intent="Cook", quote="계절마다 다른 작물을 재배하고 요리하는"),
        _page(status="complete"),
    ]
    raw = author_behavior_requirements(scope, PageRouter(pages))
    scope["behavior_requirements"] = [r.to_dict() for r in raw]
    router = RemainderRouter([])
    result = bind_behavior_scope(scope, router)
    assert router.calls == 0
    assert len(router.reviews) == 2
    assert {r["behavior_id"] for r in result["behavior_requirements"]} == {
        r.behavior_id for r in raw if r.source_status == "grounded"}


def test_new_unresolved_mechanic_is_not_waived_or_given_a_fake_event(monkeypatch, tmp_path):
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    source = "Collect ore; sell it for fuel"
    router = RemainderRouter([
        _page(intent="Collect ore", quote="Collect ore"),
        _page(status="complete"),
    ], decline=True)
    bound = bind_behavior_scope(_scope(source), router)
    assert len(router.reviews) == 1
    assert len(bound["behavior_requirements"]) == 2
    assert "behavior_source_remainders" not in bound
    assert any("sell it for fuel" in r["source_quote"]
               and r["source_status"] == "source_preserved_unresolved"
               for r in bound["behavior_requirements"])
    with pytest.raises(ValueError, match="CONSTRUCTION_SOURCE_REVIEW_REQUIRED"):
        plan_construction_tasks(bound, (), {}, None)


def test_wholly_unresolved_requirement_cannot_be_waived_by_overlapping_sibling(monkeypatch, tmp_path):
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(tmp_path))
    scope = _overlapping_scope()
    router = RemainderRouter([
        _page(intent="Grow crops", quote=scope["requested_prompt"]),
        _page(status="complete"),
        _page(status="complete"),
    ])
    bound = bind_behavior_scope(scope, router)
    assert not router.reviews
    assert len(bound["behavior_requirements"]) == 2
    assert bound["behavior_requirements"][1]["source_status"] == "source_preserved_unresolved"
    with pytest.raises(ValueError, match="CONSTRUCTION_SOURCE_REVIEW_REQUIRED"):
        plan_construction_tasks(bound, (), {}, None)


def _archived_behavior_graph(rows):
    return {"_artifact_jobs": [{
        "deterministic_inputs": {"_canonical_inputs": {
            "event_callback_input": {"bindings": {
                "construction_behaviors_json": json.dumps(rows),
            }},
        }},
    }]}


def test_archived_execution_graph_detects_only_actual_unresolved_callback_bindings():
    from minecraft_mod_ai.construction_source_remainders import needs_source_remainder_recompile
    unresolved = {"behavior_id": "raw", "source_status": "source_preserved_unresolved"}
    grounded = {"behavior_id": "real", "source_status": "grounded"}
    assert needs_source_remainder_recompile(_archived_behavior_graph([grounded, unresolved]))
    good = _archived_behavior_graph([grounded])
    good["authored_plan"] = {"request_scope": {"behavior_source_remainders": [
        {"source_behavior": unresolved}]}}
    assert not needs_source_remainder_recompile(good)


def test_archived_unresolved_callback_graph_reenters_authored_planning(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import api
    from minecraft_mod_ai.authored_plan import AuthoredPlan

    raw = {"behavior_id": "raw", "source_status": "source_preserved_unresolved"}
    design = _archived_behavior_graph([raw])
    design["authored_plan"] = {"request_scope": {"behavior_requirements": [raw]}}
    original = SimpleNamespace(game_design=design, requested_prompt="seasonal mod",
                               existing_input_sha256="original-input")
    authored = SimpleNamespace(requested_prompt=original.requested_prompt,
                               media_paths=("original.png",))
    monkeypatch.setattr(AuthoredPlan, "from_dict", staticmethod(lambda data: authored))
    compiled = object()
    calls = []

    def compile_for_production(plan, **kwargs):
        calls.append((plan, kwargs))
        return compiled

    session = SimpleNamespace(planner=SimpleNamespace(
        compile_for_production=compile_for_production))
    assert api._production_proposal(session, original) is compiled
    assert calls == [(authored, {"media_paths": authored.media_paths,
                                 "existing_input_sha256": "original-input"})]


def test_anchored_wholly_unresolved_feature_is_not_a_legacy_heading():
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.authored_plan import AuthoredPlan

    scope = _scope("Collect minerals")
    parent = scope["requirements"][0]
    parent["statement"] = scope["requested_prompt"]
    rows = author_behavior_requirements(scope, PageRouter([_page(status="complete")]))
    scope["behavior_requirements"] = [row.to_dict() for row in rows]
    plan = AuthoredPlan(scope["requested_prompt"], "Saved", request_scope=scope)
    from minecraft_mod_ai.host_version_catalog import host_target
    # A missing inferred trigger still leaves an anchored source job.
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=host_target("26.1.2"), mod_id="test", package_name="test.mod",
        content_modules=(), content_jobs=(), platform_work=())
    assert len(modules) == len(jobs) == 1
    spec = jobs[0].deterministic_inputs["_canonical_inputs"]["event_callback_input"]
    assert spec["bindings"]["original_request"] == "Collect minerals"
    assert spec["bindings"]["request_feature_entrypoint"]


def _late_owner_fixture(monkeypatch):
    """A full shared raw quote can be retained after an approved owner appears."""
    from minecraft_mod_ai import construction_owned_source_remainders as late
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.construction_task import BehaviorRequirement

    source = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
    span = {"text": source, "start": 0, "end": len(source)}
    scope = {"schema_version": "mmm/request-scope-v1", "requested_prompt": source,
             "requirements": [
                 {"requirement_id": "grow", "statement": "Grow seasonal crops",
                  "implementation_role": "gameplay", "source_span": deepcopy(span)},
                 {"requirement_id": "harvest", "statement": "Harvest mature seasonal crops",
                  "implementation_role": "gameplay", "source_span": deepcopy(span)},
                 {"requirement_id": "guide", "statement": "Read the seasonal crop guide",
                  "implementation_role": "gameplay", "source_span": deepcopy(span)},
                 {"requirement_id": "cook", "statement": "Cook seasonal crops",
                  "implementation_role": "gameplay", "source_span": deepcopy(span)},
             ]}
    def grounded(bid, rid, intent, trigger, effects, quote=source):
        return BehaviorRequirement(bid, rid, intent, quote, trigger, effects).to_dict()
    def raw(bid, rid):
        return BehaviorRequirement(bid, rid, source, source, "", source,
                                   source_status="source_preserved_unresolved").to_dict()
    scope["behavior_requirements"] = [
        grounded("grow-real", "grow", "Grow crops", "Crop growth", "Season-dependent growth"),
        raw("harvest-raw", "harvest"), raw("guide-raw", "guide"),
        grounded("cook-real", "cook", "Cook crops", "Cooking", "Make a dish"),
        grounded("source_ui.harvest", "harvest", "Harvest crops", "Use mature crop",
                 "Collect the mature crop and reset the plot", "Use mature crop"),
        grounded("source_ui.guide", "guide", "Read guide", "Open guide",
                 "Show crop list for each season", "Open guide"),
    ]
    def owners(plan, package):
        result = {}
        for row in plan.request_scope["behavior_requirements"]:
            if row["behavior_id"].startswith("source_ui."):
                result.setdefault(row["requirement_id"], []).append({
                    "behavior_id": row["behavior_id"], "behavior": deepcopy(row),
                    "action_id": row["requirement_id"],
                    "source_action_record": {"trigger": row["trigger"],
                                             "intent": row["effects"]},
                    "record_sha256": "fixture:" + row["behavior_id"],
                    "event": {"event_id": row["behavior_id"]},
                    "resolved": {}, "state_declarations": {},
                })
        return result
    monkeypatch.setattr(late, "_validated_action_owners", owners)
    class Router:
        def __init__(self, decision="OWNED"):
            self.decision = decision
            self.calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "construction_owned_source_remainder"
            payload = json.loads(messages[-1]["content"])
            assert all(o["behavior"]["requirement_id"] == payload["approved_requirement"]["requirement_id"]
                       for o in payload["finalized_requirement_owners"])
            self.calls.append(payload)
            return {"decision": self.decision}
    return late, AuthoredPlan(source, "Approved", request_scope=scope), Router


def test_late_shared_source_owner_reconciliation_keeps_actual_work_and_exact_proof(monkeypatch):
    late, original, Router = _late_owner_fixture(monkeypatch)
    router = Router()
    bound = late.reconcile_owned_source_remainders(router, original, package="demo")
    assert len(router.calls) == 2
    assert set(bound.request_scope[late.KEY]) == {"harvest-raw", "guide-raw"}
    assert {row["behavior_id"] for row in bound.request_scope["behavior_requirements"]} == {
        "grow-real", "cook-real", "source_ui.harvest", "source_ui.guide"}
    for entry in bound.request_scope[late.KEY].values():
        assert entry["source_behavior"]["source_status"] == "source_preserved_unresolved"
        assert entry["semantic_status"] == "model_adjudicated_runtime_unverified"
    late.validate_owned_source_remainders(bound, package="demo")
    tasks = plan_construction_tasks(bound.request_scope, (), {}, None)
    assert {task.behavior_id for task in tasks} == {
        "grow-real", "cook-real", "source_ui.harvest", "source_ui.guide"}
    assert len(original.request_scope["behavior_requirements"]) == 6


def test_late_owner_replay_reuses_only_identical_evidence(monkeypatch):
    from dataclasses import replace
    late, original, Router = _late_owner_fixture(monkeypatch)
    first = late.reconcile_owned_source_remainders(Router(), original, package="demo")
    restored = late.restore_owned_source_remainders(first.request_scope)
    router = Router()
    replay = late.reconcile_owned_source_remainders(
        router, replace(first, request_scope=restored), package="demo")
    assert router.calls == []
    assert replay.request_scope == first.request_scope
    late.validate_owned_source_remainders(replay, package="demo")
    changed = deepcopy(restored)
    for row in changed["behavior_requirements"]:
        if row["behavior_id"] == "source_ui.harvest":
            row["effects"] = "Only show a preview; never collect a crop"
    declining = Router("SOURCE_REQUIRED")
    repaired = late.reconcile_owned_source_remainders(
        declining, replace(first, request_scope=changed), package="demo")
    assert len(declining.calls) == 1
    assert "harvest-raw" not in repaired.request_scope[late.KEY]
    assert any(r["behavior_id"] == "harvest-raw"
               for r in repaired.request_scope["behavior_requirements"])
    with pytest.raises(ValueError, match="CONSTRUCTION_SOURCE_REVIEW_REQUIRED"):
        plan_construction_tasks(repaired.request_scope, (), {}, None)


def test_late_owner_removal_restores_unresolved_requirement_instead_of_waiving_it(monkeypatch):
    from dataclasses import replace
    late, original, Router = _late_owner_fixture(monkeypatch)
    first = late.reconcile_owned_source_remainders(Router(), original, package="demo")
    stale = deepcopy(first.request_scope)
    stale["behavior_requirements"] = [r for r in stale["behavior_requirements"]
                                      if r["behavior_id"] != "source_ui.harvest"]
    with pytest.raises(ValueError, match="CONSTRUCTION_OWNED_REMAINDER_OWNER_DRIFT"):
        late.validate_owned_source_remainders(replace(first, request_scope=stale), package="demo")
    restored = late.restore_owned_source_remainders(stale)
    router = Router()
    repaired = late.reconcile_owned_source_remainders(
        router, replace(first, request_scope=restored), package="demo")
    assert router.calls == []
    assert any(r["behavior_id"] == "harvest-raw"
               for r in repaired.request_scope["behavior_requirements"])
    assert "harvest-raw" not in repaired.request_scope[late.KEY]
    with pytest.raises(ValueError, match="CONSTRUCTION_SOURCE_REVIEW_REQUIRED"):
        plan_construction_tasks(repaired.request_scope, (), {}, None)


def test_late_owner_cannot_waive_raw_source_recovery_or_partial_residue(monkeypatch):
    from dataclasses import replace
    late, original, Router = _late_owner_fixture(monkeypatch)
    scope = deepcopy(original.request_scope)
    for requirement in scope["requirements"]:
        if requirement["requirement_id"] == "harvest":
            requirement["source_recovery"] = True
    for row in scope["behavior_requirements"]:
        if row["behavior_id"] == "guide-raw":
            row["source_quote"] = row["intent"] = row["effects"] = "요리하는 모드를 만들어줘."
    router = Router()
    bound = late.reconcile_owned_source_remainders(
        router, replace(original, request_scope=scope), package="demo")
    assert router.calls == []
    assert late.KEY not in bound.request_scope
    with pytest.raises(ValueError, match="CONSTRUCTION_SOURCE_REVIEW_REQUIRED"):
        plan_construction_tasks(bound.request_scope, (), {}, None)

def test_approved_worksheet_quote_inherits_exact_original_anchor():
    source = "장비를 조립하고 작동시키는 모드를 만들어줘."
    scope = _scope(source)
    scope["requirements"][0]["source_recovery"] = False
    clause = "On activation, assemble the component and record its serial number."
    scope["approved_worksheet_occurrences"] = {"req-one": [
        {"concern": "resources_and_ui.interactions",
         "record": {"trigger": "Player interacts with an assembly block",
                    "server_action": clause + " On a later tick, run diagnostics."}},
    ]}
    raw = _page(intent="Assemble component", quote=clause)
    raw["state_writes"] = ["block.serial_number"]
    router = PageRouter([raw, _page(status="complete")])
    rows = author_behavior_requirements(scope, router)
    assert len(rows) == 1
    assert rows[0].source_status == "grounded"
    assert rows[0].source_quote == source
    assert rows[0].effects == raw["effects"]
    assert rows[0].state_writes == ("block.serial_number",)
    assert router.calls == 2


@pytest.mark.parametrize("bad_evidence", ["sibling", "invented", "anchor_drift"])
def test_worksheet_quote_never_uses_unapproved_provenance(bad_evidence):
    source = "장비를 조립한다"
    scope = _scope(source)
    scope["requirements"][0]["source_recovery"] = False
    clause = "On activation, assemble the component."
    owner = "another-req" if bad_evidence == "sibling" else "req-one"
    scope["approved_worksheet_occurrences"] = {owner: [
        {"concern": "resources_and_ui.interactions", "record": {
            "server_action": "On activation, dismantle the component." if
            bad_evidence == "invented" else clause}},
    ]}
    if bad_evidence == "anchor_drift":
        scope["requested_prompt"] = "X" + source
    rows = author_behavior_requirements(scope, PageRouter([
        _page(intent="Assemble", quote=clause)]))
    assert len(rows) == 1 and rows[0].source_status == "source_preserved_unresolved"
    assert rows[0].source_quote == source


def test_exact_original_partial_span_is_not_widened_by_worksheet_evidence():
    source = "Assemble the frame; paint the frame"
    scope = _scope(source)
    scope["approved_worksheet_occurrences"] = {"req-one": [
        {"concern": "behavior_contract.outputs", "record": {
            "side_effect": "Assemble the frame"}}]}
    rows = author_behavior_requirements(scope, PageRouter([
        _page(intent="Assemble", quote="Assemble the frame"), _page(status="complete")]))
    assert rows[0].source_quote == "Assemble the frame"
    assert rows[1].source_status == "source_preserved_unresolved"
    assert "paint the frame" in rows[1].source_quote


def _nested_reviewed_remainder():
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    from minecraft_mod_ai.request_scope_coverage import KEY, _receipt

    source = "Mine ore; refine metal and craft tools."
    tail = "refine metal and craft tools."
    scope = _scope(source)
    scope["requirements"][0]["statement"] = "Mine ore"
    scope["requirements"].append({
        "requirement_id": "workshop", "statement": "Refine metal and craft tools",
        "implementation_role": "gameplay",
        "source_span": {"text": tail, "start": source.index(tail), "end": len(source)},
    })
    rows = [
        BehaviorRequirement("mine", "req-one", "Mine ore", "Mine ore", "Break ore", "Drop ore"),
        BehaviorRequirement("raw-tail", "req-one", tail, tail, "", tail,
                            source_status="source_preserved_unresolved"),
        BehaviorRequirement("refine", "workshop", "Refine metal", "refine metal", "Use furnace", "Produce metal"),
        BehaviorRequirement("craft", "workshop", "Craft tools", "and craft tools.", "Craft recipe", "Produce tools"),
    ]
    scope[KEY] = _receipt(scope)
    return scope, rows


def test_exact_reviewed_nested_source_delegates_to_full_requirement_not_single_callback():
    from minecraft_mod_ai.construction_source_remainders import reconcile_source_remainders, DELEGATED

    scope, rows = _nested_reviewed_remainder()
    result = reconcile_source_remainders(scope, rows, None)
    assert [row.behavior_id for row in result] == ["mine", "refine", "craft"]
    record, = scope["behavior_source_remainders"]
    assert record["disposition"] == DELEGATED
    assert record["owner_requirement_id"] == "workshop"
    assert record["owner_behavior_ids"] == ["craft", "refine"]
    assert record["source_behavior"] == rows[1].to_dict()
    scope["behavior_requirements"] = [row.to_dict() for row in result]
    tasks = plan_construction_tasks(scope, (), {}, None)
    assert len(tasks) == 6
    assert {task.behavior_id for task in tasks} == {"mine", "refine", "craft"}
    assert reconcile_source_remainders(scope, result, None) == result
    assert len(scope["behavior_source_remainders"]) == 1


@pytest.mark.parametrize("defect", ["unreviewed", "stale_scope", "partial_quote", "unresolved_owner",
                                     "whole_parent", "no_parent_behavior", "ambiguous_owner", "no_trigger"])
def test_nested_delegation_preserves_unproved_source(defect):
    from dataclasses import replace
    from minecraft_mod_ai.construction_source_remainders import reconcile_source_remainders
    from minecraft_mod_ai.request_scope_coverage import KEY, _receipt

    scope, rows = _nested_reviewed_remainder()
    if defect == "unreviewed":
        scope.pop(KEY)
    elif defect == "stale_scope":
        scope["requirements"][1]["statement"] += " and unlock automation"
    elif defect == "partial_quote":
        rows.pop()
    elif defect == "unresolved_owner":
        rows[-1] = replace(rows[-1], source_status="source_preserved_unresolved")
    elif defect == "whole_parent":
        scope["requirements"][0]["source_span"] = deepcopy(scope["requirements"][1]["source_span"])
        scope[KEY] = _receipt(scope)
    elif defect == "no_parent_behavior":
        rows.pop(0)
    elif defect == "ambiguous_owner":
        req = {**deepcopy(scope["requirements"][1]), "requirement_id": "other-workshop"}
        scope["requirements"].append(req)
        rows += [replace(r, requirement_id="other-workshop", behavior_id="other-" + r.behavior_id)
                 for r in rows if r.requirement_id == "workshop"]
        scope[KEY] = _receipt(scope)
    elif defect == "no_trigger":
        rows = [replace(r, trigger="") if r.requirement_id == "workshop" else r for r in rows]
    result = reconcile_source_remainders(scope, rows, None)
    assert any(row.behavior_id == "raw-tail" and row.source_status == "source_preserved_unresolved"
               for row in result)
    assert "behavior_source_remainders" not in scope


def test_delegated_source_is_restored_if_owner_coverage_disappears():
    from minecraft_mod_ai.construction_source_remainders import reconcile_source_remainders

    scope, rows = _nested_reviewed_remainder()
    result = reconcile_source_remainders(scope, rows, None)
    changed = tuple(row for row in result if row.behavior_id != "craft")
    restored = reconcile_source_remainders(scope, changed, None)
    assert any(row.to_dict() == rows[1].to_dict() for row in restored)
    assert "behavior_source_remainders" not in scope


def test_worksheet_read_catalog_excludes_foreign_records_without_renumbering():
    from minecraft_mod_ai.construction_planner import _owner_state_access_catalog

    authority = {
        "supported_owner_scopes": ["server"],
        "resources": [
            {"record_ref": "resources_and_ui.data_resources[0]", "source_requirement_id": "first"},
            {"record_ref": "resources_and_ui.data_resources[1]", "source_requirement_id": "second"},
        ],
    }
    assert _owner_state_access_catalog(authority, "second")["resources"] == authority["resources"][1:]
    assert len(authority["resources"]) == 2


def test_foreign_worksheet_pointer_is_not_a_world_read():
    import pytest
    from minecraft_mod_ai.construction_planner import _validate_owned_resource_reads

    own = "resources_and_ui.data_resources[1]"
    foreign = "resources_and_ui.data_resources[0]"
    authority = {"resources": [{"source_requirement_id": "resource-owner", "record_ref": own}]}
    _validate_owned_resource_reads([own, "world.weather"], authority, "resource-owner")
    with pytest.raises(ValueError, match="WORKSHEET_RESOURCE_READ_NOT_OWNED"):
        _validate_owned_resource_reads([foreign], authority, "resource-owner")


def test_behavior_admission_keeps_typed_live_reads_and_exact_owned_data():
    own = "resources_and_ui.data_resources[1]"
    other = "resources_and_ui.data_resources[0]"
    scope = _scope("Open the gate when the world clock permits.")
    scope["approved_state_access_contract"] = {
        "resources": [
            {"source_requirement_id": "req-other", "record_ref": other},
            {"source_requirement_id": "req-one", "record_ref": own},
        ],
    }

    class Router(PageRouter):
        def generate_structured_data(self, role, messages, **kwargs):
            context = json.loads(messages[-1]["content"])
            catalog = context["approved_state_access_contract"]
            assert [row["record_ref"] for row in catalog["resources"]] == [own]
            return super().generate_structured_data(role, messages, **kwargs)

    page = _page(intent="Read the live clock and gate configuration",
                 quote=scope["requested_prompt"])
    router = Router([{**page, "state_reads": ["world.game_time", own]}, _page(status="complete")])
    assert author_behavior_requirements(scope, router)[0].state_reads == ("world.game_time", own)
    with pytest.raises(ValueError, match="WORKSHEET_RESOURCE_READ_NOT_OWNED"):
        author_behavior_requirements(scope, Router([{**page, "state_reads": [other]}]))
