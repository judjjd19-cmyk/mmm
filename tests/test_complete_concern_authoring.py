"""Generic complete-concern producer integration, not a prompt-specific fixture."""
from __future__ import annotations

import json

import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns
from minecraft_mod_ai.worksheet_concern_batch_author import (
    full_concern_transport_schema, try_author_full_concern_rows,
)


class FullRowRouter:
    def __init__(self):
        self.calls = 0
        self.sources = []

    def generate_text(self, role, messages, **kwargs):
        self.calls += 1
        assert role == "planner"
        self.sources.append(messages[-1]["content"])
        schema = kwargs["response_schema"]
        name = next(iter(schema["properties"]))
        rows = schema["properties"][name]
        count = rows["minItems"]
        fields = rows["items"]["properties"]
        assert rows["maxItems"] == count
        # This test models exactly one successful bounded model completion
        # and checks the host's real page reconstruction.
        return json.dumps({name: [
            {key: f"{key}_row_{self.calls}_{i}" for key in fields}
            for i in range(count)
        ]})


def _request(router, section, concern, count=1):
    all_counts = {key: 0 for key in DETAIL_RECORDS[section]}
    all_counts[concern] = count
    chunks = pack_section_concerns(section, record_counts=all_counts)
    return design._PlannerSectionRequest(
        router=router, prompt="Implement all source-owned work from the user",
        section=section, completed={}, media_paths=(), chunks=chunks,
        slots=1, record_counts=all_counts,
    )


@pytest.mark.parametrize("section,concern", [
    ("verification", "invariant_cases"),
    ("behavior_contract", "outputs"),
    ("algorithm", "edge_cases"),
])
def test_full_row_author_replaces_all_columns_without_discarding_any(section, concern):
    router = FullRowRouter()
    request = _request(router, section, concern)
    pages = [(i, chunk) for i, chunk in enumerate(request.chunks, 1)
             if chunk[0] == concern]
    if len(pages) < 2:
        pytest.skip("This concern is one atomic page in this schema revision")
    schema = full_concern_transport_schema(
        section, concern, pages, record_count=1)
    assert schema is not None
    fields = DETAIL_RECORDS[section][concern].split()
    assert list(schema["properties"][concern]["items"]["properties"]) == fields
    rows, projections = design._generate_concern_pages(
        request, concern, pages, initial_only=True)
    assert len(rows) == 1
    assert len(projections) == len(pages)
    assert router.calls == 1
    assert set(rows[0]) == set(fields)
    assert all(len(value[concern]) == 1 for _, value in projections)
    assert "Implement all source-owned work" in router.sources[0]


def test_full_row_author_preserves_unbounded_continuation_and_source_ledger():
    router = FullRowRouter()
    request = _request(router, "verification", "invariant_cases", 2)
    pages = [(i, page) for i, page in enumerate(request.chunks, 1)
             if page[0] == "invariant_cases"]
    initial, initial_results = design._generate_concern_pages(
        request, "invariant_cases", pages, initial_only=True)
    assert len(initial) == 2
    final, projected = design._generate_concern_pages(
        request, "invariant_cases", pages,
        initial_override=(initial, initial_results),
        additional_total_override=3)
    # The continuation planner may subdivide larger source row batches to
    # stay within the existing decoder limit. Count inference, not assumed
    # batching; no source row may be discarded.
    assert router.calls < len(pages) * 4
    assert len(final) == 5
    fields = DETAIL_RECORDS["verification"]["invariant_cases"].split()
    assert all(set(row) == set(fields) for row in final)
    assert all(len(page["invariant_cases"]) == 5 for _, page in projected)


