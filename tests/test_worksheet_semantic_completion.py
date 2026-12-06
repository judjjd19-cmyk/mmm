"""A bounded model field is not the semantic end of a planner instruction."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk, worksheet_chunk_schema,
)
from minecraft_mod_ai.worksheet_semantic_completion import (
    complete_saturated_concern_rows,
)


@pytest.fixture(autouse=True)
def explicit_bounded_contract_for_legacy_repair_tests(monkeypatch):
    """Exercise the bounded-schema repair branch, not ordinary worksheet generation."""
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
    if "worksheet_chunk_schema" in globals():
        monkeypatch.setitem(globals(), "worksheet_chunk_schema", bounded_chunk)



def _page():
    return WorksheetConcernChunk(
        ("atomic_mutations",), {"atomic_mutations": ("commit",)},
    )


def _request():
    return SimpleNamespace(
        section="algorithm", router=object(), budget=None, media_paths=(),
        prompt="Implement a consistent world interaction with a transaction. Complete the transaction.",
        feature={"source_span": {
            "text": "Implement a consistent world interaction with a transaction. Complete the transaction."}},
    )


def _near_limit_incomplete():
    # A valid bounded transport JSON value can still terminate mid-sentence.
    return ("Check and then commit the correct entity state" + " " * 120)[:160].rstrip() + " while"  # below test normalizes


def test_model_transport_and_canonical_acceptance_are_distinct():
    t = worksheet_chunk_schema(
        "algorithm", _page(), record_counts={"atomic_mutations": 1},
    )
    c = worksheet_chunk_schema(
        "algorithm", _page(), record_counts={"atomic_mutations": 1},
        model_transport=False,
    )
    limited = t["properties"]["atomic_mutations"]["items"]["properties"]["commit"]
    full = c["properties"]["atomic_mutations"]["items"]["properties"]["commit"]
    assert limited["maxLength"] == 160
    assert full["maxLength"] == 512
    long_text = "A" * 160 + " finishing the transactional action."
    row = {"atomic_mutations": [{"commit": long_text}]}
    assert not Draft202012Validator(t).is_valid(row)
    Draft202012Validator(c).validate(row)


def test_unfinished_bound_field_uses_exact_original_bytes_without_llm(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation

    prefix = "A" * 160
    original_user_source = prefix + " completes the transaction."
    def refuse(*args, **kwargs):
        raise AssertionError("Exact original-source restoration needs no model")
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", refuse,
    )
    request = _request()
    request.feature = {"source_span": {"text": original_user_source}}
    pages = [(3, _page())]
    original = [{"commit": prefix}]
    results = [(3, {"atomic_mutations": deepcopy(original)})]
    rows, projected = complete_saturated_concern_rows(
        request, "atomic_mutations", pages, original, results,
    )
    assert rows == [{"commit": original_user_source}]
    assert projected[0][1]["atomic_mutations"] == rows
    assert results[0][1]["atomic_mutations"] == original


def test_finished_and_non_saturated_values_have_zero_extra_model_calls(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation

    def refuse(*args, **kwargs):
        raise AssertionError("do not reauthor a completed or short field")
    monkeypatch.setattr(fixed_template_generation,
                        "generate_fixed_template_value", refuse)
    finished_at_cap = (
        "The server transfers the approved stored items to the selected destination after validation "
        "and records the updated counts for the caller to inspect afterwards."
    )
    assert len(finished_at_cap) == 160
    for prior in ("Committed successfully.", finished_at_cap):
        source = [{"commit": prior}]
        rows, results = complete_saturated_concern_rows(
            _request(), "atomic_mutations", [(0, _page())], source,
            [(0, {"atomic_mutations": deepcopy(source)})],
        )
        assert rows[0]["commit"] == prior
        assert results[0][1]["atomic_mutations"] == source


def test_complete_full_record_prose_at_storage_boundary_keeps_all_effects():
    text = (
        "When an authorized caller submits a valid request, the server reads the reservation "
        "and confirms that the account can still receive the inventory update. It transfers "
        "the reserved items to the selected destination, records the transfer for later "
        "inspection, and releases the reservation after the destination acknowledges it. "
        "The server queues a notification for the caller with the updated inventory summary. "
        "If the transfer does not complete, the server restores the reservation and records "
        "the pending status."
    )
    assert len(text) == 512
    request = _request()
    request.section = "behavior_contract"
    rows = [{"name": "transfer", "side_effect": text}]
    page = WorksheetConcernChunk(("outputs",), {"outputs": ("side_effect",)})
    projections = [(1, {"outputs": [{"side_effect": text}]})]

    assert complete_saturated_concern_rows(
        request, "outputs", [(1, page)], rows, projections, full_row_authored=True,
    ) == (rows, projections)


def test_actor_completion_repairs_role_and_keeps_closed_authority(monkeypatch):
    import json
    from minecraft_mod_ai import fixed_template_generation

    clipped_role = (
        "The player submits the operation from this screen, selects an eligible target, "
        "confirms their desired change, and sends the resulting request to the server when"
    )
    authority = (
        "Player requests the operation. The server retains authority over every state "
        "transition (it validates the existing permissions before committing modifications)."
    )
    assert len(clipped_role) == len(authority) == 160
    request = _request()
    request.section = "behavior_contract"
    request.router = SimpleNamespace(generate_text=lambda *_a, **_k: "")
    row = {"name": "player", "role": clipped_role, "authority": authority}
    page = WorksheetConcernChunk(("actors",), {"actors": ("name", "role", "authority")})
    calls = []

    def author(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        calls.append(evidence["field"])
        assert response_schema["properties"]["basis"]["enum"] == ["name"]
        assert response_schema["properties"]["subject"]["enum"] == ["player"]
        assert evidence["accepted_sibling_candidates"]["authority"] == authority
        return {"basis": "name", "subject": "player", "relation": "submits",
                "object": "the confirmed request to the authority for validation"}

    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", author)
    before = [(0, {"actors": [row]})]
    after, projections = complete_saturated_concern_rows(
        request, "actors", [(0, page)], [row], before,
    )
    assert calls == ["role"]
    assert after == [{"name": "player", "authority": authority,
                      "role": "player submits the confirmed request to the authority for validation."}]
    assert projections[0][1]["actors"] == after
    assert before[0][1]["actors"][0]["role"] == clipped_role


def test_first_page_repair_uses_the_bound_before_cardinality_was_known(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_chunker import worksheet_adaptive_semantic_page_schema

    page = WorksheetConcernChunk(("outputs",), {"outputs": ("side_effect",)})
    wire = worksheet_adaptive_semantic_page_schema(
        "behavior_contract", page, record_counts={"outputs": None},
    )
    cap = wire["properties"]["outputs"]["items"]["properties"]["side_effect"]["maxLength"]
    unfinished = (
        "The server updates the selected record and publishes the recorded result "
        "to the requesting player after validating the stored result " * 2
    )[:cap].rstrip()
    assert cap - 4 <= len(unfinished) <= cap < 512
    assert unfinished[-1].isalpha()
    request = _request()
    request.section = "behavior_contract"
    request.router = SimpleNamespace(generate_text=lambda *_a, **_k: "")
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: {"basis": "original_user_source", "subject": "The server",
                        "relation": "publishes", "object": "the recorded result"})
    rows, _ = complete_saturated_concern_rows(
        request, "outputs", [(0, page)], [{"side_effect": unfinished}],
        [(0, {"outputs": [{"side_effect": unfinished}]})],
        adaptive_transport=True, first_page_infers_count=True,
    )
    assert rows == [{"side_effect": "The server publishes the recorded result."}]


@pytest.mark.parametrize("ending", (" because.", " (incomplete.", "...", ",."))
def test_sentence_marker_cannot_close_a_broken_full_record(ending):
    from minecraft_mod_ai.worksheet_semantic_completion import _needs_completion

    text = "The server records the authorized action" + ending
    contract = {"type": "string", "maxLength": len(text)}
    assert _needs_completion(text, contract, contract)


def test_incomplete_tail_is_rejected_without_mutating_original(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_args, **_kwargs: {"tail": " transaction"},
    )
    before = [{"commit": "A"*160}]
    checkpoint_page = [(2, {"atomic_mutations": deepcopy(before)})]
    with pytest.raises(ValueError, match="REAUTHOR_MODEL_UNAVAILABLE"):
        complete_saturated_concern_rows(
            _request(), "atomic_mutations", [(2, _page())],
            before, checkpoint_page,
        )
    assert before == [{"commit": "A"*160}]
    assert checkpoint_page == [(2, {"atomic_mutations": deepcopy(before)})]


def test_immutable_abi_fields_are_never_reauthored(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("owner ABI field must never be extended")),
    )
    page = WorksheetConcernChunk(
        ("entry_points",), {"entry_points": ("trigger",)},
    )
    rows = [{"trigger": "server_tick"}]
    copied, results = complete_saturated_concern_rows(
        SimpleNamespace(**{**vars(_request()), "section": "integration"}),
        "entry_points", [(0, page)], rows,
        [(0, {"entry_points": deepcopy(rows)})],
    )
    assert copied == rows
    assert results[0][1]["entry_points"] == rows


def test_source_owned_verbatim_tail_rejects_keyword_preserving_contradiction():
    from minecraft_mod_ai.worksheet_semantic_completion import (
        _require_source_anchored_tail,
    )
    with pytest.raises(ValueError, match="TAIL_NOT_IN_ORIGINAL_SOURCE"):
        _require_source_anchored_tail(
            "Never spawn monsters. Keep mobs disabled.",
            "Never spawn monsters", " and spawn monsters.",
        )


def test_ambiguous_original_continuation_is_never_guessed():
    from minecraft_mod_ai.worksheet_semantic_completion import (
        _exact_original_continuation,
    )
    with pytest.raises(ValueError, match="ORIGINAL_CONTINUATION_UNPROVEN"):
        _exact_original_continuation(
            "A"*160 + " one. " + "A"*160 + " two.",
            "A"*160, 512,
        )


def test_unchanged_source_prefix_must_be_contiguous_not_shared_vocabulary():
    from minecraft_mod_ai.worksheet_semantic_completion import (
        _require_source_anchored_tail,
    )
    with pytest.raises(ValueError, match="TAIL_NOT_IN_ORIGINAL_SOURCE"):
        _require_source_anchored_tail(
            "Check the inventory and commit the transaction safely.",
            "Check inventory, ", "commit the transaction safely.",
        )



def _atomic_response(*, basis="original_user_source",
                     subject="The game server", relation="commits",
                     object_value="the validated gameplay transaction"):
    return {
        "basis": basis, "subject": subject,
        "relation": relation, "object": object_value,
    }


@pytest.mark.parametrize("source", [
    "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
    "Create a delivery system with delivery history.",
    "Implement a world interaction with transaction rollback.",
])
def test_saturated_prose_uses_typed_atomic_representation_for_all_languages(
    monkeypatch, source,
):
    import json
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.feature = {"source_span": {"text": source}}
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    prior = [{"commit": "A" * 160}]
    observed = []
    def model(_router, role, messages, *, response_schema, **kwargs):
        observed.append((json.loads(messages[-1]["content"]), response_schema))
        assert role == "planner"
        assert set(response_schema["properties"]) == {
            "basis", "subject", "relation", "object",
        }
        assert all(
            response_schema["properties"][field]["maxLength"] < 200
            for field in ("subject", "relation", "object")
        )
        return _atomic_response()
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    rows, projections = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, _page())], prior,
        [(0, {"atomic_mutations": deepcopy(prior)})],
    )
    assert rows == [{"commit": "The game server commits the validated gameplay transaction."}]
    assert projections[0][1]["atomic_mutations"] == rows
    assert observed[0][0]["original_user_source"] == source
    assert prior == [{"commit": "A" * 160}]
    assert len(observed) == 1


def test_saturated_model_draft_fails_closed_without_router():
    with pytest.raises(ValueError, match="REAUTHOR_MODEL_UNAVAILABLE"):
        complete_saturated_concern_rows(
            _request(), "atomic_mutations", [(0, _page())],
            [{"commit": "A" * 160}],
            [(0, {"atomic_mutations": [{"commit": "A" * 160}]})],
        )


@pytest.mark.parametrize("bad_atom", [
    {"basis": "original_user_source", "subject": "Player",
     "relation": "commits", "object": "the change because"},
    {"basis": "original_user_source", "subject": "Player",
     "relation": "commits", "object": "B" * 160},
    {"basis": "original_user_source", "subject": "TODO",
     "relation": "commits", "object": "a change"},
    {"basis": "original_user_source", "subject": "Player",
     "relation": "commits", "object": "C" * 508},
    {"basis": "invented_provenance", "subject": "Player",
     "relation": "commits", "object": "a change"},
])
def test_invalid_atomic_response_never_enters_checkpoint(
    monkeypatch, bad_atom,
):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    original = [{"commit": "A" * 160}]
    checkpoint = [(2, {"atomic_mutations": deepcopy(original)})]
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: bad_atom,
    )
    with pytest.raises(ValueError, match="WORKSHEET_ATOM_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(2, _page())],
            original, checkpoint,
        )
    assert original == [{"commit": "A" * 160}]
    assert checkpoint == [(2, {"atomic_mutations": [{"commit": "A" * 160}]})]


def test_accepted_sibling_identity_is_preserved_and_not_source_authority(
    monkeypatch,
):
    import json
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    req.feature = {
        "source_span": {"text": "Implement a mod with one user action."},
    }
    prior = [{"commit": "A" * 160, "rollback": "Restore prior state."}]
    seen = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        seen.append(evidence)
        return _atomic_response(
            basis="rollback", subject="The server",
            relation="validates", object_value="the pending mutation",
        )
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    page = WorksheetConcernChunk(
        ("atomic_mutations",),
        {"atomic_mutations": ("commit", "rollback")},
    )
    rows, projections = complete_saturated_concern_rows(
        req, "atomic_mutations", [(3, page)], prior,
        [(3, {"atomic_mutations": deepcopy(prior)})],
    )
    assert rows[0]["rollback"] == "Restore prior state."
    assert rows[0]["commit"] == "The server validates the pending mutation."
    assert projections[0][1]["atomic_mutations"] == rows
    assert seen[0]["accepted_sibling_candidates"] == {
        "rollback": "Restore prior state.",
    }
    assert seen[0]["original_user_source"] == "Implement a mod with one user action."


def test_original_source_is_required_for_atom_authoring(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.feature = {"statement": "A model-generated summary without a source."}
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("Absent source may not call the model")),
    )
    with pytest.raises(ValueError, match="ORIGINAL_SOURCE_REQUIRED"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(0, _page())],
            [{"commit": "A" * 160}],
            [(0, {"atomic_mutations": [{"commit": "A" * 160}]})],
        )


def test_model_context_exhaustion_fails_closed_without_same_shape_retry(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.llama_finish_reason_contract import (
        CONTEXT_PRESSURE, LlamaCompletionBoundaryError,
    )
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    seen = []
    def model(*a, **kwargs):
        seen.append(tuple(kwargs["response_schema"]["properties"]))
        raise LlamaCompletionBoundaryError(
            "context unavailable", kind=CONTEXT_PRESSURE,
        )
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    with pytest.raises(ValueError, match="model transport exhausted"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(0, _page())],
            [{"commit": "A" * 160}],
            [(0, {"atomic_mutations": [{"commit": "A" * 160}]})],
        )
    assert len(seen) == 1


def test_model_can_reuse_draft_words_without_host_tail_splicing(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    prior = "The game server commits" + " " * 137
    prior = prior[:160].ljust(160)
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: _atomic_response(
            subject="The game server",
            relation="commits",
            object_value="the source-owned transaction",
        ),
    )
    rows, _pages = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, _page())],
        [{"commit": prior}],
        [(0, {"atomic_mutations": [{"commit": prior}]})],
    )
    assert rows[0]["commit"] == "The game server commits the source-owned transaction."


def test_truncated_connective_is_not_accepted_as_complete_atom(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: _atomic_response(
            object_value="the world state when",
        ),
    )
    with pytest.raises(ValueError, match="WORKSHEET_ATOM_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(0, _page())],
            [{"commit": "A" * 160}],
            [(0, {"atomic_mutations": [{"commit": "A" * 160}]})],
        )


def test_adaptive_transport_does_not_treat_160_chars_as_a_complete_page():
    from minecraft_mod_ai.worksheet_atomic_chunker import (
        WorksheetConcernChunk, worksheet_adaptive_semantic_page_schema,
    )
    concern = "entry_conditions"
    page = WorksheetConcernChunk((concern,), {
        concern: ("trigger", "owner"),
    })
    schema = worksheet_adaptive_semantic_page_schema(
        "behavior_contract", page, record_counts={concern: 1},
    )
    properties = schema["properties"][concern]["items"]["properties"]
    assert properties["trigger"]["maxLength"] > 160
    assert properties["owner"]["maxLength"] == 160
    from minecraft_mod_ai.worksheet_semantic_completion import _needs_completion
    assert not _needs_completion(
        "X" * 160, properties["trigger"],
        {"type": "string", "maxLength": 512},
    )


def test_adaptive_transport_near_its_own_boundary_is_still_rechecked():
    from minecraft_mod_ai.worksheet_atomic_chunker import (
        WorksheetConcernChunk, worksheet_adaptive_semantic_page_schema,
    )
    from minecraft_mod_ai.worksheet_semantic_completion import _needs_completion
    concern = "entry_conditions"
    page = WorksheetConcernChunk((concern,), {
        concern: ("trigger", "owner")})
    schema = worksheet_adaptive_semantic_page_schema(
        "behavior_contract", page, record_counts={concern: 1})
    field = schema["properties"][concern]["items"]["properties"]["trigger"]
    cap = field["maxLength"]
    assert cap > 160
    assert _needs_completion(
        "X" * cap, field, {"type": "string", "maxLength": 512},
    )
    assert _needs_completion(
        "X" * 512,
        {"type": "string", "maxLength": 512},
        {"type": "string", "maxLength": 512},
    )



def _four_row_interface_fixture():
    from minecraft_mod_ai.worksheet_atomic_chunker import (
        worksheet_adaptive_semantic_page_schema,
    )
    page = WorksheetConcernChunk(
        ("module_interfaces",), {"module_interfaces": ("input",)},
    )
    contract = worksheet_adaptive_semantic_page_schema(
        "integration", page, record_counts={"module_interfaces": 4},
    )
    field = contract["properties"]["module_interfaces"]["items"]["properties"]["input"]
    transport_cap = field["maxLength"]
    assert 160 < transport_cap < 512
    # Contradictory repeated wording in the earlier output field is itself
    # an unfinished *sibling*, not a trustworthy interface contract.
    rows = [
        {
            "producer": "SeasonalManager",
            "consumer": target,
            "output": ("Unfinished output for " + target).ljust(transport_cap)[:transport_cap],
            "input": ("Operation for " + target).ljust(transport_cap)[:transport_cap],
        }
        for target in ("PlotScreen", "CookingStation", "SeasonClock", "CropRegistry")
    ]
    return page, rows


def test_multirow_saturation_authors_one_short_atom_per_unique_source_row(
    monkeypatch,
):
    import json
    from minecraft_mod_ai import fixed_template_generation
    page, original = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.feature = {
        "statement": "Publish a generic source-scoped interaction.",
        "source_span": {"text": "계절에 따라 농작물을 심고 수확하고 요리할 수 있어야 한다."},
    }
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    charges = []
    req.budget = type("Budget", (), {
        "consume": lambda self, stage: charges.append(stage),
    })()
    observations = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        payload = json.loads(messages[-1]["content"])
        observations.append((payload, response_schema))
        assert set(response_schema["properties"]) == {
            "basis", "subject", "relation", "object",
        }
        assert "output" not in payload["accepted_sibling_candidates"]
        assert "output" in payload["excluded_unfinished_sibling_fields"]
        consumer = payload["accepted_sibling_candidates"]["consumer"]
        return _atomic_response(
            basis="consumer", subject=consumer, relation="reads",
            object_value="validated seasonal crop data",
        )
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    checkpoints = [(1, {"module_interfaces": [
        {"input": row["input"]} for row in original
    ]})]
    snapshot = deepcopy(checkpoints)
    restored, projections = complete_saturated_concern_rows(
        req, "module_interfaces", [(1, page)], original, checkpoints,
        adaptive_transport=True,
    )
    assert len(observations) == 4
    assert len(charges) == 4
    assert all(c.endswith(".atomic_semantic_proposition") for c in charges)
    assert [x[0]["host_record_index"] for x in observations] == list(range(4))
    assert [row["input"] for row in restored] == [
        consumer + " reads validated seasonal crop data."
        for consumer in ("PlotScreen", "CookingStation", "SeasonClock", "CropRegistry")
    ]
    assert [row["input"] for row in projections[0][1]["module_interfaces"]] == [
        row["input"] for row in restored
    ]
    assert checkpoints == snapshot


def test_atomic_multirow_fails_without_partial_checkpoint(monkeypatch):
    import json
    from minecraft_mod_ai import fixed_template_generation
    page, original = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    pages = [(0, {"module_interfaces": [
        {"input": row["input"]} for row in original
    ]})]
    original_snapshot, pages_snapshot = deepcopy(original), deepcopy(pages)
    def model(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        if evidence["host_record_index"] == 2:
            return _atomic_response(
                basis="consumer", object_value="change is allowed because",
            )
        return _atomic_response(basis="consumer")
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    with pytest.raises(ValueError, match="WORKSHEET_ATOM_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "module_interfaces", [(0, page)], original, pages,
            adaptive_transport=True,
        )
    assert original == original_snapshot
    assert pages == pages_snapshot


def test_bounded_semantic_repair_is_generic_across_algorithm_concerns(monkeypatch):
    import json
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_chunker import (
        worksheet_adaptive_semantic_page_schema,
    )
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    page = WorksheetConcernChunk(
        ("atomic_mutations",), {"atomic_mutations": ("commit",)},
    )
    cap = worksheet_adaptive_semantic_page_schema(
        "algorithm", page, record_counts={"atomic_mutations": 2},
    )["properties"]["atomic_mutations"]["items"]["properties"]["commit"]["maxLength"]
    original = [
        {
            "mutations": "Change inventory " + str(i),
            "commit": ("Write commit " + str(i)).ljust(cap)[:cap],
        }
        for i in range(2)
    ]
    seen = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        label = evidence["accepted_sibling_candidates"]["mutations"]
        seen.append(label)
        return _atomic_response(
            basis="mutations", subject="The server",
            relation="commits", object_value=label.lower(),
        )
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    projected = [(0, {"atomic_mutations": [
        {"commit": row["commit"]} for row in original
    ]})]
    restored, _ = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, page)], original, projected,
        adaptive_transport=True,
    )
    assert seen == ["Change inventory 0", "Change inventory 1"]
    assert restored[0]["commit"] == "The server commits change inventory 0."
    assert restored[1]["commit"] == "The server commits change inventory 1."


def test_multirow_todo_or_control_tokens_cannot_be_published(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    page, original = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    checkpoints = [(0, {"module_interfaces": [
        {"input": row["input"]} for row in original
    ]})]
    snapshot = deepcopy(checkpoints)
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: _atomic_response(
            basis="consumer", object_value="</think>"),
    )
    with pytest.raises(ValueError, match="WORKSHEET_ATOM_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "module_interfaces", [(0, page)], original, checkpoints,
            adaptive_transport=True,
        )
    assert checkpoints == snapshot


def test_multirow_duplicate_sibling_signatures_are_not_invented(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    page, original = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    # A different clipped input does not prove distinct row semantics.
    identical = deepcopy(original[0])
    original = [{**identical, "input": item["input"]} for item in original]
    projection = [(0, {"module_interfaces": [
        {"input": row["input"]} for row in original
    ]})]
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("Model cannot invent duplicate row identities")),
    )
    with pytest.raises(ValueError, match="ROW_IDENTITY_UNPROVEN"):
        complete_saturated_concern_rows(
            req, "module_interfaces", [(0, page)], original, projection,
            adaptive_transport=True,
        )


def test_real_trace_edge_case_result_uses_one_atomic_outcome_not_prose_retry(
    monkeypatch,
):
    import json
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.section = "algorithm"
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    req.feature = {"source_span": {
        "text": "사용자가 게임에서 정한 조건을 만족해야 작업이 실행된다.",
    }}
    condition = (
        "The player attempts an operation that violates the current world "
        "state condition, so the requested change is not authorized."
    )
    page = WorksheetConcernChunk(
        ("edge_cases",), {"edge_cases": ("result",)},
    )
    # The observed 9B model made an unfinished 512-char whole-game narrative.
    original = [{"condition": condition, "result": "A" * 160}]
    called = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        evidence = json.loads(messages[-1]["content"])
        called.append(response_schema)
        assert evidence["concern"] == "edge_cases"
        assert evidence["field"] == "result"
        assert evidence["accepted_sibling_candidates"]["condition"] == condition
        assert set(response_schema["properties"]) == {"basis", "effects"}
        return {"basis": "condition", "effects": [
            "The server rejects the unauthorized state change"
        ]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    projections = [(0, {"edge_cases": [{"result": original[0]["result"]}]})]
    result, _ = complete_saturated_concern_rows(
        req, "edge_cases", [(0, page)], original, projections,
    )
    assert result[0]["result"] == "The server rejects the unauthorized state change."
    assert len(called) == 1



def test_full_record_canonical_max_truncation_is_not_misclassified_as_160_page(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.section = "algorithm"
    req.router = type("Router", (), {"generate_text": lambda *a, **k: ""})()
    req.feature = {"source_span": {
        "text": "Implement a world interaction and reject invalid changes.",
    }}
    condition = "The requested state change is unauthorized."
    original = [{"condition": condition, "result": "A" * 512}]
    projection = [(0, {"edge_cases": [{"result": original[0]["result"]}]})]
    seen = []
    def author(_router, _role, _messages, *, response_schema, **kwargs):
        seen.append(response_schema)
        return {"basis": "condition", "effects": [
            "Reject the unauthorized state change",
            "Preserve the current state",
        ]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", author,
    )
    pages = [(0, WorksheetConcernChunk(
        ("edge_cases",), {"edge_cases": ("result",)},
    ))]
    restored, checkpoint = complete_saturated_concern_rows(
        req, "edge_cases", pages, original, projection,
        full_row_authored=True,
    )
    assert len(seen) == 1
    assert restored[0]["result"] == (
        "Reject the unauthorized state change; Preserve the current state."
    )
    assert checkpoint[0][1]["edge_cases"][0]["result"] == restored[0]["result"]
    assert original[0]["result"] == "A" * 512
    assert projection[0][1]["edge_cases"][0]["result"] == "A" * 512


def test_full_record_canonical_max_literal_expression_fails_closed():
    req = _request()
    req.section = "algorithm"
    expression = "x" * 512
    with pytest.raises(ValueError, match="WORKSHEET_SYMBOLIC_MODEL_UNAVAILABLE"):
        complete_saturated_concern_rows(
            req, "formulae", [(0, WorksheetConcernChunk(
                ("formulae",), {"formulae": ("expression",)},
            ))],
            [{"expression": expression}],
            [(0, {"formulae": [{"expression": expression}]})],
            full_row_authored=True,
        )
