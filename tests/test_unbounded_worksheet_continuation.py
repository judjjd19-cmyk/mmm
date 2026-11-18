"""Worksheet transport pages are never total feature cardinality limits.

Test the actual host page merger using model-facing stubs; no specific game
request, dependency on a live model, or CI provider is involved.
"""
import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns


def _request(section, concern, initial=4):
    counts = {name: 0 for name in DETAIL_RECORDS[section]}
    counts[concern] = initial
    chunks = pack_section_concerns(section, record_counts=counts)
    return design._PlannerSectionRequest(
        router=object(),
        prompt="Implement every source-owned action, no omissions",
        section=section,
        completed={},
        media_paths=(),
        chunks=chunks,
        slots=1,
        record_counts=counts,
    )


def _simulate_transport(monkeypatch, additional_total, *, repeat=False):
    performed = []
    cardinalities = []

    def count(_router, _prompt, *, section, concern, first_rows, **_kwargs):
        cardinalities.append(len(first_rows))
        return additional_total

    def generate(_router, _prompt, *, page, section_context, record_counts, **_kwargs):
        concern = page.concerns[0]
        fields = page.concerns.field_projection[concern]
        size = record_counts[concern]
        offset = (section_context or {}).get("accepted_prior_total", 0)
        if repeat:
            offset = 0
        performed.append((offset, size, tuple(fields)))
        return {concern: [
            {name: f"{name}_{offset + i}" for name in fields}
            for i in range(size)
        ]}

    monkeypatch.setattr(design, "_generate_concern_additional_record_total", count)
    monkeypatch.setattr(design, "_generate_authored_chunk", generate)
    # Legacy direct-concern assertions keep their own count stub. The section
    # assembler now groups independent count decisions; route that fixture
    # through the same injected bounded estimate rather than a real model.
    def batched(request, first, order):
        active = [name for name in order if first[name][0]]
        # Emulate the new host-owned batch receipt while keeping this test's
        # existing per-concern fake model count deterministic.
        stage = request.section + "::batched-additional-count-v1:0"
        evidence = {"first_rows": {name: first[name][0] for name in active}}
        cache = request.checkpoint
        cached = (
            cache.load_request_design_stage(
                request.feature, request.shared_state_variables, stage, evidence)
            if cache is not None and request.feature is not None else None
        )
        if cached is not None:
            return cached
        result = {
            name: design._generate_concern_additional_record_total(
                request.router, request.prompt, section=request.section,
                concern=name, completed=request.completed,
                first_rows=first[name][0],
            )
            for name in active
        }
        if cache is not None and request.feature is not None:
            cache.save_request_design_stage(
                request.feature, request.shared_state_variables, stage,
                evidence, result)
        return result
    monkeypatch.setattr(design, "_batched_concern_additional_record_totals", batched)
    return performed, cardinalities


def test_one_feature_concern_can_author_nine_records_over_three_batches(monkeypatch):
    _calls, counts = _simulate_transport(monkeypatch, 5)
    request = _request("persistence", "stored_state")
    indexed = [
        (index, page)
        for index, page in enumerate(request.chunks, 1)
        if page[0] == "stored_state"
    ]
    rows, pages = design._generate_concern_pages(request, "stored_state", indexed)
    assert len(rows) == 9
    assert counts == [4]
    assert len({tuple(sorted(row.items())) for row in rows}) == 9
    assert set(dict(pages)) == {index for index, _ in indexed}
    for _, value in pages:
        assert len(value["stored_state"]) == 9
    assert all(
        row[field] == f"{field}_{i}"
        for i, row in enumerate(rows)
        for field in DETAIL_RECORDS["persistence"]["stored_state"].split()
    )


def test_final_worksheet_accepts_more_than_four_host_merged_rows(monkeypatch):
    _simulate_transport(monkeypatch, 9)
    request = _request("persistence", "stored_state")
    section = design._author_section(request, allow_parallel=False)
    assert len(section["specification"]["stored_state"]) == 13
    identifier = DETAIL_RECORDS["persistence"]["stored_state"].split()[0]
    assert len({row[identifier] for row in section["specification"]["stored_state"]}) == 13


