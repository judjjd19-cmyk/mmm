"""General source-ownership and runtime-hook invariants for persistence transfers.

These tests do not depend on a particular Minecraft gameplay request.
"""
from copy import deepcopy
from types import SimpleNamespace
from contextlib import nullcontext
import json

import pytest

from minecraft_mod_ai.persistence_transfer_semantics import (
    resolve_transfer_obligations,
    assert_supported_transfer_coverage,
)


def _sections(events, *, keep_source_obligation=True):
    result = {
        "state_model": {"specification": {"variables": [
            {"name": "player_currency", "owner": "player", "type": "long",
             "default": "0", "unit": "coins", "domain": "nonnegative"},
        ]}},
        "persistence": {"specification": {
            "transfers": deepcopy(events), "stored_state": [],
            "inapplicable_concerns": [],
        }},
    }
    if keep_source_obligation:
        result["behavior_contract"] = {"specification": {
            "success_postconditions": [{"source_requirement_id": "source_a",
                                        "result": "observable result"}],
        }}
        result["verification"] = {"specification": {
            "success_cases": [{"source_requirement_id": "source_a",
                               "measurement": "verified observable behavior"}],
        }}
    return result


def _rows(count, *, event="unbound_event"):
    return [{
        "source_requirement_id": "source_a",
        "event": event,
        "copy_rule": "an authored semantic description",
        "ownership": "world",
    } for _ in range(count)]


def _scope():
    return {"requirements": [{
        "requirement_id": "source_a",
        "statement": "The original source requirement remains authoritative.",
    }]}


@pytest.fixture
def answer(monkeypatch):
    import minecraft_mod_ai.fixed_template_generation as fixed
    calls = []
    result = {
        "decision": "not_a_state_transfer",
        "source_intent": None,
        "selected_states": None,
    }

    def fake_generate(_router, _role, messages, *, response_schema, **_kwargs):
        if "classification" in response_schema["properties"]:
            # The new independent classifier sees ONLY source requirement text.
            source = messages[-1]["content"]
            calls.append({"source_only_requirement": source})
            source_class = result["source_intent"] or result["decision"]
            source_excerpt = source
            try:
                proof_context = json.loads(source)
            except (ValueError, TypeError):
                pass
            else:
                if isinstance(proof_context, dict):
                    source_excerpt = (
                        proof_context.get("original_user_source_excerpt")
                        or proof_context.get("active_feature_statement")
                        or source
                    )
            return {
                "classification": source_class,
                "source_quote": (
                    source_excerpt if source_class != "not_a_state_transfer" else ""
                ),
                "old_runtime_owner": (
                    "old runtime identity" if source_class != "not_a_state_transfer"
                    else ""
                ),
                "new_runtime_owner": (
                    "new runtime identity" if source_class != "not_a_state_transfer"
                    else ""
                ),
                "copied_state": (
                    "source-requested state" if source_class != "not_a_state_transfer"
                    else ""
                ),
            }
        proof_fields = {
            "source_quote", "old_runtime_owner",
            "new_runtime_owner", "copied_state",
        }
        if proof_fields.intersection(response_schema["properties"]):
            # Independent source proof is split into bounded field pages.
            # The most recent user message remains the original requirement.
            source = messages[-1]["content"]
            try:
                proof_context = json.loads(source)
            except (ValueError, TypeError):
                proof_context = {}
            quoted = (
                proof_context.get("original_user_source_excerpt")
                or proof_context.get("active_feature_statement")
                or source
            )
            values = {
                "source_quote": quoted,
                "old_runtime_owner": "old runtime identity",
                "new_runtime_owner": "new runtime identity",
                "copied_state": "source-requested state",
            }
            return {
                key: values[key] for key in response_schema["properties"]
            }
        raw = json.loads(messages[-1]["content"])
        calls.append(raw)
        return {
            key: (
                True
                if result["selected_states"] is None else
                any(
                    state["name"] in result["selected_states"]
                    for state in raw.get("candidate_states", ())
                    if state["key"] == key
                )
            ) if response_schema["properties"][key].get("type") == "boolean"
            else result["decision"]
            for key in response_schema["required"]
        }

    monkeypatch.setattr(fixed, "generate_fixed_template_value", fake_generate)
    return result, calls


def test_no_transfer_rows_require_no_model_calls(answer):
    _, calls = answer
    sections = _sections([])
    actual, audit = resolve_transfer_obligations(object(), sections, _scope())
    assert actual == sections
    assert audit == []
    assert calls == []