def test_context_pressure_reuses_original_lossless_field_page_path(monkeypatch):
    from minecraft_mod_ai.llama_finish_reason_contract import (
        CONTEXT_PRESSURE, LlamaCompletionBoundaryError,
    )
    class ContextBoundRouter:
        def __init__(self): self.calls = 0
        def generate_text(self, *args, **kwargs):
            self.calls += 1
            raise LlamaCompletionBoundaryError(
                "out of model context", kind=CONTEXT_PRESSURE)
    router = ContextBoundRouter()
    request = _request(router, "verification", "invariant_cases")
    pages = [(i, page) for i, page in enumerate(request.chunks, 1)
             if page[0] == "invariant_cases"]
    projected_calls = []
    def existing_field_path(_router, _prompt, *, page, record_counts, **_kwargs):
        fields = page.concerns.field_projection["invariant_cases"]
        projected_calls.append(fields)
        return {"invariant_cases": [{key: key + "_complete" for key in fields}]}
    monkeypatch.setattr(design, "_generate_authored_chunk", existing_field_path)
    rows, projected = design._generate_concern_pages(
        request, "invariant_cases", pages, initial_only=True)
    assert router.calls == 1
    assert len(projected_calls) == len(pages)
    assert len(rows) == 1
    assert set(rows[0]) == set(
        DETAIL_RECORDS["verification"]["invariant_cases"].split())
    assert len(projected) == len(pages)


def test_unverified_or_missing_full_row_is_never_accepted():
    from minecraft_mod_ai.worksheet_concern_batch_author import (
        try_author_full_concern_rows,
    )
    class BadRouter:
        def generate_text(self, role, messages, **kwargs):
            schema = kwargs["response_schema"]
            name = next(iter(schema["properties"]))
            fields = list(schema["properties"][name]["items"]["properties"])
            return json.dumps({name: [{
                key: "TODO" for key in fields[:-1]
            }]})
    router = BadRouter()
    request = _request(router, "verification", "invariant_cases")
    pages = [(i, page) for i, page in enumerate(request.chunks, 1)
             if page[0] == "invariant_cases"]
    # No case may convert a malformed model response into an accepted
    # complete-row checkpoint. The caller must run the original field pages.
    assert try_author_full_concern_rows(
        request, "invariant_cases", pages, record_count=1) is None



def test_invalid_wide_response_is_recovered_by_every_real_narrow_page():
    class FallbackRouter:
        def __init__(self): self.calls = 0
        def generate_text(self, role, messages, **kwargs):
            self.calls += 1
            schema = kwargs["response_schema"]
            name = next(iter(schema["properties"]))
            fields = list(schema["properties"][name]["items"]["properties"])
            if self.calls <= 2:
                # Neither the incomplete wide result nor its one scoped
                # correction is an acceptable ledger entry. Only then
                # should the existing narrow-page fallback run.
                return json.dumps({name: [{fields[0]: "partial"}]})
            return json.dumps({name: [
                {field: field + "_complete" for field in fields}
            ]})
    router = FallbackRouter()
    request = _request(router, "verification", "invariant_cases")
    pages = [(i, page) for i, page in enumerate(request.chunks, 1)
             if page[0] == "invariant_cases"]
    rows, projections = design._generate_concern_pages(
        request, "invariant_cases", pages, initial_only=True)
    assert router.calls == len(pages) + 2
    assert len(rows) == 1
    assert set(rows[0]) == set(
        DETAIL_RECORDS["verification"]["invariant_cases"].split())
    assert all(len(row["invariant_cases"]) == 1 for _, row in projections)