def test_continuation_rejects_duplicate_records_instead_of_silently_truncating(monkeypatch):
    _simulate_transport(monkeypatch, 1, repeat=True)
    monkeypatch.setattr(
        design, "_reconcile_duplicate_concern_continuation",
        lambda *_args, **_kwargs: {
            "source_quote": "source-owned action",
            "missing_action": "implement a distinct source-owned action",
        },
    )
    # A source-specific authoring attempt that still repeats the accepted
    # record is never allowed to count as forward progress.
    def still_duplicate(_router, _prompt, *, page, record_counts, **_kw):
        concern = page.concerns[0]
        return {concern: [
            {field: f"{field}_0" for field in page.concerns.field_projection[concern]}
            for _ in range(record_counts[concern])
        ]}
    monkeypatch.setattr(design, "_generate_source_gap_targeted_page", still_duplicate)
    request = _request("persistence", "stored_state")
    indexed = [
        (index, page)
        for index, page in enumerate(request.chunks, 1)
        if page[0] == "stored_state"
    ]
    with pytest.raises(ValueError, match="CONTINUATION_NO_PROGRESS"):
        design._generate_concern_pages(request, "stored_state", indexed)


def test_action_repair_accepts_more_than_four_source_actions(monkeypatch):
    import minecraft_mod_ai.model_concurrency as concurrency

    monkeypatch.setattr(
        concurrency, "router_native_model_parallelism", lambda *_a, **_kw: 1,
    )
    monkeypatch.setattr(
        design, "_generate_section_record_counts",
        lambda *_a, **_kw: {
            key: 0 for key in DETAIL_RECORDS["state_model"]
        },
    )
    requests = []

    def fake_section(request, *, allow_parallel):
        requests.append(request)
        return {
            "specification": {
                **{key: [] for key in DETAIL_RECORDS["state_model"]},
                "updates": [{"trigger": f"op_{i}"} for i in range(11)],
            },
            "constraint_evidence_refs": [],
        }

    monkeypatch.setattr(design, "_author_section", fake_section)
    result = design.author_state_repair_section(
        object(), "eleven distinct source-owned operations",
        behavior_contract={"specification": {}, "constraint_evidence_refs": []},
        required_action_count=11,
        shared_state_variables=(),
    )
    assert len(result["state_model"]["specification"]["updates"]) == 11
    assert requests[0].record_counts["updates"] == 4
    assert requests[0].minimum_action_count == 11


def test_action_repair_cannot_count_underfilled_page_as_coverage(monkeypatch):
    import minecraft_mod_ai.model_concurrency as concurrency

    monkeypatch.setattr(
        concurrency, "router_native_model_parallelism", lambda *_a, **_kw: 1,
    )
    monkeypatch.setattr(
        design, "_generate_section_record_counts",
        lambda *_a, **_kw: {
            key: 0 for key in DETAIL_RECORDS["state_model"]
        },
    )
    monkeypatch.setattr(
        design, "_author_section",
        lambda _request, *, allow_parallel: {
            "specification": {
                **{key: [] for key in DETAIL_RECORDS["state_model"]},
                "updates": [{"trigger": "one_op"}],
            },
            "constraint_evidence_refs": [],
        },
    )
    with pytest.raises(ValueError, match="ACTION_REPAIR_SOURCE_OPERATIONS_MISSING"):
        design.author_state_repair_section(
            object(), "eleven independent operations",
            behavior_contract={"specification": {}, "constraint_evidence_refs": []},
            required_action_count=11,
            shared_state_variables=(),
        )


def test_duplicate_continuation_page_is_repaired_without_accepting_failed_rows(monkeypatch):
    retry_receipts = []

    def count(_router, _prompt, **kwargs):
        return 1

    def generate(_router, _prompt, *, page, section_context, record_counts, **kwargs):
        concern = page.concerns[0]
        fields = page.concerns.field_projection[concern]
        if (section_context or {}).get("accepted_prior_total"):
            duplicate = "rejected_duplicate_rows" not in section_context
            offset = 0 if duplicate else section_context["accepted_prior_total"]
            retry_receipts.append(not duplicate)
        else:
            offset = 0
        return {concern: [
            {field: f"{field}_{offset + index}" for field in fields}
            for index in range(record_counts[concern])
        ]}

    monkeypatch.setattr(design, "_generate_concern_additional_record_total", count)
    monkeypatch.setattr(design, "_generate_authored_chunk", generate)
    request = _request("persistence", "stored_state")
    pages = [
        (i, chunk)
        for i, chunk in enumerate(request.chunks, 1)
        if chunk[0] == "stored_state"
    ]
    rows, output_pages = design._generate_concern_pages(
        request, "stored_state", pages,
    )
    assert len(rows) == 5
    assert all(len(value["stored_state"]) == 5 for _, value in output_pages)
    assert True in retry_receipts


def test_hundred_source_records_are_not_limited_by_one_transport_page(monkeypatch):
    _simulate_transport(monkeypatch, 96)
    request = _request("persistence", "stored_state")
    records = design._author_section(request, allow_parallel=False)
    rows = records["specification"]["stored_state"]
    assert len(rows) == 100
    identifying_field = DETAIL_RECORDS["persistence"]["stored_state"].split()[0]
    assert len({row[identifying_field] for row in rows}) == 100