def test_excluded_worksheet_artifact_keeps_original_source_requirement(answer):
    _, calls = answer
    sections = _sections(_rows(1))
    original = deepcopy(sections)
    actual, audit = resolve_transfer_obligations(object(), sections, _scope())
    assert actual["persistence"]["specification"]["transfers"] == []
    assert len(audit) == 1
    assert audit[0]["record"] == original["persistence"]["specification"]["transfers"][0]
    assert audit[0]["source_requirement_id"] == "source_a"
    assert calls == [{
        "source_only_requirement": _scope()["requirements"][0]["statement"],
    }]
    assert sections == original


def test_cannot_exclude_only_authored_obligation_of_source_requirement(answer):
    sections = _sections(_rows(1), keep_source_obligation=False)
    with pytest.raises(ValueError, match="UNVERIFIED_EXCLUSION"):
        resolve_transfer_obligations(object(), sections, _scope())


def test_transfer_cardinality_does_not_limit_total_records(answer):
    _, calls = answer
    sections = _sections(_rows(29))
    actual, audit = resolve_transfer_obligations(object(), sections, _scope())
    assert actual["persistence"]["specification"]["transfers"] == []
    assert len(audit) == 29
    # One independent source decision covers all 29 false transfer rows.
    assert calls == [{
        "source_only_requirement": _scope()["requirements"][0]["statement"],
    }]


def test_native_player_respawn_requires_exact_runtime_binding(answer):
    state, _ = answer
    state["decision"] = "player_respawn_transfer"
    rows = _rows(1, event="player_respawn")
    actual, audit = resolve_transfer_obligations(object(), _sections(rows), _scope())
    assert actual["persistence"]["specification"]["transfers"][0]["event"] == rows[0]["event"]
    assert actual["persistence"]["specification"]["transfers"][0]["transfer_state_names"] == ["player_currency"]
    assert audit == []
    assert_supported_transfer_coverage(actual)


def test_native_event_mismatch_cannot_be_renamed_by_model(answer):
    state, _ = answer
    state["decision"] = "player_respawn_transfer"
    with pytest.raises(ValueError, match="NATIVE_EVENT_MISMATCH"):
        resolve_transfer_obligations(object(), _sections(_rows(1)), _scope())


def test_other_transfer_cannot_be_falsely_counted_as_respawn(answer):
    state, _ = answer
    state["decision"] = "other_state_transfer"
    rows = _rows(1, event="lifecycle_handoff")
    with pytest.raises(ValueError, match="PERSISTENCE_TRANSFER_BACKEND_UNSUPPORTED"):
        resolve_transfer_obligations(object(), _sections(rows), _scope())


def test_other_transfer_with_respawn_spelling_does_not_bypass_semantic_gate(answer):
    state, _ = answer
    state["decision"] = "other_state_transfer"
    with pytest.raises(ValueError, match="PERSISTENCE_TRANSFER_BACKEND_UNSUPPORTED"):
        resolve_transfer_obligations(
            object(), _sections(_rows(1, event="player_respawn")), _scope(),
        )


def test_row_cannot_claim_unrecognized_source_requirement(answer):
    rows = _rows(1)
    rows[0]["source_requirement_id"] = "not_in_request"
    with pytest.raises(ValueError, match="SOURCE_UNBOUND"):
        resolve_transfer_obligations(object(), _sections(rows), _scope())