def test_model_text_ceiling_cannot_publish_an_unfinished_original_instruction():
    """Exercise the real full-row author, canonical projections and source tail."""
    class LongSourceRouter:
        def __init__(self):
            self.calls = []

        def generate_text(self, role, messages, **kwargs):
            assert role == "planner"
            schema = kwargs["response_schema"]
            self.calls.append(schema)
            if set(schema["properties"]) == {
                "basis", "subject", "relation", "object",
            }:
                # A 512-character prose regeneration is no longer legal.
                # An incomplete typed outcome must fail the original batch.
                assert schema["properties"]["object"]["maxLength"] < 200
                return json.dumps({
                    "basis": "original_user_source",
                    "subject": "The server",
                    "relation": "commits",
                    "object": "A" * schema["properties"]["object"]["maxLength"],
                })
            assert "invariant_cases" in schema["properties"]
            field_schema = schema["properties"]["invariant_cases"]["items"]["properties"]
            # Degenerate output must still fail even with no text cap.
            if "given" in field_schema:
                assert "maxLength" not in field_schema["given"]
            return json.dumps({"invariant_cases": [{
                field: "A" * 160 if field == "given" else
                field + " is implemented."
                for field in field_schema
            }]})

    router = LongSourceRouter()
    request = _request(router, "verification", "invariant_cases", 1)
    pages = [(i, page) for i, page in enumerate(request.chunks, 1)
             if page[0] == "invariant_cases"]
    # Full-row schema fit alone cannot authorize an invented gameplay
    # effect in the suffix. The complete concern remains unresolved.
    with pytest.raises(
        ValueError, match="AUTHORED_STRUCTURED_PAGE_UNAUTHORED",
    ):
        design._generate_concern_pages(
            request, "invariant_cases", pages, initial_only=True)
    # The malformed all-'A' output is rejected before the atomic author
    # interprets it as meaningful prose. The bounded field author also refuses
    # it; no partial batch becomes accepted progress.
    assert len(router.calls) >= 2



def test_actual_authored_page_model_receives_adaptive_full_prose_schema():
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    class Router:
        def __init__(self):
            self.schemas = []
        def generate_text(self, role, messages, **kwargs):
            assert role == "planner"
            schema = kwargs["response_schema"]
            self.schemas.append(schema)
            record = schema["properties"]["entry_conditions"]
            columns = record["items"]["properties"]
            assert "maxLength" not in columns["trigger"]
            assert "maxLength" not in columns["owner"]
            return json.dumps({"entry_conditions": [{
                "trigger": "The player starts a permitted inventory operation",
                "owner": "The authoritative game server",
            }]})
    router = Router()
    projection = WorksheetConcernChunk(
        ("entry_conditions",), {"entry_conditions": ("trigger", "owner")},
    )
    page = design._PlannerPageRequest(
        section="behavior_contract", chunk_index=1, chunk_count=1,
        concerns=projection, completed={}, media_paths=(),
    )
    result = design._generate_authored_chunk(
        router, "A generic inventory interaction with server authority",
        page=page, record_counts={"entry_conditions": 1},
    )
    assert len(router.schemas) == 1
    assert result["entry_conditions"][0]["owner"] == "The authoritative game server"



def test_accepted_replayed_canonical_batch_is_not_reclassified_as_transport_cut(
    monkeypatch,
):
    from minecraft_mod_ai import worksheet_semantic_completion

    router = FullRowRouter()
    request = _request(router, "algorithm", "atomic_mutations", count=1)
    concern = "atomic_mutations"
    pages = [
        (i, chunk) for i, chunk in enumerate(request.chunks, 1)
        if chunk[0] == concern
    ]
    fields = DETAIL_RECORDS["algorithm"][concern].split()
    row = {field: "Valid "+field+"." for field in fields}
    # This is a canonical accepted field, not a 160-character decoder
    # response. Without replay provenance an unrelated repair would fire.
    row["commit"] = "Z" * 160
    results = [
        (index, {concern: [{
            key: row[key]
            for key in projection.field_projection[concern]
        }]})
        for index, projection in pages
    ]
    def refuse(*args, **kwargs):
        raise AssertionError("A verified checkpoint must never regenerate prose")
    monkeypatch.setattr(
        worksheet_semantic_completion, "complete_saturated_concern_rows", refuse,
    )
    authored, projected = design._generate_concern_pages(
        request, concern, pages,
        initial_only=True, initial_override=([row], results),
    )
    assert authored == [row]
    assert projected == results
    assert router.calls == 0