def test_single_frozen_total_never_requeries_model_on_each_worksheet_page(monkeypatch):
    performed, counts = _simulate_transport(monkeypatch, 17)
    request = _request("persistence", "stored_state")
    rows = design._author_section(request, allow_parallel=False)[
        "specification"]["stored_state"]
    assert len(rows) == 21
    assert counts == [4]
    assert sorted(set(offset for offset, size, _ in performed)) == [0, 4, 8, 12, 16, 20]


def test_frozen_total_zero_stops_without_another_model_field_page(monkeypatch):
    performed, counts = _simulate_transport(monkeypatch, 0)
    request = _request("persistence", "stored_state")
    rows = design._author_section(request, allow_parallel=False)[
        "specification"]["stored_state"]
    assert len(rows) == 4
    assert counts == [4]
    assert set(offset for offset, _, _ in performed) == {0}


def test_canonical_state_symbol_identity_rejects_redefined_name():
    assert design._concern_record_identity(
        "state_model", "variables",
        {"name": "coins", "type": "number", "default": "0"},
    ) == design._concern_record_identity(
        "state_model", "variables",
        {"name": "coins", "type": "string", "default": "unlimited"},
    )
    assert design._concern_record_identity(
        "state_model", "variables", {"name": "coins"},
    ) != design._concern_record_identity(
        "state_model", "variables", {"name": "stamina"},
    )
    # Different server actions may share an event; source semantics, not
    # a generic 'trigger' string, determine their relationship.
    assert design._concern_record_identity(
        "state_model", "updates",
        {"trigger": "server_tick", "mutation": "coins+=1"},
    ) != design._concern_record_identity(
        "state_model", "updates",
        {"trigger": "server_tick", "mutation": "health-=1"},
    )


def test_completed_worksheet_batches_resume_without_repeating_model_calls(monkeypatch):
    from dataclasses import replace
    from copy import deepcopy
    import json

    class InMemoryCheckpoint:
        def __init__(self):
            self.values = {}
            self.saved = []

        def _key(self, feature, shared, stage, inputs):
            return (
                feature["requirement_id"], stage,
                json.dumps(inputs, sort_keys=True, default=str),
            )

        def load_request_design_stage(self, feature, shared, stage, inputs):
            return deepcopy(self.values.get(self._key(feature, shared, stage, inputs)))

        def save_request_design_stage(self, feature, shared, stage, inputs, value):
            key = self._key(feature, shared, stage, inputs)
            self.values[key] = deepcopy(value)
            self.saved.append(stage)

    _simulate_transport(monkeypatch, 9)
    cache = InMemoryCheckpoint()
    feature = {"requirement_id": "arbitrary_source_feature"}
    request = replace(
        _request("persistence", "stored_state"),
        checkpoint=cache, feature=feature,
    )
    first = design._author_section(request, allow_parallel=False)
    assert len(first["specification"]["stored_state"]) == 13
    assert any("batched-additional-count" in stage for stage in cache.saved)
    assert sum("batch:" in stage for stage in cache.saved) >= 4

    # The same request, verified source context, and previous ledger must
    # reuse every successful batch without a new model call.
    def forbidden(*_args, **_kwargs):
        raise AssertionError("a source-addressed accepted page must not rerun")

    monkeypatch.setattr(design, "_generate_authored_chunk", forbidden)
    monkeypatch.setattr(design, "_generate_concern_additional_record_total", forbidden)
    resumed = design._author_section(request, allow_parallel=False)
    assert resumed == first

    # A changed source requirement can never borrow those pages.
    changed = replace(request, prompt="different source request")
    with pytest.raises(AssertionError, match="must not rerun"):
        design._author_section(changed, allow_parallel=False)


def test_false_additional_cardinality_is_reconciled_without_fake_records(monkeypatch):
    _simulate_transport(monkeypatch, 1, repeat=True)
    reviews = []
    def review(_router, _prompt, *, accepted, rejected, remaining, **_kwargs):
        reviews.append((len(accepted), len(rejected), remaining))
        return None  # independent source-coverage audit found no missing behavior

    monkeypatch.setattr(
        design, "_reconcile_duplicate_concern_continuation", review,
    )
    request = _request("persistence", "stored_state", initial=1)
    pages = [
        (i, chunk)
        for i, chunk in enumerate(request.chunks, 1)
        if chunk[0] == "stored_state"
    ]
    rows, results = design._generate_concern_pages(
        request, "stored_state", pages,
    )
    assert reviews == [(1, 1, 1)]
    assert len(rows) == 1
    assert all(len(value["stored_state"]) == 1 for _, value in results)