def test_saved_executable_plan_must_revalidate_its_runtime_hook(monkeypatch, answer):
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.complete_planner import CompleteGameDesignPlanner
    import minecraft_mod_ai.complete_planner as planner_module
    import minecraft_mod_ai.authored_production as production

    old = AuthoredPlan(
        requested_prompt="Generic requested feature",
        text="Generic requested feature design",
        structured_sections=_sections(_rows(1)),
        request_scope=_scope(),
        typed_plan_ir={"schema_version": "saved_but_unverified"},
    )
    observed = []

    def regenerate(_self, plan):
        observed.append(plan)
        from dataclasses import replace
        return replace(plan, typed_plan_ir={"regenerated": True})

    monkeypatch.setattr(CompleteGameDesignPlanner, "_author_for_production", regenerate)
    monkeypatch.setattr(
        production, "compile_authored_design",
        lambda _router, plan, **_kw: SimpleNamespace(
            assets=(), typed_plan_ir=plan.typed_plan_ir,
        ),
    )
    monkeypatch.setattr(planner_module, "trace_scope", lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(planner_module, "emit_root_cause", lambda *_a, **_kw: None)
    monkeypatch.setattr(planner_module, "repository_revision", lambda: {})
    planner = CompleteGameDesignPlanner(router=object())
    compiled = planner.compile_for_production(old)
    assert compiled.typed_plan_ir == {"regenerated": True}
    assert len(observed) == 1
    assert observed[0].structured_sections["persistence"]["specification"]["transfers"] == []
    assert observed[0].content_design["_rejected_authored_transfer_rows"]
    assert old.typed_plan_ir == {"schema_version": "saved_but_unverified"}


def test_unrelated_worksheet_row_is_not_sufficient_implementation_proof(answer):
    sections = _sections(_rows(1), keep_source_obligation=False)
    sections["integration"] = {"specification": {
        "entry_points": [{"source_requirement_id": "source_a", "trigger": "event"}],
    }}
    with pytest.raises(ValueError, match="UNVERIFIED_EXCLUSION"):
        resolve_transfer_obligations(object(), sections, _scope())


def test_respawn_claim_requires_canonical_player_state_even_if_event_is_supported(answer):
    state, _ = answer
    state["decision"] = "player_respawn_transfer"
    sections = _sections(_rows(1, event="player_respawn"))
    sections["state_model"]["specification"]["variables"][0]["owner"] = "world"
    with pytest.raises(ValueError, match="PLAYER_STATE_UNBOUND"):
        resolve_transfer_obligations(object(), sections, _scope())


def test_unscoped_original_request_is_a_valid_source_authority(answer):
    original = _sections([
        {"event": "an_event", "copy_rule": "behavior",
         "ownership": "world"},
    ])
    for section in ("behavior_contract", "verification"):
        for rows in original[section]["specification"].values():
            for row in rows:
                row.pop("source_requirement_id", None)
    resolved, audit = resolve_transfer_obligations(
        object(), original, {"requested_prompt": "A freely chosen game feature"},
    )
    assert resolved["persistence"]["specification"]["transfers"] == []
    assert len(audit) == 1
    assert audit[0]["source_requirement_id"].startswith("request_")


def test_unscoped_source_without_original_request_is_rejected(answer):
    with pytest.raises(ValueError, match="SOURCE_UNRESOLVED"):
        resolve_transfer_obligations(object(), _sections(_rows(1)), {})


def test_stale_exact_respawn_event_is_still_semantically_reviewed(answer, monkeypatch):
    from dataclasses import replace
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.complete_planner import CompleteGameDesignPlanner
    import minecraft_mod_ai.complete_planner as planner_module
    import minecraft_mod_ai.authored_production as production
    from contextlib import nullcontext
    from types import SimpleNamespace

    state, decisions = answer
    state["decision"] = "not_a_state_transfer"
    plan = AuthoredPlan(
        requested_prompt="A game feature",
        text="Source-owned generic feature design",
        structured_sections=_sections(_rows(1, event="respawn")),
        request_scope=_scope(),
        typed_plan_ir={"cached": True},
    )
    observed = []

    def regenerate(_self, authored):
        observed.append(authored)
        return replace(authored, typed_plan_ir={"rebuilt": True})

    monkeypatch.setattr(CompleteGameDesignPlanner, "_author_for_production", regenerate)
    monkeypatch.setattr(
        production, "compile_authored_design",
        lambda _router, authored, **kwargs: SimpleNamespace(
            assets=(), typed_plan_ir=authored.typed_plan_ir,
        ),
    )
    monkeypatch.setattr(planner_module, "trace_scope", lambda *a, **k: nullcontext())
    monkeypatch.setattr(planner_module, "emit_root_cause", lambda *a, **k: None)
    monkeypatch.setattr(planner_module, "repository_revision", lambda: {})
    result = CompleteGameDesignPlanner(router=object()).compile_for_production(plan)
    assert result.typed_plan_ir == {"rebuilt": True}
    assert observed[0].structured_sections["persistence"]["specification"]["transfers"] == []
    assert decisions


def test_stale_state_store_transfer_coverage_without_rows_is_not_valid():
    from minecraft_mod_ai.typed_host_generation_contract import (
        canonical_typed_state_store_config,
    )
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS

    sections = _sections([], keep_source_obligation=False)
    for section, value in sections.items():
        value["constraint_evidence_refs"] = []
        spec = value["specification"]
        spec.setdefault("inapplicable_concerns", [])
        for concern in DETAIL_RECORDS[section]:
            spec.setdefault(concern, [])
    assert canonical_typed_state_store_config(structured_sections=sections)["transfer_on_respawn"] is False
    with pytest.raises(ValueError, match="TRANSFER_COVERAGE_WITHOUT_OBLIGATION"):
        canonical_typed_state_store_config(
            structured_sections=sections,
            transfer_required=True,
        )


def test_respawn_copy_selection_never_implicitly_copies_unrequested_player_variables(answer):
    from minecraft_mod_ai.typed_plan_production import _persistence_files

    state, _calls = answer
    state["decision"] = "player_respawn_transfer"
    state["selected_states"] = {"coins"}
    sections = _sections(_rows(1, event="player_respawn"))
    sections["state_model"]["specification"]["variables"] = [
        {"name": "coins", "owner": "player", "type": "long",
         "unit": "credits", "default": "0", "domain": "nonnegative"},
        {"name": "stamina", "owner": "player", "type": "int",
         "unit": "points", "default": "100", "domain": "0..100"},
    ]
    updated, _audit = resolve_transfer_obligations(object(), sections, _scope())
    assert updated["persistence"]["specification"]["transfers"][0]["transfer_state_names"] == ["coins"]

    state_section = {"specification": {
        "variables": sections["state_model"]["specification"]["variables"],
        "invariants": [], "transitions": [], "initialization": [],
        "updates": [], "cleanup": [], "concurrency": [],
        "inapplicable_concerns": [],
    }, "constraint_evidence_refs": []}
    java_files = _persistence_files(
        package_name="example.testmod", mod_id="testmod", section=state_section,
        config={"namespace": "player_state", "schema_version": "1",
                "migrations": [], "transfer_on_respawn": True},
        structured_sections=updated,
    )
    text = java_files["src/main/java/example/testmod/AuthoredStatePersistence.java"]
    transfer = text.split("private static void transferState(", 1)[1]
    assert 'getState("coins", oldContext)' in transfer
    assert 'getState("stamina", oldContext)' not in transfer
    assert 'AuthoredStateModel.importState("stamina"' in text


def test_respawn_requires_exact_state_variable_name_binding():
    from minecraft_mod_ai.typed_plan_production import _persistence_files

    sections = _sections([{
        "event": "player_respawn",
        "copy_rule": "copy state",
        "ownership": "player",
        "transfer_state_names": ["nonexistent_state"],
    }])
    state = {"specification": {
        "variables": [
            {"name": "coins", "owner": "player", "type": "long",
             "unit": "credits", "default": "0", "domain": "nonnegative"},
        ],
        "invariants": [], "transitions": [], "initialization": [],
        "updates": [], "cleanup": [], "concurrency": [],
        "inapplicable_concerns": [],
    }, "constraint_evidence_refs": []}
    with pytest.raises(ValueError, match="VARIABLE_BINDING_INVALID"):
        _persistence_files(
            package_name="example.testmod", mod_id="testmod", section=state,
            config={"namespace": "player_state", "schema_version": "1",
                    "migrations": [], "transfer_on_respawn": True},
            structured_sections=sections,
        )


def test_late_added_player_state_is_reevaluated_against_original_transfer_requirement(answer):
    from minecraft_mod_ai.persistence_transfer_semantics import (
        refresh_respawn_transfer_bindings,
    )

    state, _calls = answer
    state["decision"] = "player_respawn_transfer"
    state["selected_states"] = {"coins"}
    sections = _sections(_rows(1, event="respawn"))
    sections["state_model"]["specification"]["variables"] = [
        {"name": "coins", "owner": "player", "type": "long",
         "unit": "credits", "default": "0", "domain": "nonnegative"},
    ]
    initial, _audit = resolve_transfer_obligations(object(), sections, _scope())
    assert initial["persistence"]["specification"]["transfers"][0]["transfer_state_names"] == ["coins"]
    initial["state_model"]["specification"]["variables"].append(
        {"name": "new_progress", "owner": "player", "type": "int",
         "unit": "levels", "default": "0", "domain": "nonnegative"},
    )
    state["selected_states"] = {"coins", "new_progress"}
    rebound = refresh_respawn_transfer_bindings(
        object(), initial, _scope(),
    )
    assert rebound["persistence"]["specification"]["transfers"][0]["transfer_state_names"] == [
        "coins", "new_progress",
    ]
    assert initial["persistence"]["specification"]["transfers"][0]["transfer_state_names"] == ["coins"]


def test_respawn_copy_without_canonical_transfer_authority_fails_closed():
    from minecraft_mod_ai.typed_plan_production import _persistence_files
    state = {"specification": {
        "variables": [{"name": "coins", "owner": "player", "type": "long",
                       "unit": "credits", "default": "0", "domain": "nonnegative"}],
    }}
    with pytest.raises(ValueError, match="TRANSFER_SOURCE_AUTHORITY_REQUIRED"):
        _persistence_files(
            package_name="example.game", mod_id="game", section=state,
            config={"namespace": "x", "schema_version": "1",
                    "migrations": [], "transfer_on_respawn": True},
        )


def test_native_transfer_receipt_caches_only_exact_source_and_canonical_player_table(answer):
    from copy import deepcopy
    from minecraft_mod_ai.persistence_transfer_semantics import (
        transfer_bindings_are_host_verified,
    )
    state, _calls = answer
    state["decision"] = "player_respawn_transfer"
    sections, _ = resolve_transfer_obligations(
        object(), _sections(_rows(1, event="respawn")), _scope(),
    )
    assert transfer_bindings_are_host_verified(sections, _scope())
    altered_source = deepcopy(_scope())
    altered_source["requirements"][0]["statement"] = "different requested effects"
    assert not transfer_bindings_are_host_verified(sections, altered_source)
    different_state = deepcopy(sections)
    different_state["state_model"]["specification"]["variables"].append(
        {"name": "new_currency", "owner": "player", "type": "long",
         "default": "0", "unit": "coins", "domain": "nonnegative"},
    )
    assert not transfer_bindings_are_host_verified(different_state, _scope())
    mutated_selection = deepcopy(sections)
    mutated_selection["persistence"]["specification"]["transfers"][0][
        "transfer_state_names"
    ].append("different_state")
    assert not transfer_bindings_are_host_verified(mutated_selection, _scope())


def test_cached_native_transfer_receipt_skips_redundant_semantic_model_call(monkeypatch, answer):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.complete_planner import CompleteGameDesignPlanner
    import minecraft_mod_ai.complete_planner as planner_module
    import minecraft_mod_ai.authored_production as production

    state, calls = answer
    state["decision"] = "player_respawn_transfer"
    sections, _ = resolve_transfer_obligations(
        object(), _sections(_rows(1, event="respawn")), _scope(),
    )
    call_count = len(calls)
    plan = AuthoredPlan(
        requested_prompt="A generic source requirement",
        text="Original design",
        structured_sections=sections,
        request_scope=_scope(),
        typed_plan_ir={"valid": "cached"},
    )
    monkeypatch.setattr(
        CompleteGameDesignPlanner, "_author_for_production",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError(
            "an unchanged verified transfer must not be reauthored"
        )),
    )
    monkeypatch.setattr(
        production, "compile_authored_design",
        lambda _router, authored, **_kwargs: SimpleNamespace(
            assets=(), typed_plan_ir=authored.typed_plan_ir,
        ),
    )
    monkeypatch.setattr(
        planner_module, "trace_scope", lambda *_a, **_k: nullcontext(),
    )
    monkeypatch.setattr(
        planner_module, "emit_root_cause", lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        planner_module, "repository_revision", lambda: {},
    )
    proposal = CompleteGameDesignPlanner(router=object()).compile_for_production(plan)
    assert proposal.typed_plan_ir == {"valid": "cached"}
    assert len(calls) == call_count