@pytest.mark.parametrize("leak", [
    "},{",
    "]}]}` — I need to fill these with concrete values.</think>{",
    "<|im_start|>assistant",
    "Please finish a valid design</think>",
])
def test_semantic_protocol_fragments_are_not_accepted_as_canonical_prose(leak):
    from minecraft_mod_ai.worksheet_atomic_chunker import (
        WorksheetConcernChunk, worksheet_chunk_schema,
    )

    concern = "initialization_order"
    page = WorksheetConcernChunk(
        (concern,), {concern: ("order",)},
    )
    schema = worksheet_chunk_schema(
        "integration", page, record_counts={concern: 1},
    )
    assert design._unresolved_authored_page(
        {concern: [{"order": leak}]}, schema, section="integration",
    ) == (f"{concern}[0].order: model protocol contamination",)
    assert not design._is_model_protocol_contamination(
        'Accept a JSON payload {"season": "spring"} from the client.'
    )
    assert not design._is_model_protocol_contamination(
        "season_id and crop_registry are both required"
    )
    assert not design._is_model_protocol_contamination("{}")
    assert not design._is_model_protocol_contamination("[]")
    assert design._is_model_protocol_contamination("},{")
    assert design._is_model_protocol_contamination("]}]}")


def test_protocol_contaminated_multirow_page_is_reauthored_before_acceptance():
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk

    class Router:
        def __init__(self):
            self.calls = 0
        def generate_text(self, role, messages, **kwargs):
            self.calls += 1
            assert role == "planner"
            properties = kwargs["response_schema"]["properties"]
            assert set(properties) == {"initialization_order"}
            if self.calls == 1:
                values = [
                    "},{",
                    "]}]}` — I need to fill these with concrete values.</think>{",
                    "},{",
                ]
            else:
                values = [
                    "Initialize the authoritative game state.",
                    "Construct the season-dependent registry.",
                    "Enable the gameplay entry point after initialization.",
                ]
            return json.dumps({"initialization_order": [
                {"order": item} for item in values
            ]})

    concern = "initialization_order"
    page = design._PlannerPageRequest(
        section="integration", chunk_index=1, chunk_count=1,
        concerns=WorksheetConcernChunk(
            (concern,), {concern: ("order",)},
        ),
        completed={}, media_paths=(),
    )
    router = Router()
    extra_calls = []
    result = design._generate_authored_chunk(
        router, "Implement a generic seasonal gameplay feature",
        page=page, record_counts={concern: 3},
        on_additional_call=lambda: extra_calls.append(True),
    )
    assert router.calls == 2
    assert len(extra_calls) == 1
    assert len(result[concern]) == 3
    assert all("think" not in row["order"] and "},{" not in row["order"]
               for row in result[concern])


def test_protocol_contaminated_canonical_checkpoint_is_rejected_on_replay():
    from dataclasses import replace
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    concern = "initialization_order"
    page = WorksheetConcernChunk(
        (concern,), {concern: ("order",)},
    )
    accepted = [{concern: [{"order": "},{"} for _ in range(3)]}]
    class Checkpoint:
        def load_request_design_stage(self, *_args, **_kwargs):
            return [{"index": 5, "value": accepted[0]}]
    req = replace(
        _request(FullRowRouter(), "integration", concern, count=3),
        checkpoint=Checkpoint(),
        feature={"source_span": {"text": "Create a seasonal mod."}},
    )
    loaded = design._load_accepted_concern_batch(
        req, concern, [(5, page)],
        stage="integration::initialization_order::batch:0",
        inputs={"content_sha": "example"},
        expected_count=3,
    )
    assert loaded is None