def test_reconciled_missing_action_drives_distinct_final_page(monkeypatch):
    monkeypatch.setattr(
        design, "_generate_concern_additional_record_total",
        lambda *_args, **_kwargs: 1,
    )
    monkeypatch.setattr(
        design, "_reconcile_duplicate_concern_continuation",
        lambda *_args, **_kwargs: {
            "source_quote": "source-owned action",
            "missing_action": "second independently required action",
        },
    )
    attempts = []
    def generate(_router, _prompt, *, page, section_context, record_counts, **_kwargs):
        concern = page.concerns[0]
        fields = page.concerns.field_projection[concern]
        if not (section_context or {}).get("accepted_prior_total"):
            token = "first"
        elif (section_context or {}).get("uncovered_source_action"):
            token = "second"
            assert section_context["uncovered_source_action"]["missing_action"] == (
                "second independently required action"
            )
        else:
            token = "first"
        attempts.append(token)
        return {concern: [
            {field: f"{field}_{token}" for field in fields}
            for _ in range(record_counts[concern])
        ]}

    monkeypatch.setattr(design, "_generate_authored_chunk", generate)
    targeted_calls = []
    def targeted(_router, _prompt, *, page, section_context, record_counts, **_kw):
        targeted_calls.append(section_context["uncovered_source_action"]["missing_action"])
        concern = page.concerns[0]
        return {concern: [
            {field: f"{field}_second" for field in page.concerns.field_projection[concern]}
            for _ in range(record_counts[concern])
        ]}
    monkeypatch.setattr(design, "_generate_source_gap_targeted_page", targeted)
    request = _request("persistence", "stored_state", initial=1)
    pages = [
        (i, chunk)
        for i, chunk in enumerate(request.chunks, 1)
        if chunk[0] == "stored_state"
    ]
    rows, _results = design._generate_concern_pages(
        request, "stored_state", pages,
    )
    assert len(rows) == 2
    assert targeted_calls == ["second independently required action"]


def test_semantic_coverage_review_rejects_unquoted_missing_action(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_args, **_kwargs: {
            "gap_status": "missing_current_concern",
            "source_quote": "not from the user request",
            "missing_action": "invented requirement",
        },
    )
    assert design._reconcile_duplicate_concern_continuation(
        object(),
        "user asks for an unrelated original feature",
        section="persistence",
        concern="stored_state",
        accepted=[{"key": "existing"}],
        rejected=[{"key": "existing"}],
        remaining=1,
    ) is None


def test_required_state_actions_cannot_be_truncated_by_coverage_guess(monkeypatch):
    from dataclasses import replace

    _simulate_transport(monkeypatch, 1, repeat=True)
    monkeypatch.setattr(
        design, "_reconcile_duplicate_concern_continuation",
        lambda *_args, **_kwargs: None,
    )
    request = replace(
        _request("state_model", "updates", initial=1),
        minimum_action_count=2,
    )
    pages = [
        (i, chunk)
        for i, chunk in enumerate(request.chunks, 1)
        if chunk[0] == "updates"
    ]
    with pytest.raises(ValueError, match="CONTINUATION_NO_PROGRESS"):
        design._generate_concern_pages(
            request, "updates", pages,
        )


def test_reconciled_total_survives_checkpoint_resume(monkeypatch):
    from copy import deepcopy
    from dataclasses import replace
    import json

    class Checkpoint:
        def __init__(self):
            self.values = {}
        def _key(self, feature, stage, inputs):
            return feature["requirement_id"], stage, json.dumps(inputs, sort_keys=True, default=str)
        def load_request_design_stage(self, feature, shared, stage, inputs):
            return deepcopy(self.values.get(self._key(feature, stage, inputs)))
        def save_request_design_stage(self, feature, shared, stage, inputs, value):
            self.values[self._key(feature, stage, inputs)] = deepcopy(value)

    performed, counts = _simulate_transport(monkeypatch, 1, repeat=True)
    monkeypatch.setattr(
        design, "_reconcile_duplicate_concern_continuation",
        lambda *_args, **_kwargs: None,
    )
    checkpoint = Checkpoint()
    request = replace(
        _request("persistence", "stored_state", initial=1),
        checkpoint=checkpoint,
        feature={"requirement_id": "arbitrary_feature"},
    )
    first = design._author_section(request, allow_parallel=False)
    assert len(first["specification"]["stored_state"]) == 1
    assert counts == [1]
    assert any(
        "additional-total" in key[1] and value == 0
        for key, value in checkpoint.values.items()
    )
    def fail(*_args, **_kwargs):
        raise AssertionError("an accepted reconciled concern must resume from cache")
    monkeypatch.setattr(design, "_generate_authored_chunk", fail)
    monkeypatch.setattr(design, "_reconcile_duplicate_concern_continuation", fail)
    monkeypatch.setattr(design, "_generate_concern_additional_record_total", fail)
    resumed = design._author_section(request, allow_parallel=False)
    assert resumed == first