def test_production_compiler_rechecks_original_source_receipt(answer):
    from dataclasses import replace
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.authored_production import (
        _assert_compiled_transfer_source_bindings,
    )
    state, _ = answer
    state["decision"] = "player_respawn_transfer"
    sections, _audit = resolve_transfer_obligations(
        object(), _sections(_rows(1, event="player_respawn")), _scope(),
    )
    plan = AuthoredPlan(
        requested_prompt="An original source requirement",
        text="An original source requirement",
        structured_sections=sections,
        request_scope=_scope(),
        typed_plan_ir={"schema_version": "source-checked"},
    )
    _assert_compiled_transfer_source_bindings(plan)

    modified = deepcopy(sections)
    modified["state_model"]["specification"]["variables"][0]["default"] = "7"
    with pytest.raises(ValueError, match="PRODUCTION_TRANSFER_SOURCE_PROVENANCE_UNVERIFIED"):
        _assert_compiled_transfer_source_bindings(
            replace(plan, structured_sections=modified),
        )

    modified_source = deepcopy(_scope())
    modified_source["requirements"][0]["statement"] = "An unrelated source requirement"
    with pytest.raises(ValueError, match="PRODUCTION_TRANSFER_SOURCE_PROVENANCE_UNVERIFIED"):
        _assert_compiled_transfer_source_bindings(
            replace(plan, request_scope=modified_source),
        )