def test_atomic_mutations_first_pass_is_typed_before_any_textual_storage():
    """The 35th production trace must not be possible in the full-row decoder."""
    from minecraft_mod_ai.worksheet_concern_batch_author import (
        full_concern_transport_schema, try_author_full_concern_rows,
    )
    from jsonschema import Draft202012Validator

    class TypedOperationRouter:
        def __init__(self):
            self.calls = 0

        def generate_text(self, role, messages, **kwargs):
            self.calls += 1
            schema = kwargs["response_schema"]
            payload = schema["properties"]["atomic_mutations"]["items"]["properties"]
            mutation = payload["mutations"]
            assert "edits" in mutation["properties"]
            assert "change" not in mutation["properties"]["edits"]["items"]["properties"]
            # Formerly accepted under the first-pass string contract, now
            # incompatible even with an otherwise valid JSON response.
            assert not Draft202012Validator(schema).is_valid({
                "atomic_mutations": [{
                    "mutations": (
                        "Define a seasonal crop system in which each season "
                        "unlocks a fixed, "
                    ),
                    "commit": "Commit all related writes together.",
                    "rollback": "Restore prior state after rejection.",
                }]
            })
            return json.dumps({"atomic_mutations": [{
                "mutations": {"basis": "original_user_source", "edits": [
                    {"target": "active_season", "operation": "assign",
                     "operand": "next_season"},
                    {"target": "farmable_crops", "operation": "recompute",
                     "operand": "active_season"},
                ]},
                "commit": "Publish all related writes after validation.",
                "rollback": "Restore the previous state on failure.",
            }]})

    router = TypedOperationRouter()
    request = _request(router, "algorithm", "atomic_mutations", 1)
    pages = [(i, page) for i, page in enumerate(request.chunks, 1)
             if page[0] == "atomic_mutations"]
    assert len(pages) >= 2
    schema = full_concern_transport_schema(
        "algorithm", "atomic_mutations", pages, record_count=1
    )
    assert schema is not None
    projections = try_author_full_concern_rows(
        request, "atomic_mutations", pages, record_count=1
    )
    assert projections is not None
    assert router.calls == 1
    combined = {}
    for _, page in projections:
        combined.update(page["atomic_mutations"][0])
    assert combined["mutations"] == (
        "active_season: assign next_season; "
        "farmable_crops: recompute active_season."
    )
    assert combined["commit"] == "Publish all related writes after validation."
    assert combined["rollback"] == "Restore the previous state on failure."


def test_atomic_mutations_first_pass_rejects_invented_duplicate_writes():
    """Typed data that fails semantic shape may not become a checkpoint."""
    class DuplicateWrites:
        def generate_text(self, *_args, **kwargs):
            return json.dumps({"atomic_mutations": [{
                "mutations": {"basis": "original_user_source", "edits": [
                    {"target": "count", "operation": "increase", "operand": "one"},
                    {"target": "count", "operation": "increase", "operand": "one"},
                ]},
                "commit": "Commit the increment.",
                "rollback": "Restore the original count.",
            }]})
    request = _request(DuplicateWrites(), "algorithm", "atomic_mutations", 1)
    pages = [(i, page) for i, page in enumerate(request.chunks, 1)
             if page[0] == "atomic_mutations"]
    assert try_author_full_concern_rows(
        request, "atomic_mutations", pages, record_count=1
    ) is None



def test_atomic_mutation_narrow_field_fallback_also_requires_typed_writes():
    """An invalid full row may NOT revert to a prose mutation field-page."""
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk

    class NarrowRouter:
        def __init__(self):
            self.schemas = []
        def generate_text(self, _role, _messages, **kwargs):
            schema = kwargs["response_schema"]
            self.schemas.append(schema)
            item = schema["properties"]["atomic_mutations"]["items"]
            props = item["properties"]
            assert list(props) == ["mutations"]
            assert "edits" in props["mutations"]["properties"]
            return json.dumps({"atomic_mutations": [{
                "mutations": {
                    "basis": "original_user_source",
                    "edits": [
                        {"target": "inventory", "operation": "insert",
                         "operand": "item_id"},
                        {"target": "currency", "operation": "decrease",
                         "operand": "price"},
                    ],
                }
            }]})

    router = NarrowRouter()
    page = design._PlannerPageRequest(
        section="algorithm", chunk_index=1, chunk_count=1,
        concerns=WorksheetConcernChunk(
            ("atomic_mutations",),
            {"atomic_mutations": ("mutations",)},
        ),
        completed={}, media_paths=(),
    )
    result = design._generate_authored_chunk(
        router, "Buy an item with currency",
        page=page, record_counts={"atomic_mutations": 1},
    )
    assert result == {"atomic_mutations": [{
        "mutations": "inventory: insert item_id; currency: decrease price."
    }]}
    assert len(router.schemas) == 1