def test_reconciled_source_gap_authors_new_entry_event_even_if_standard_model_repeats(monkeypatch):
    """Regression for a small model stuck on an unrelated menu-open trigger."""
    from minecraft_mod_ai.worksheet_atomic_chunker import worksheet_chunk_schema
    from minecraft_mod_ai import fixed_template_generation

    monkeypatch.setattr(
        design, "_generate_concern_additional_record_total",
        lambda *_a, **_kw: 1,
    )
    monkeypatch.setattr(
        design, "_reconcile_duplicate_concern_continuation",
        lambda *_a, **_kw: {
            "source_quote": "season changes",
            "missing_action": "When the season changes, update the available crops.",
        },
    )
    seen = []
    def repeating_generation(_router, _prompt, *, page, record_counts, **_kw):
        fields = page.concerns.field_projection["entry_conditions"]
        return {"entry_conditions": [
            {f: ("player opens farm menu" if f == "trigger" else "farm")
             for f in fields}
            for _ in range(record_counts["entry_conditions"])
        ]}
    def author_targeted(_router, _role, messages, *, response_schema, **_kw):
        body = messages[-1]["content"]
        seen.append(body)
        assert "When the season changes" in body
        assert "player opens farm menu" in body
        return {"entry_conditions": [{
            "trigger": "server season transition updates farmable crop eligibility",
            "owner": "farm",
        }]}
    monkeypatch.setattr(design, "_generate_authored_chunk", repeating_generation)
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        author_targeted,
    )
    request = _request("behavior_contract", "entry_conditions", initial=1)
    indexed = [
        (index, page) for index, page in enumerate(request.chunks, 1)
        if page[0] == "entry_conditions"
    ]
    rows, results = design._generate_concern_pages(
        request, "entry_conditions", indexed,
    )
    assert len(rows) == 2
    assert rows[1]["trigger"].startswith("server season transition")
    assert seen and all(len(value["entry_conditions"]) == 2 for _, value in results)


def test_targeted_source_gap_cannot_canonize_prior_repeated_rows(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation

    monkeypatch.setattr(
        design, "_generate_concern_additional_record_total",
        lambda *_a, **_kw: 1,
    )
    monkeypatch.setattr(
        design, "_reconcile_duplicate_concern_continuation",
        lambda *_a, **_kw: {
            "source_quote": "another behavior",
            "missing_action": "a distinct gameplay transition",
        },
    )
    def repeat(_router, _prompt, *, page, record_counts, **_kw):
        return {"entry_conditions": [{
            "trigger": "same",
            "owner": "authority",
        }]}
    monkeypatch.setattr(design, "_generate_authored_chunk", repeat)
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_a, **_kw: {"entry_conditions": [{
            "trigger": "same",
            "owner": "authority",
        }]},
    )
    request = _request("behavior_contract", "entry_conditions", initial=1)
    indexed = [
        (index, page) for index, page in enumerate(request.chunks, 1)
        if page[0] == "entry_conditions"
    ]
    with pytest.raises(ValueError, match="CONTINUATION_NO_PROGRESS"):
        design._generate_concern_pages(
            request, "entry_conditions", indexed,
        )


def test_initial_three_identical_full_rows_are_not_a_hard_planner_failure(monkeypatch):
    """The logged integration target-binding triple is one row, not three APIs."""
    monkeypatch.setattr(
        design, "_generate_concern_additional_record_total",
        lambda *_args, **_kwargs: 0,
    )
    def generate(_router, _prompt, *, page, record_counts, **_kwargs):
        concern = page.concerns[0]
        fields = page.concerns.field_projection[concern]
        return {concern: [
            {name: "request_same" for name in fields}
            for _ in range(record_counts[concern])
        ]}
    monkeypatch.setattr(design, "_generate_authored_chunk", generate)
    request = _request("integration", "target_bindings", initial=3)
    pages = [
        (i, chunk) for i, chunk in enumerate(request.chunks, 1)
        if chunk[0] == "target_bindings"
    ]
    rows, result_pages = design._generate_concern_pages(
        request, "target_bindings", pages,
    )
    assert len(rows) == 1
    assert all(len(value["target_bindings"]) == 1 for _, value in result_pages)