def test_production_without_transfer_obligation_needs_no_respawn_source_receipt():
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.authored_production import (
        _assert_compiled_transfer_source_bindings,
    )
    plan = AuthoredPlan(
        requested_prompt="Generic gameplay",
        text="Generic gameplay design",
        structured_sections=_sections([]),
        request_scope=_scope(),
        typed_plan_ir={},
    )
    _assert_compiled_transfer_source_bindings(plan)


def test_logged_seasonal_world_and_recipe_rows_do_not_claim_owner_transfer(answer):
    """Replay the actual three post-planning rows from production-logs (10)."""
    state, calls = answer
    state["decision"] = "other_state_transfer"  # contaminated row reviewer
    state["source_intent"] = "not_a_state_transfer"
    sources = [
        ("crop", "Add a seasonal crop system where each season unlocks a distinct set of farmable crops."),
        ("dish", "Add a cooking system where harvested seasonal crops can be cooked into finished dishes."),
        ("calendar", "Add a seasonal calendar that determines which crops are currently farmable and when each season begins."),
    ]
    rows = [
        {"source_requirement_id": "crop", "event": "season_change",
         "ownership": "world",
         "copy_rule": "Re-derive crop availability for the new season."},
        {"source_requirement_id": "dish", "event": "cooking_completed",
         "ownership": "player",
         "copy_rule": "Add dish to player inventory and subtract ingredients."},
        {"source_requirement_id": "calendar", "event": "season_event",
         "ownership": "world",
         "copy_rule": "Save current season and crop plots in world storage."},
    ]
    sections = _sections(rows)
    for name in ("behavior_contract", "verification"):
        spec = sections[name]["specification"]
        for key in spec:
            spec[key] = [
                {**spec[key][0], "source_requirement_id": source_id}
                for source_id, _ in sources
            ]
    scope = {"requirements": [
        {"requirement_id": source_id, "statement": statement}
        for source_id, statement in sources
    ]}
    actual, audit = resolve_transfer_obligations(object(), sections, scope)
    assert actual["persistence"]["specification"]["transfers"] == []
    assert len(audit) == 3
    assert len(calls) == 3  # one source-only review for each independent feature
    assert all("records" not in call for call in calls)