def test_atomic_mutation_narrow_invalid_typed_write_is_fail_closed():
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk

    class InvalidRouter:
        def __init__(self):
            self.calls = 0
        def generate_text(self, _role, _messages, **kwargs):
            self.calls += 1
            return json.dumps({"atomic_mutations": [{
                "mutations": {
                    "basis": "original_user_source",
                    "edits": [
                        {"target": "inventory", "operation": "assign",
                         "operand": ""},
                    ]
                }
            }]})

    router = InvalidRouter()
    page = design._PlannerPageRequest(
        section="algorithm", chunk_index=1, chunk_count=1,
        concerns=WorksheetConcernChunk(
            ("atomic_mutations",),
            {"atomic_mutations": ("mutations",)},
        ),
        completed={}, media_paths=(),
    )
    with pytest.raises(ValueError, match="AUTHORED_TYPED_MUTATION_UNRESOLVED"):
        design._generate_authored_chunk(
            router, "Change inventory",
            page=page, record_counts={"atomic_mutations": 1},
        )
    assert router.calls == 1


def test_fresh_complete_rows_do_not_enter_lexical_completion_gate(monkeypatch):
    from minecraft_mod_ai import worksheet_semantic_completion
    from minecraft_mod_ai import worksheet_concern_batch_author
    router = FullRowRouter()
    request = _request(router, "integration", "responsibilities", count=1)
    concern = "responsibilities"
    pages = [(i, chunk) for i, chunk in enumerate(request.chunks, 1)
             if chunk[0] == concern]
    row = {"caller": "gameController", "callee": "registeredWorker",
           "contract": "Read the configuration and apply as"}
    projections = [(index, {concern: [{key: row[key] for key in
                    page.field_projection[concern]}]}) for index, page in pages]
    monkeypatch.setattr(worksheet_concern_batch_author, "try_author_full_concern_rows",
                        lambda *a, **k: projections)
    def forbidden(*args, **kwargs):
        raise AssertionError("No automatic second semantic authoring pass")
    monkeypatch.setattr(worksheet_semantic_completion,
                        "complete_saturated_concern_rows", forbidden)
    authored, result = design._generate_concern_pages(
        request, concern, pages, initial_only=True)
    assert authored == [row]
    assert result == projections


@pytest.mark.parametrize("outcome", ["recovered", "still_repeating", "backend_unavailable"])
def test_repetition_recovers_only_the_failed_projection(outcome):
    from minecraft_mod_ai.llama_completion_liveness_contract import LlamaDegenerateOutputError
    from minecraft_mod_ai.model_adapters.base import ModelBackendError

    class RepeatingRouter(FullRowRouter):
        def __init__(self):
            super().__init__()
            self.attempts = []

        def generate_text(self, role, messages, **kwargs):
            fields = tuple(kwargs["response_schema"]["properties"]["steps"]["items"]["properties"])
            self.attempts.append(fields)
            if len(self.attempts) == 1 and outcome == "backend_unavailable":
                raise ConnectionError("server unavailable")
            if len(self.attempts) == 1 or (
                "next_step" in fields and (self.attempts.count(fields) == 1 or outcome == "still_repeating")
            ):
                raise ModelBackendError(role="planner", model_id="test",
                    cause=LlamaDegenerateOutputError("periodic output"))
            return super().generate_text(role, messages, **kwargs)

    router = RepeatingRouter()
    request = _request(router, "algorithm", "steps")
    pages = [(i, page) for i, page in enumerate(request.chunks, 1) if page[0] == "steps"]
    def generate():
        return design._generate_concern_pages(request, "steps", pages, initial_only=True)

    if outcome == "backend_unavailable":
        with pytest.raises(ConnectionError):
            generate()
        assert len(router.attempts) == 1
        return
    if outcome == "still_repeating":
        with pytest.raises(ModelBackendError):
            generate()
    else:
        rows, projected = generate()
        assert len(rows) == 1 and set(rows[0]) == set(DETAIL_RECORDS["algorithm"]["steps"].split())
        assert len(projected) == len(pages)
    projections = [tuple(page.field_projection["steps"]) for _, page in pages]
    assert router.attempts == [tuple(DETAIL_RECORDS["algorithm"]["steps"].split()), *projections, projections[-1]]