def test_rows_with_same_requirement_and_evidence_but_distinct_symbols_are_preserved(monkeypatch):
    """Shared provenance cannot be used as a row-identity shortcut."""
    monkeypatch.setattr(
        design, "_generate_concern_additional_record_total",
        lambda *_args, **_kwargs: 0,
    )
    def generate(_router, _prompt, *, page, record_counts, **_kwargs):
        concern = page.concerns[0]
        fields = page.concerns.field_projection[concern]
        return {concern: [
            {name: (
                "symbol_A" if name == "verified_symbol" and i == 0 else
                "symbol_B" if name == "verified_symbol" else
                "shared_source_id"
            ) for name in fields}
            for i in range(record_counts[concern])
        ]}
    monkeypatch.setattr(design, "_generate_authored_chunk", generate)
    request = _request("integration", "target_bindings", initial=2)
    pages = [
        (i, chunk) for i, chunk in enumerate(request.chunks, 1)
        if chunk[0] == "target_bindings"
    ]
    rows, result_pages = design._generate_concern_pages(
        request, "target_bindings", pages,
    )
    assert len(rows) == 2
    assert {row["verified_symbol"] for row in rows} == {"symbol_A", "symbol_B"}
    assert all(len(value["target_bindings"]) == 2 for _, value in result_pages)


@pytest.mark.parametrize("concern", (
    "entry_conditions", "outputs", "success_postconditions",
))
def test_cross_concern_gap_never_creates_extra_record_in_current_concern(
    monkeypatch, concern,
):
    """Incomplete gameplay outcome is not evidence of another activation row."""
    from minecraft_mod_ai import fixed_template_generation
    calls = []
    def classify(_router, _role, messages, *, response_schema, **_kwargs):
        calls.append(messages[-1]["content"])
        assert "concern_record_fields" in calls[-1]
        assert "original_user_source" in calls[-1]
        return {
            "gap_status": "missing_other_concern",
            "source_quote": "", "missing_action": "",
        }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", classify,
    )
    assert design._reconcile_duplicate_concern_continuation(
        object(), "generated description: implement several independent features",
        section="behavior_contract", concern=concern,
        accepted=[{"trigger": "event-A", "owner": "component"}],
        rejected=[{"trigger": "event-A", "owner": "component"}],
        remaining=12,
        original_source_text="Original user requirement with other results.",
    ) is None
    assert calls


def test_reconciler_never_uses_generated_feature_description_as_source_proof(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    original = "The user requested a general operation on the runtime."
    generated = "Add another copy of every event with invented extra effects."
    def answer(_router, _role, messages, *, response_schema, **_kwargs):
        import json
        request = json.loads(messages[-1]["content"])
        assert request["original_user_source"] == original
        assert "active_feature_context" not in request
        assert generated not in request["original_user_source"]
        return {
            "gap_status": "missing_current_concern",
            "source_quote": generated,
            "missing_action": "duplicate model-authored statement",
        }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", answer,
    )
    assert design._reconcile_duplicate_concern_continuation(
        object(), generated,
        section="behavior_contract", concern="entry_conditions",
        accepted=[{"trigger": "event-A", "owner": "component"}],
        rejected=[{"trigger": "event-A", "owner": "component"}],
        remaining=1, original_source_text=original,
    ) is None


def test_reconciler_accepts_only_verbatim_missing_current_concern_proof(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    source = "Call event A, then separately call event B for a different action."
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_a, **_kw: {
            "gap_status": "missing_current_concern",
            "source_quote": "separately call event B",
            "missing_action": "A second trigger for event B",
        },
    )
    assert design._reconcile_duplicate_concern_continuation(
        object(), "model feature summary",
        section="behavior_contract", concern="entry_conditions",
        accepted=[{"trigger": "event-A", "owner": "component"}],
        rejected=[{"trigger": "event-A", "owner": "component"}],
        remaining=1,
        original_source_text=source,
    ) == {
        "source_quote": "separately call event B",
        "missing_action": "A second trigger for event B",
    }


def test_contradictory_covered_concern_cannot_assert_new_required_record(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_a, **_kw: {
            "gap_status": "covered",
            "source_quote": "missing user event",
            "missing_action": "additional event",
        },
    )
    assert design._reconcile_duplicate_concern_continuation(
        object(), "missing user event",
        section="behavior_contract", concern="entry_conditions",
        accepted=[{"trigger": "event-A", "owner": "component"}],
        rejected=[{"trigger": "event-A", "owner": "component"}],
        remaining=1,
    ) is None