def test_genuine_unsupported_nonrespawn_owner_copy_still_blocks(answer):
    state, calls = answer
    state["source_intent"] = "other_state_transfer"
    state["decision"] = "other_state_transfer"
    source = {"requirements": [{
        "requirement_id": "source_a",
        "statement": "When the old avatar is replaced, copy saved gold into the new avatar.",
    }]}
    rows = _rows(1, event="avatar_replacement")
    with pytest.raises(ValueError, match="PERSISTENCE_TRANSFER_BACKEND_UNSUPPORTED"):
        resolve_transfer_obligations(object(), _sections(rows), source)
    assert any("records" in call for call in calls)


def test_source_and_row_transfer_classes_must_not_conflict(answer):
    state, _ = answer
    state["source_intent"] = "other_state_transfer"
    state["decision"] = "not_a_state_transfer"
    with pytest.raises(ValueError, match="SOURCE_ROW_MISMATCH"):
        resolve_transfer_obligations(
            object(), _sections(_rows(1)),
            {"requirements": [{
                "requirement_id": "source_a",
                "statement": "Copy the previous owner's state into the replacement owner.",
            }]},
        )


def test_respawn_receipt_invalidated_when_original_user_source_span_changes(answer):
    from minecraft_mod_ai.persistence_transfer_semantics import (
        transfer_bindings_are_host_verified,
    )
    state, _ = answer
    state["decision"] = "player_respawn_transfer"
    source = _scope()
    source["requirements"][0]["source_span"] = {
        "text": "On player respawn, copy the currency into the replacement player."
    }
    bound, audit = resolve_transfer_obligations(
        object(), _sections(_rows(1, event="respawn")), source,
    )
    assert not audit
    assert transfer_bindings_are_host_verified(bound, source)
    altered = deepcopy(source)
    altered["requirements"][0]["source_span"]["text"] = (
        "On player respawn, reset all player currency."
    )
    assert not transfer_bindings_are_host_verified(bound, altered)
