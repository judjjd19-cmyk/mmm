"""Model-content atomicity is independent of feature wording and field names."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS, record_field_schema
from minecraft_mod_ai.worksheet_atomic_proposition import (
    atomic_proposition_schema,
    render_atomic_proposition,
    stable_sibling_evidence,
    render_semantic_evidence,
)


@pytest.fixture
def bounded_legacy_trace_schema(monkeypatch):
    from minecraft_mod_ai import worksheet_atomic_chunker as chunker
    from minecraft_mod_ai import worksheet_semantic_completion as completion
    old_chunk = chunker.worksheet_chunk_schema
    old_adaptive = chunker.worksheet_adaptive_semantic_page_schema
    def bounded_chunk(*args, **kwargs):
        kwargs["sizing_only"] = True
        return old_chunk(*args, **kwargs)
    def bounded_adaptive(*args, **kwargs):
        kwargs["sizing_only"] = True
        return old_adaptive(*args, **kwargs)
    monkeypatch.setattr(chunker, "worksheet_chunk_schema", bounded_chunk)
    monkeypatch.setattr(chunker, "worksheet_adaptive_semantic_page_schema", bounded_adaptive)
    monkeypatch.setattr(completion, "worksheet_chunk_schema", bounded_chunk)



def _atom(basis="original_user_source", **override):
    return {
        "basis": basis,
        "subject": "The authoritative game server",
        "relation": "updates",
        "object": "the relevant host-owned state",
        **override,
    }


def test_every_canonical_prose_field_can_accept_same_small_proposition():
    """Prove compatibility against the complete current concern catalog."""
    schema = atomic_proposition_schema(["original_user_source"])
    assert all(
        schema["properties"][field]["maxLength"] < 200
        for field in ("subject", "relation", "object")
    )
    passed = 0
    for section, concerns in DETAIL_RECORDS.items():
        if section == "state_model":
            continue
        for concern, string in concerns.items():
            for field in string.split():
                canonical = record_field_schema(section, concern, field)
                if (canonical.get("type") != "string"
                        or any(x in canonical for x in ("enum", "const", "pattern"))
                        or ("maxLength" in canonical and canonical["maxLength"] < 400)):
                    continue
                rendered = render_atomic_proposition(
                    _atom(), schema, canonical,
                )
                assert rendered is not None, (section, concern, field)
                assert Draft202012Validator(canonical).is_valid(rendered)
                assert len(rendered) < 400
                passed += 1
    assert passed >= 30


def test_atom_schema_is_single_immutable_json_provenance_reference():
    schema = atomic_proposition_schema(["consumer", "condition", "consumer"])
    assert schema["properties"]["basis"]["enum"] == ["consumer", "condition"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert render_atomic_proposition(
        _atom("invented"), schema, {"type": "string", "maxLength": 512},
    ) is None


@pytest.mark.parametrize("part", ["subject", "relation", "object"])
def test_each_independent_atom_has_strict_decoder_bound(part):
    schema = atomic_proposition_schema(["original_user_source"])
    cap = schema["properties"][part]["maxLength"]
    assert render_atomic_proposition(
        _atom(**{part: "Z" * cap}),
        schema, {"type": "string", "maxLength": 512},
    ) is None
    assert render_atomic_proposition(
        _atom(**{part: "Z" * (cap - 1)}),
        schema, {"type": "string", "maxLength": 512},
    ) is None


def test_closed_object_at_its_exact_bound_is_preserved():
    schema = atomic_proposition_schema(["original_user_source"])
    value = (
        "the verified record to the requesting player and keeps the saved version available "
        "for any later lookup by the same player through the permitted read-only view."
    )
    assert len(value) == schema["properties"]["object"]["maxLength"]
    field = {"type": "string", "maxLength": 512}
    assert render_atomic_proposition(_atom(relation="publishes", object=value), schema, field) == (
        f"The authoritative game server publishes {value}"
    )
    assert render_atomic_proposition(
        _atom(relation="publishes", object=value[:-1] + ","), schema, field,
    ) is None


@pytest.mark.parametrize("part", ["subject", "relation", "object"])
def test_punctuation_only_is_a_semantic_failure(part):
    schema = atomic_proposition_schema(["original_user_source"])
    assert render_atomic_proposition(
        _atom(**{part: "."}), schema, {"type": "string", "maxLength": 512},
    ) is None


@pytest.mark.parametrize("part", ["subject", "relation", "object"])
@pytest.mark.parametrize("bad", ["TODO", "TBD", "</think>", "<|im_start|>"])
def test_model_internals_and_placeholders_never_survive_composition(part, bad):
    schema = atomic_proposition_schema(["original_user_source"])
    assert render_atomic_proposition(
        _atom(**{part: bad}), schema,
        {"type": "string", "maxLength": 512},
    ) is None


def test_non_saturated_but_long_complete_sibling_is_not_arbitrarily_discarded():
    complete = (
        "A complete source-scoped design element states that the model may "
        "retain this already authored information while another field is written."
    )
    assert 128 < len(complete) < 200
    keep, excluded = stable_sibling_evidence(
        {"previous": complete, "pending": "A" * 160},
        field="pending", transport_bounds={"previous": 512},
    )
    assert keep == {"previous": complete}
    assert not excluded


def test_saturated_sibling_is_excluded_even_if_forced_punctuation():
    # A 9B decoder can put a period at the exact maxLength. Punctuation does
    # not prove semantic completion; a truncated sibling is not source proof.
    clipped = "X" * 165 + "."
    evidence, excluded = stable_sibling_evidence(
        {"condition": clipped, "target": "TheServer", "pending": "A" * 166},
        field="pending", transport_bounds={"condition": 166},
    )
    assert "condition" not in evidence
    assert evidence["target"] == "TheServer"
    assert excluded == ("condition",)


def test_duplicate_rows_cannot_claim_distinct_semantic_source_anchor():
    req = SimpleNamespace(
        section="algorithm",
        feature={"statement": "Build a robust generic mechanic."},
    )
    row = {
        "condition": "A pending interaction is invalid.",
        "result": "A" * 160,
    }
    with pytest.raises(ValueError, match="ROW_IDENTITY_UNPROVEN"):
        render_semantic_evidence(
            req, concern="edge_cases", field="result", row_index=0,
            row_count=2, record=row, all_rows=[row, row],
            original_source="Implement a world interaction.",
        )


def test_absent_original_user_source_never_becomes_a_model_summary():
    req = SimpleNamespace(section="algorithm", feature={"statement": "A summary"})
    row = {"condition": "The action has an invalid precondition."}
    with pytest.raises(ValueError, match="ORIGINAL_SOURCE_REQUIRED"):
        render_semantic_evidence(
            req, concern="edge_cases", field="result", row_index=0,
            row_count=1, record=row, all_rows=[row], original_source="",
        )


def test_atomic_proposition_is_a_single_bounded_model_call(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.model_reasoning import repair_reasoning_metadata
    from minecraft_mod_ai.worksheet_atomic_proposition import (
        generate_atomic_semantic_field,
    )
    req = SimpleNamespace(
        section="behavior_contract",
        router=SimpleNamespace(generate_text=lambda *_a, **_k: ""),
        feature={"statement": "Describe a valid action."},
        budget=SimpleNamespace(consume=lambda _s: None),
        media_paths=(),
    )
    prior = {"owner": "The authoritative game server"}
    calls = []
    def generate(*args, **kwargs):
        calls.append(kwargs["response_schema"])
        assert kwargs["allow_repair_reasoning"] is True
        assert repair_reasoning_metadata() == {"mmm_repair_reasoning": True}
        return _atom(basis="owner")
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        generate,
    )
    value = generate_atomic_semantic_field(
        req, concern="entry_conditions", field="trigger", row_index=0,
        row_count=1, record=prior, all_rows=[prior],
        canonical_field={"type": "string", "minLength": 1, "maxLength": 512},
        original_source="Implement a world interaction.",
    )
    assert value == (
        "The authoritative game server updates the relevant host-owned state."
    )
    assert len(calls) == 1
    assert "complete_field" not in calls[0]["properties"]
    assert "clauses" not in calls[0]["properties"]



def test_field_role_registry_covers_real_concern_catalog_and_nongame_prompts():
    from minecraft_mod_ai.worksheet_field_semantics import (
        semantic_field_kind, verify_field_role_manifest,
    )
    assert verify_field_role_manifest() >= 70
    assert semantic_field_kind("behavior_contract", "actors", "name") == "literal"
    assert semantic_field_kind("behavior_contract", "actors", "role") == "prose"
    assert semantic_field_kind("behavior_contract", "actors", "authority") == "prose"
    assert semantic_field_kind("algorithm", "edge_cases", "result") == "prose"
    assert semantic_field_kind("algorithm", "randomness", "determinism") == "prose"
    assert semantic_field_kind("integration", "module_interfaces", "input") == "prose"
    assert semantic_field_kind("integration", "module_interfaces", "output") == "prose"
    assert semantic_field_kind("verification", "success_cases", "then") == "prose"
    assert semantic_field_kind("algorithm", "formulae", "expression") == "symbolic"
    assert semantic_field_kind("algorithm", "steps", "operation") == "literal"
    assert semantic_field_kind("integration", "entry_points", "trigger") == "literal"
    assert semantic_field_kind("resources_and_ui", "registries", "identifier") == "literal"
    assert semantic_field_kind("authority_and_network", "payloads", "field") == "literal"
    assert semantic_field_kind("behavior_contract", "inputs", "type") == "literal"


def test_worksheet_role_manifest_rejects_an_undeclared_string(monkeypatch):
    from minecraft_mod_ai import worksheet_field_semantics as roles

    monkeypatch.setitem(roles._STRING_FIELD_ROLES["behavior_contract"],
                        "entry_conditions", ("", "trigger"))
    with pytest.raises(ValueError, match=r"REQUIRES_ONE_DECLARATION: behavior_contract\.entry_conditions\.owner"):
        roles.verify_field_role_manifest()


def test_saturated_expression_uses_typed_syntax_not_narrative(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    from minecraft_mod_ai.worksheet_semantic_completion import (
        complete_saturated_concern_rows,
    )
    req = SimpleNamespace(
        section="algorithm",
        router=SimpleNamespace(generate_text=lambda *a, **kw: ""),
        feature=None, prompt="Calculate a source-scoped derived value.",
        budget=None, media_paths=(), completed={},
    )
    prior = [{"expression": "x" * 160}]
    projection = [(0, {"formulae": [{"expression": "x" * 160}]})]
    model_calls = []
    def typed_model(*args, **kwargs):
        schema = kwargs["response_schema"]
        model_calls.append(schema)
        assert set(schema["properties"]) == {"basis", "segments"}
        assert "subject" not in schema["properties"]
        return {
            "basis": "original_user_source",
            "segments": ["derived_value = source_value + 1"],
        }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        typed_model,
    )
    repaired, snapshots = complete_saturated_concern_rows(
        req, "formulae", [(0, WorksheetConcernChunk(
            ("formulae",), {"formulae": ("expression",)},
        ))], prior, projection,
    )
    assert len(model_calls) == 1
    assert repaired[0]["expression"] == "derived_value = source_value + 1"
    assert snapshots[0][1]["formulae"][0]["expression"] == repaired[0]["expression"]
    assert prior == [{"expression": "x" * 160}]


def test_every_declared_role_maps_to_real_canonical_fields():
    from minecraft_mod_ai.worksheet_field_semantics import semantic_field_kind
    count = 0
    for section, concerns in DETAIL_RECORDS.items():
        for concern, fields in concerns.items():
            for field in fields.split():
                role = semantic_field_kind(section, concern, field)
                assert role in {"prose", "literal", "typed", "symbolic"}
                if section == "state_model":
                    assert role == "typed"
                count += 1
    assert count >= 200



def test_short_copula_relation_is_not_mistaken_for_truncated_prose():
    schema = atomic_proposition_schema(["original_user_source"])
    assert render_atomic_proposition(
        _atom(subject="The validation state", relation="is", object="ready"),
        schema, {"type": "string", "maxLength": 512},
    ) == "The validation state is ready."



def test_semantic_composition_checks_complete_triple_not_relation_suffix():
    schema = atomic_proposition_schema(["original_user_source"])
    relation = (
        "emits seasonal_crop_unlock(season_id) and "
        "seasonal_crop_registry(season_id, crops) to"
    )
    assert len(relation) == 85
    # Reproduces the actual transport shape in planning-logs (21):
    # relation at 85/88 chars ending in "to" + a completed object.
    assert render_atomic_proposition(
        _atom(
            subject="SeasonalCropManager", relation=relation,
            object="world_state",
        ), schema, {"type": "string", "maxLength": 512},
    ) == "SeasonalCropManager " + relation + " world_state."
    # The actual final boundary, unlike an interior connective, is unfinished.
    assert render_atomic_proposition(
        _atom(subject="SeasonalCropManager", relation=relation, object="because"),
        schema, {"type": "string", "maxLength": 512},
    ) is None


def test_host_owned_interface_contract_binds_input_to_consumer_and_output_to_producer():
    req = SimpleNamespace(
        section="integration", feature={"statement": "A generic multiplayer mod."},
    )
    original = "Connect game-facing modules with typed interfaces."
    row = {
        "producer": "StateAuthority",
        "consumer": "WorldDisplay",
        "input": "A" * 160,
        "output": "B" * 160,
    }
    _data, input_schema = render_semantic_evidence(
        req, concern="module_interfaces", field="input", row_index=0,
        row_count=1, record=row, all_rows=[row], original_source=original,
        transport_bounds={"producer": 160, "consumer": 160},
    )
    assert input_schema["properties"]["subject"]["enum"] == ["WorldDisplay"]
    assert input_schema["properties"]["basis"]["enum"] == ["consumer"]
    assert render_atomic_proposition(
        _atom(
            basis="consumer", subject="StateAuthority",
            relation="sends", object="an item reference",
        ), input_schema, {"type": "string", "maxLength": 512},
    ) is None
    assert render_atomic_proposition(
        _atom(
            basis="consumer", subject="WorldDisplay",
            relation="receives", object="the verified item reference",
        ), input_schema, {"type": "string", "maxLength": 512},
    ) == "WorldDisplay receives the verified item reference."
    _data, output_schema = render_semantic_evidence(
        req, concern="module_interfaces", field="output", row_index=0,
        row_count=1, record=row, all_rows=[row], original_source=original,
    )
    assert output_schema["properties"]["subject"]["enum"] == ["StateAuthority"]
    assert output_schema["properties"]["basis"]["enum"] == ["producer"]


def test_real_trace_wrong_owner_and_boundary_are_separate_validity_dimensions():
    req = SimpleNamespace(section="integration", feature=None)
    original = "Create a seasonal system with distinct producer and consumer modules."
    row = {
        "producer": "SeasonalCropManager",
        "consumer": "CookingStation",
        "output": (
            "SeasonalCropManager emits seasonal_crop_unlock(season_id) "
            "and seasonal_crop_registry(season_id, crops) to world_state"
        ),
    }
    _, schema = render_semantic_evidence(
        req, concern="module_interfaces", field="input", row_index=0,
        row_count=1, record=row, all_rows=[row], original_source=original,
    )
    invalid_role = _atom(
        basis="consumer", subject="SeasonalCropManager",
        relation=(
            "emits seasonal_crop_unlock(season_id) and "
            "seasonal_crop_registry(season_id, crops) to"
        ),
        object="world_state",
    )
    assert render_atomic_proposition(
        invalid_role, schema, {"type": "string", "maxLength": 512},
    ) is None
    correct_role = {
        **invalid_role,
        "subject": "CookingStation",
        "relation": "receives seasonal registry updates from",
        "object": "SeasonalCropManager",
    }
    assert render_atomic_proposition(
        correct_role, schema, {"type": "string", "maxLength": 512},
    ) == "CookingStation receives seasonal registry updates from SeasonalCropManager."


def test_missing_interface_owner_fails_before_any_model_sampling():
    req = SimpleNamespace(section="integration", feature=None)
    row = {"producer": "SomeProducer", "input": "A" * 160}
    with pytest.raises(ValueError, match="INTERFACE_OWNER_UNPROVEN"):
        render_semantic_evidence(
            req, concern="module_interfaces", field="input", row_index=0,
            row_count=1, record=row, all_rows=[row],
            original_source="Provide a typed module interface.",
        )


def test_other_concerns_are_not_forced_into_interface_subject_roles():
    req = SimpleNamespace(section="algorithm", feature=None)
    row = {"condition": "The action is invalid."}
    _, schema = render_semantic_evidence(
        req, concern="edge_cases", field="result", row_index=0,
        row_count=1, record=row, all_rows=[row],
        original_source="Reject invalid operations.",
    )
    assert "subject" not in schema["properties"]
    assert "effects" in schema["properties"]
    assert schema["properties"]["basis"]["enum"] == ["condition"]



def test_semantic_repair_owner_files_are_explicit_checkpoint_identity_inputs():
    from minecraft_mod_ai.planner_checkpoint import _PLANNER_OWNER_FILES
    # Both accepted request-designs and partial concern batches must become
    # cache-incompatible if the atomic grammar or role schema changes.
    assert {
        "worksheet_semantic_completion.py",
        "worksheet_atomic_proposition.py",
        "worksheet_field_semantics.py",
        "worksheet_concern_batch_author.py",
    } <= set(_PLANNER_OWNER_FILES)


def test_actual_model_owner_mismatch_is_rejected_before_publication(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_proposition import (
        generate_atomic_semantic_field,
    )
    req = SimpleNamespace(
        section="integration",
        router=SimpleNamespace(generate_text=lambda *_a, **_k: ""),
        feature={"statement": "A generic producer-consumer game interface."},
        budget=None, media_paths=(),
    )
    row = {
        "producer": "StateManager",
        "consumer": "ViewComponent",
        "output": "StateManager publishes validated state updates.",
    }
    seen = []
    def invalid_model(*args, **kwargs):
        schema = kwargs["response_schema"]
        seen.append(schema)
        return _atom(
            basis="consumer", subject="StateManager",
            relation="sends to", object="the view component",
        )
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        invalid_model,
    )
    with pytest.raises(ValueError, match="WORKSHEET_ATOM_UNRESOLVED"):
        generate_atomic_semantic_field(
            req, concern="module_interfaces", field="input",
            row_index=0, row_count=1, record=row, all_rows=[row],
            canonical_field={"type": "string", "minLength": 1, "maxLength": 512},
            original_source="Build an authoritative state display.",
        )
    assert seen[0]["properties"]["subject"]["enum"] == ["ViewComponent"]
    assert seen[0]["properties"]["basis"]["enum"] == ["consumer"]



def test_authored_page_rejects_decoder_valid_repeated_filler_but_not_identifiers():
    from minecraft_mod_ai.authored_structured_design import _unresolved_authored_page
    schema = {"properties": {"edge_cases": {"items": {
        "properties": {
            "condition": {"type": "string", "maxLength": 512},
            "result": {"type": "string", "maxLength": 512},
        },
        "required": ["condition", "result"],
    }}}}
    source = {"edge_cases": [{
        "condition": "A guard is satisfied.",
        "result": "Z" * 160,
    }]}
    assert "degenerate prose" in str(_unresolved_authored_page(
        source, schema, section="algorithm",
    ))
    source["edge_cases"][0]["result"] = (
        "The server rejects the invalid mutation without changing "
        "world state or deducting the player's resources."
    )
    assert not _unresolved_authored_page(source, schema, section="algorithm")
    # State and literal tokens are not natural-language prose.
    literal = {"formulae": [{"expression": "X" * 160}]}
    literal_schema = {"properties": {"formulae": {"items": {
        "properties": {"expression": {"type": "string", "maxLength": 512}},
        "required": ["expression"],
    }}}}
    assert not _unresolved_authored_page(
        literal, literal_schema, section="algorithm",
    )

def test_real_9b_trace_shared_caller_callee_recovers_first_512_char_contract(
    monkeypatch, bounded_legacy_trace_schema,
):
    """The failed 31st production run: two distinct responsibilities share edges."""
    import json
    from copy import deepcopy
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    from minecraft_mod_ai.worksheet_semantic_completion import (
        complete_saturated_concern_rows,
    )

    req = SimpleNamespace(
        section="integration",
        feature={
            "statement": "Seasonal crops are farmed and cooked.",
            "source_span": {"text": "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."},
        },
        prompt="Seasonal crops are farmed and cooked.",
        router=SimpleNamespace(generate_text=lambda *a, **k: ""),
        budget=None, media_paths=(),
    )
    rows = [
        {
            "caller": "재배자", "callee": "SeasonalCropManager",
            "contract": (
                "When the player opens the farm plot screen while the current "
                "in-game season is not spring and the season transition has "
                "already been announced, the manager re-evaluates the farm plot "
                "inventory against the active season's crop whitelist: crops "
                "in the current season's whitelist become farmable, crops "
                "outside it become unavailable, and the player receives a "
                "season-change notification listing newly unlocked crops. "
                "Only crops belonging to the active season are farmable, "
                "so planting is rejected for off-season and"
            ),
        },
        {
            "caller": "재배자", "callee": "SeasonalCropManager",
            "contract": (
                "When the active season's crop roster is unlocked and the "
                "player can plant, grow, harvest, and cook that season's crops, "
                "the farm plot screen presents exactly one unlocked crop set "
                "and one active recipe set for the current season, and the "
                "player harvests a carrot and cooks it into a carrot stew."
            ),
        },
    ]
    calls = []
    def bounded_atom(_router, _role, messages, *, response_schema, **kwargs):
        payload = json.loads(messages[-1]["content"])
        calls.append(payload)
        assert payload["host_row_disambiguation"]["record_slot"] == 0
        return {
            "basis": "callee",
            "subject": "SeasonalCropManager",
            "relation": "allows",
            "object": "planting crops from the active season",
        }

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        bounded_atom,
    )
    page = WorksheetConcernChunk(
        ("responsibilities",),
        {"responsibilities": ("caller", "callee", "contract")},
    )
    original = [(0, {"responsibilities": deepcopy(rows)})]
    restored, projected = complete_saturated_concern_rows(
        req, "responsibilities", [(0, page)], rows, original,
        full_row_authored=True,
    )
    assert len(calls) == 1
    assert restored[0]["contract"] == (
        "SeasonalCropManager allows planting crops from the active season."
    )
    assert restored[1] == rows[1]
    assert projected[0][1]["responsibilities"] == restored
    assert original[0][1]["responsibilities"] == rows


def test_same_sibling_rows_with_identical_target_draft_still_fail_closed():
    req = SimpleNamespace(section="integration", feature=None)
    row = {"caller": "Farmer", "callee": "CropService", "contract": "A" * 512}
    with pytest.raises(ValueError, match="ROW_IDENTITY_UNPROVEN"):
        render_semantic_evidence(
            req, concern="responsibilities", field="contract",
            row_index=0, row_count=2, record=row, all_rows=[row, row],
            original_source="Implement farming and cooking.",
        )

def test_atomic_mutation_typed_operation_contract_rejects_narrative_caps():
    from minecraft_mod_ai.worksheet_field_semantics import semantic_field_kind
    from minecraft_mod_ai.worksheet_mutation_effects import (
        mutation_edits_schema, render_mutation_edits,
    )
    assert semantic_field_kind("algorithm", "atomic_mutations", "mutations") == "prose"
    schema = mutation_edits_schema()
    canonical = {"type": "string", "minLength": 1, "maxLength": 512}
    item = schema["properties"]["edits"]["items"]
    assert "change" not in item["properties"]  # the failed free-prose transport
    assert "enum" in item["properties"]["operation"]
    valid = {"basis": "original_user_source", "edits": [
        {"target": "active_season", "operation": "assign", "operand": "next_season"},
        {"target": "farmable_crops", "operation": "recompute", "operand": "active_season"},
        {"target": "off_season_crops", "operation": "disable", "operand": ""},
        {"target": "harvested_crops", "operation": "insert", "operand": "crop_id"},
    ]}
    assert render_mutation_edits(valid, schema, canonical) == (
        "active_season: assign next_season; "
        "farmable_crops: recompute active_season; "
        "off_season_crops: disable; harvested_crops: insert crop_id."
    )
    assert render_mutation_edits({
        "basis": "original_user_source", "edits": [
            {"target": "seasonal_crop_system", "operation": "Define a seasonal system",
             "operand": ""}
        ]}, schema, canonical) is None
    assert render_mutation_edits({
        "basis": "original_user_source", "edits": [
            {"target": "farmable_crops", "operation": "assign", "operand": ""}
        ]}, schema, canonical) is None
    assert render_mutation_edits({
        "basis": "original_user_source", "edits": [
            {"target": "seasonal crops", "operation": "enable", "operand": ""}
        ]}, schema, canonical) is None
    assert render_mutation_edits({
        "basis": "original_user_source", "edits": [
            {"target": "farmable_crops", "operation": "enable", "operand": ""},
            {"target": "farmable_crops", "operation": "enable", "operand": ""},
        ]}, schema, canonical) is None


def test_real_35th_run_freestyle_change_payload_cannot_recur():
    import json
    from jsonschema import Draft202012Validator
    from minecraft_mod_ai.worksheet_mutation_effects import mutation_edits_schema
    actual_35th_trace = json.loads(
        '{"basis":"original_user_source","edits":['
        '{"target":"seasonal_crop_system",'
        '"change":"Define a seasonal crop system in which each season unlocks a fixed, "}]}'
    )
    schema = mutation_edits_schema()
    assert not Draft202012Validator(schema).is_valid(actual_35th_trace)
    item = schema["properties"]["edits"]["items"]
    assert tuple(item["required"]) == ("target", "operation", "operand")


def test_real_33rd_run_truncated_atomic_mutations_authors_typed_writes(
    monkeypatch, bounded_legacy_trace_schema,
):
    import json
    from copy import deepcopy
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    from minecraft_mod_ai.worksheet_semantic_completion import (
        complete_saturated_concern_rows,
    )
    source = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
    req = SimpleNamespace(
        section="algorithm",
        feature={"statement": "Farm seasonal crops.",
                 "source_span": {"text": source}},
        prompt=source, budget=None, media_paths=(),
        router=SimpleNamespace(generate_text=lambda *a, **k: ""),
    )
    rows = [{
        "mutations": ("On entering the farm plot screen, "
                      "SeasonalCropManager reads active_season and "
                      "re-evaluates the farm plot inventory: for each "
                      "stored crop, if crop.season equals ")[:160],
        "commit": "Reject planting off-season crops after re-evaluation.",
    }]
    seen = []
    def author(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        seen.append(evidence)
        assert "edits" in response_schema["properties"]
        assert "change" not in response_schema["properties"]["edits"]["items"]["properties"]
        return {
            "basis": "original_user_source",
            "edits": [
                {"target": "active_season", "operation": "assign", "operand": "next_season"},
                {"target": "farmable_crops", "operation": "recompute", "operand": "active_season"},
                {"target": "farm_plot_inventory", "operation": "recompute", "operand": "farmable_crops"},
                {"target": "harvested_crops", "operation": "insert", "operand": "crop_id"},
            ],
        }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", author,
    )
    page = WorksheetConcernChunk(
        ("atomic_mutations",),
        {"atomic_mutations": ("mutations", "commit")},
    )
    outputs = [(1, {"atomic_mutations": deepcopy(rows)})]
    actual, projected = complete_saturated_concern_rows(
        req, "atomic_mutations", [(1, page)], rows, outputs,
        adaptive_transport=True,
    )
    assert len(seen) == 1
    assert len(actual) == 1
    assert "active_season: assign next_season" in actual[0]["mutations"]
    assert "farm_plot_inventory: recompute farmable_crops" in actual[0]["mutations"]
    assert actual[0]["commit"] == rows[0]["commit"]
    assert projected[0][1]["atomic_mutations"] == actual
    assert outputs[0][1]["atomic_mutations"] == rows


def test_semantic_template_roles_do_not_silently_reclassify_prose_as_literal():
    """Protect all canonical concerns against the 33rd run's role mismatch."""
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai.worksheet_field_semantics import semantic_field_kind
    from minecraft_mod_ai.task_template_catalog import load_record_template

    checked = 0
    for section, concerns in DETAIL_RECORDS.items():
        if section == "state_model":
            continue  # native typed state IR uses a different contract
        for concern, names in concerns.items():
            props = load_record_template(
                f"feature/{section}/{concern}"
            )["record_schema"]["properties"]
            for name in names.split():
                field = props.get(name, {})
                if field.get("type") != "string":
                    continue
                role = semantic_field_kind(section, concern, name)
                declared = field.get("x-mmm-semantic-role")
                if declared is not None:
                    assert role == declared, (section, concern, name)
                # A new natural-language field cannot silently inherit the
                # literal ABI repair policy and fail at decoder saturation.
                instruction = str(field.get("description") or "").strip().lower()
                natural_language_instruction = instruction.startswith((
                    "describe ", "explain ", "specify ", "narrate ",
                    "outline ", "state how ", "record how ",
                ))
                if natural_language_instruction:
                    assert role == "prose", (section, concern, name)
                    checked += 1
    assert checked >= 3  # mutation, commit, rollback are now covered


def test_union_server_action_text_uses_semantic_completion_gate():
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    from minecraft_mod_ai.worksheet_semantic_completion import complete_saturated_concern_rows
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            return {"intent": "Read actual item availability and display eligible destinations."}
    request = SimpleNamespace(section="resources_and_ui", router=Router(),
        prompt="Show eligible destinations with item availability.", feature=None, budget=None)
    rows = [{"server_action": "Read actual item availability and"}]
    page = WorksheetConcernChunk(("interactions",), {"interactions": ("server_action",)})
    revised, projected = complete_saturated_concern_rows(
        request, "interactions", [(0, page)], rows,
        [(0, {"interactions": rows})], full_row_authored=True)
    assert calls == ["ui_action_intent_repair"]
    assert revised[0]["server_action"].endswith("destinations.")
    assert projected[0][1]["interactions"] == revised
    assert rows[0]["server_action"].endswith(" and")