def test_duplicate_estimated_count_ends_on_out_of_concern_source_gap(monkeypatch):
    """The model's extra count cannot override a concern-specific completion."""
    _simulate_transport(monkeypatch, 1, repeat=True)
    from minecraft_mod_ai import fixed_template_generation
    audits = []
    def review(_router, _role, messages, *, response_schema, **_kwargs):
        audits.append(messages[-1]["content"])
        return {
            "gap_status": "missing_other_concern",
            "source_quote": "",
            "missing_action": "",
        }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", review,
    )
    request = _request("behavior_contract", "entry_conditions", initial=1)
    pages = [(i, chunk) for i, chunk in enumerate(request.chunks, 1)
             if chunk[0] == "entry_conditions"]
    rows, values = design._generate_concern_pages(
        request, "entry_conditions", pages,
    )
    assert len(rows) == 1
    assert all(len(value["entry_conditions"]) == 1 for _, value in values)
    assert len(audits) == 1


@pytest.mark.parametrize("section,concern", (
    ("behavior_contract", "entry_conditions"),
    ("behavior_contract", "success_postconditions"),
    ("integration", "responsibilities"),
    ("persistence", "stored_state"),
    ("verification", "success_cases"),
))
def test_frozen_continuation_count_sees_canonical_current_concern_only(
    monkeypatch, section, concern,
):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.task_template_catalog import load_record_template
    import json

    captured = []
    def count(_router, _role, messages, *, response_schema, **_kwargs):
        request = json.loads(messages[-1]["content"])
        captured.append(request)
        assert request["concern"] == concern
        assert request["concern_fields"] == DETAIL_RECORDS[section][concern].split()
        contract = load_record_template(f"feature/{section}/{concern}")
        assert request["concern_contract"]["task"] == contract["task"]
        assert request["concern_contract"]["rules"] == contract["rules"]
        return {"additional_records": "0"}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", count,
    )
    assert design._generate_concern_additional_record_total(
        object(), "Any distinct original request",
        section=section, concern=concern, completed={},
        first_rows=[{"host_field": "already authored"}],
    ) == 0
    assert len(captured) == 1


def test_reconciler_accepts_quote_whitespace_changes_but_no_added_words(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    answer = {
        "gap_status": "missing_current_concern",
        "source_quote": "operation A then operation B",
        "missing_action": "Separate activation B",
    }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_a, **_kw: answer,
    )
    params = dict(
        section="behavior_contract", concern="entry_conditions",
        accepted=[{"trigger": "A", "owner": "runtime"}],
        rejected=[{"trigger": "A", "owner": "runtime"}],
        remaining=1,
        original_source_text="operation A\nthen operation B",
    )
    assert design._reconcile_duplicate_concern_continuation(
        object(), "irrelevant model paraphrase", **params,
    ) == {
        "source_quote": answer["source_quote"],
        "missing_action": answer["missing_action"],
    }
    assert design._reconcile_duplicate_concern_continuation(
        object(), "irrelevant model paraphrase",
        **{**params, "original_source_text": "operation A then operation C"},
    ) is None


def test_logged_korean_source_english_feature_paraphrase_is_not_new_timing_work(monkeypatch):
    """Actual 47 log: English self-quotation cannot create another timing row."""
    from minecraft_mod_ai import fixed_template_generation
    source = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
    poisoned_summary = (
        "Add a cooking system where harvested seasonal crops "
        "can be cooked into finished dishes."
    )
    audit_payloads = []
    def llm(_router, _role, messages, *, response_schema, **_kw):
        import json
        evidence = json.loads(messages[-1]["content"])
        audit_payloads.append(evidence)
        return {
            "gap_status": "missing_current_concern",
            "source_quote": poisoned_summary,
            "missing_action": "Produce a cooked result after an already accepted timing row.",
        }
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", llm)
    outcome = design._reconcile_duplicate_concern_continuation(
        object(), poisoned_summary,
        section="behavior_contract", concern="ordering_and_timing",
        accepted=[{
            "event": "event-once", "order": "after input", "frequency": "once",
            "cooldown": None,
        }],
        rejected=[{
            "event": "event-once", "order": "after input", "frequency": "once",
            "cooldown": None,
        }],
        remaining=1,
        original_source_text=source,
    )
    assert outcome is None
    assert len(audit_payloads) == 1
    assert audit_payloads[0]["original_user_source"] == source
    assert "active_feature_context" not in audit_payloads[0]
    assert "rejected_repetition" not in audit_payloads[0]
    assert "unfilled_estimated_slots" not in audit_payloads[0]


def test_korean_original_source_used_for_extra_count_instead_of_english_summary(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    import json
    original = "사용자가 여러 개의 서로 다른 기능을 요구합니다."
    paraphrase = "Generated model summary inventing an additional operation."
    captured = []
    def count(_router, _role, messages, *, response_schema, **_kw):
        data = json.loads(messages[-1]["content"])
        captured.append(data)
        return {"additional_records": "0"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", count)
    assert design._generate_concern_additional_record_total(
        object(), paraphrase,
        section="behavior_contract", concern="ordering_and_timing",
        completed={},
        first_rows=[{
            "event": "A", "order": "after prerequisite",
            "frequency": "once", "cooldown": None,
        }],
        original_source_text=original,
    ) == 0
    assert captured[0]["source_request"] == original
    assert paraphrase not in str(captured[0])


def test_unproven_count_does_not_claim_additional_work_or_discard_host_minimum(
    monkeypatch,
):
    from dataclasses import replace
    from minecraft_mod_ai import fixed_template_generation
    _simulate_transport(monkeypatch, 1, repeat=True)
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_a, **_kw: {
            "gap_status": "missing_current_concern",
            "source_quote": "model-authored English statement",
            "missing_action": "invented downstream output",
        },
    )
    base = _request("behavior_contract", "ordering_and_timing", initial=1)
    pages = [(i, chunk) for i, chunk in enumerate(base.chunks, 1)
             if chunk[0] == "ordering_and_timing"]
    selected = replace(
        base, feature={
            "requirement_id": "req-from-other-genre",
            "source_span": {"text": "사용자 원문 기능 요구"},
        },
    )
    rows, result_pages = design._generate_concern_pages(
        selected, "ordering_and_timing", pages,
    )
    assert len(rows) == 1
    assert all(len(value["ordering_and_timing"]) == 1 for _, value in result_pages)

    strict = replace(
        _request("state_model", "updates", initial=1),
        minimum_action_count=2,
        feature={
            "requirement_id": "req-with-two-state-effects",
            "source_span": {"text": "두 개의 독립적인 상태 효과"},
        },
    )
    strict_pages = [(i, chunk) for i, chunk in enumerate(strict.chunks, 1)
                    if chunk[0] == "updates"]
    with pytest.raises(ValueError, match="CONTINUATION_NO_PROGRESS"):
        design._generate_concern_pages(
            strict, "updates", strict_pages,
        )


@pytest.mark.parametrize("feature,expected", [
    ({"source_span": {"text": "  사용자가 작성한 원문  "}}, "사용자가 작성한 원문"),
    ({"source_span": {"text": "Multiple, unrelated source requirements."}},
     "Multiple, unrelated source requirements."),
    ({"source_span": {"text": " \n "}, "statement": "invented model feature"}, None),
    ({"source_span": {"text": 12}, "statement": "invented model feature"}, None),
    ({"source_span": "invented text", "statement": "invented model feature"}, None),
    ({"statement": "model-authored English summary"}, None),
    (None, None),
])
def test_host_original_source_accessor_never_treats_summary_as_source(
    feature, expected,
):
    assert design._feature_original_source_text(feature) == expected


@pytest.mark.parametrize("section,concern", [
    ("behavior_contract", "ordering_and_timing"),
    ("behavior_contract", "entry_conditions"),
    ("algorithm", "steps"),
    ("persistence", "stored_state"),
    ("verification", "success_cases"),
])
def test_multiple_canonical_concerns_reject_foreign_source_quote_without_stopping(
    monkeypatch, section, concern,
):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    generated = "This sentence was generated by a model, not typed by the user."
    original = "사용자가 직접 작성한 원문 요구사항"
    recorded = []
    def model(_router, _role, messages, *, response_schema, **_kw):
        import json
        payload = json.loads(messages[-1]["content"])
        recorded.append(payload)
        return {
            "gap_status": "missing_current_concern",
            "source_quote": generated,
            "missing_action": "Invented detail outside original user wording",
        }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    assert design._reconcile_duplicate_concern_continuation(
        object(), generated,
        section=section, concern=concern,
        accepted=[{name: "value" for name in DETAIL_RECORDS[section][concern].split()}],
        rejected=[{name: "value" for name in DETAIL_RECORDS[section][concern].split()}],
        remaining=1,
        original_source_text=original,
    ) is None
    assert len(recorded) == 1
    assert set(recorded[0]) == {
        "original_user_source", "section", "concern", "concern_record_fields",
        "concern_task", "concern_rules", "accepted_records",
    }
    assert recorded[0]["original_user_source"] == original
