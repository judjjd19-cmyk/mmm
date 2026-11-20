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
    for prior in ("Committed successfully.", "A"*159 + "."):
        source = [{"commit": prior}]
        rows, results = complete_saturated_concern_rows(
            _request(), "atomic_mutations", [(0, _page())], source,
            [(0, {"atomic_mutations": deepcopy(source)})],
        )
        assert rows[0]["commit"] == prior
        assert results[0][1]["atomic_mutations"] == source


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


@pytest.mark.parametrize("source,draft,replacement", [
    (
        "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
        "The player opens the farm plot screen while the current in-game "
        "season is not the season that unlocked the currently selected crop, "
        "or the selected crop is not ",
        "Open the farm interface to select a crop appropriate to the season.",
    ),
    (
        "Create a delivery system with delivery history.",
        "Record every event from each delivery job while the current job is"
        + " " * 90,
        "Record the completed delivery in its history.",
    ),
])
def test_nonverbatim_saturated_prose_reauthors_whole_field(
    monkeypatch, source, draft, replacement,
):
    import json
    from minecraft_mod_ai import fixed_template_generation

    # Force a real, schema-constrained planner call on the semantic field.
    # No prefix matching against the source and no arbitrary tail stitching.
    draft = draft[:160].ljust(160, " ")
    assert len(draft) == 160
    seen = []
    def model(_router, role, messages, *, response_schema, **kwargs):
        task = json.loads(messages[-1]["content"])
        seen.append((task, response_schema, kwargs))
        return {"complete_field": replacement}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *args, **kwargs: ""})()
    req.feature = {"source_span": {"text": source}}
    original = [{"commit": draft}]
    rows, projections = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, _page())], original,
        [(0, {"atomic_mutations": deepcopy(original)})],
    )
    assert len(seen) == 1
    assert seen[0][0]["original_user_source"] == source
    assert seen[0][1]["properties"]["complete_field"]["maxLength"] == 512
    assert rows == [{"commit": replacement}]
    assert projections[0][1]["atomic_mutations"] == rows
    assert original == [{"commit": draft}]


def test_saturated_paraphrase_fails_closed_without_model():
    req = _request()
    draft = "A" * 160
    with pytest.raises(ValueError, match="REAUTHOR_MODEL_UNAVAILABLE"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(0, _page())],
            [{"commit": draft}],
            [(0, {"atomic_mutations": [{"commit": draft}]})],
        )


def test_reauthored_tail_or_incomplete_sentence_cannot_be_published(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = object()
    prefix = "A" * 160
    responses = iter([
        {"complete_field": prefix},
        {"clauses": ["Incomplete output because"]},
    ])
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *args, **kwargs: next(responses),
    )
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    with pytest.raises(ValueError, match="REAUTHOR_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(0, _page())],
            [{"commit": prefix}],
            [(0, {"atomic_mutations": [{"commit": prefix}]})],
        )


def test_reauthor_preserves_sibling_field_and_checkpoint_transaction(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    import json
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    req.feature = {"source_span": {"text": "Build a simple mod with one user action."}}
    prefix = "An action with a precondition" + " " * 132
    prefix = prefix[:160]
    old = [{"commit": prefix, "rollback": "Restore the prior state."}]
    observed = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        task = json.loads(messages[-1]["content"])
        observed.append(task["sibling_fields"])
        return {"complete_field": "Perform the action on the validated server owner."}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    from minecraft_mod_ai.worksheet_atomic_chunker import WorksheetConcernChunk
    page = WorksheetConcernChunk(("atomic_mutations",), {
        "atomic_mutations": ("commit", "rollback")})
    result, projected = complete_saturated_concern_rows(
        req, "atomic_mutations", [(1,page)],
        old, [(1,{"atomic_mutations":deepcopy(old)})])
    assert observed == [{"rollback": "Restore the prior state."}]
    assert result[0]["rollback"] == "Restore the prior state."
    assert projected[0][1]["atomic_mutations"] == result
    assert old[0]["commit"] == prefix



def test_reauthor_switches_to_complete_atomic_clauses_without_tail_splice(
    monkeypatch,
):
    import json
    from minecraft_mod_ai import fixed_template_generation

    req = _request()
    req.feature = {"source_span": {"text": "Build an inventory interaction with rollback."}}
    req.router = type("Router", (), {"generate_text": lambda *args, **kw: ""})()
    draft = "A" * 160
    schemas = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        schemas.append(response_schema)
        if len(schemas) == 1:
            return {"complete_field": draft}
        return {"clauses": [
            "Verify that the inventory transaction is permitted.",
            "Commit the change or restore the previous inventory.",
        ]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    rows, projections = complete_saturated_concern_rows(
        req, "atomic_mutations", [(1, _page())],
        [{"commit": draft}],
        [(1, {"atomic_mutations": [{"commit": draft}]})],
    )
    assert len(schemas) == 2
    assert "clauses" in schemas[1]["properties"]
    assert rows[0]["commit"] == (
        "Verify that the inventory transaction is permitted. "
        "Commit the change or restore the previous inventory."
    )
    assert projections[0][1]["atomic_mutations"] == rows


def test_atomic_clauses_cannot_evade_canonical_field_length(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    prefix = "A" * 160
    def model(_router, _role, _messages, *, response_schema, **kwargs):
        if "clauses" in response_schema["properties"]:
            return {"clauses": ["B" * 158 + str(i) + "." for i in range(4)]}
        return {"complete_field": prefix}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    with pytest.raises(ValueError, match="REAUTHOR_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(1, _page())],
            [{"commit": prefix}],
            [(1, {"atomic_mutations": [{"commit": prefix}]})],
        )



def test_model_summary_without_original_span_never_becomes_source_authority(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.feature = {"statement": "A model-generated feature summary."}
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("No original source authority")),
    )
    prefix = "A" * 160
    with pytest.raises(ValueError, match="ORIGINAL_SOURCE_REQUIRED"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(0, _page())],
            [{"commit": prefix}],
            [(0, {"atomic_mutations": [{"commit": prefix}]})],
        )


def test_context_exhausted_full_field_switches_to_atomic_clauses(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.llama_finish_reason_contract import (
        CONTEXT_PRESSURE, LlamaCompletionBoundaryError,
    )
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    req.feature = {"source_span": {"text": "Build a transaction with rollback."}}
    seen = []
    def model(_router, _role, _messages, *, response_schema, **kwargs):
        seen.append(list(response_schema["properties"]))
        if len(seen) == 1:
            raise LlamaCompletionBoundaryError(
                "Model context exhausted", kind=CONTEXT_PRESSURE,
            )
        return {"clauses": [
            "Check the transaction precondition.",
            "Commit or roll back atomically.",
        ]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    prefix = "A" * 160
    rows, _projections = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, _page())],
        [{"commit": prefix}],
        [(0, {"atomic_mutations": [{"commit": prefix}]})],
    )
    assert seen == [["complete_field"], ["clauses"]]
    assert rows[0]["commit"] == (
        "Check the transaction precondition. Commit or roll back atomically."
    )



@pytest.mark.parametrize("source,tail", [
    (
        "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
        " farmable in the current season, and the player selects an eligible crop.",
    ),
    (
        "Implement deliveries where jobs can be accepted, rejected and tracked.",
        " ready for a verified commit in the job journal.",
    ),
])
def test_reauthored_full_field_may_share_bounded_draft_prefix(
    monkeypatch, source, tail,
):
    from minecraft_mod_ai import fixed_template_generation

    req = _request()
    req.feature = {"source_span": {"text": source}}
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    prefix = (
        "The player opens the relevant game interaction while the active "
        "state has not yet been committed, or the selected item is not"
    ).ljust(160)
    whole_field = prefix + tail
    assert len(prefix) == 160
    assert len(whole_field) < 512
    seen = []
    def model(_router, _role, _messages, *, response_schema, **kwargs):
        seen.append(response_schema)
        return {"complete_field": whole_field}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    rows, pages = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, _page())],
        [{"commit": prefix}],
        [(0, {"atomic_mutations": [{"commit": prefix}]})],
    )
    assert len(seen) == 1
    assert rows == [{"commit": whole_field}]
    assert pages[0][1]["atomic_mutations"] == rows


def test_reauthored_predicate_does_not_require_terminal_period(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    draft = "A" * 160
    candidate = "player is active and the associated delivery remains uncommitted"
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *args, **kwargs: {"complete_field": candidate},
    )
    rows, _pages = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, _page())],
        [{"commit": draft}],
        [(0, {"atomic_mutations": [{"commit": draft}]})],
    )
    assert rows[0]["commit"] == candidate


def test_reauthored_dangling_connector_cannot_be_accepted(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a: ""})()
    draft = "A" * 160
    replies = iter([
        {"complete_field": "Player can commit changes because"},
        {"clauses": ["Player can commit changes because"]},
    ])
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *args, **kwargs: next(replies),
    )
    with pytest.raises(ValueError, match="REAUTHOR_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "atomic_mutations", [(0, _page())],
            [{"commit": draft}],
            [(0, {"atomic_mutations": [{"commit": draft}]})],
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
    assert properties["owner"]["maxLength"] > 160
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


def test_multirow_saturated_field_is_reauthored_as_atomic_rows_not_feature_summary(
    monkeypatch,
):
    import json
    from minecraft_mod_ai import fixed_template_generation
    page, original = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.prompt = "Implement seasonal farming and cooking with a shared registry."
    req.feature = {
        "statement": "Publish season-sensitive crop states.",
        "source_span": {"text": "계절에 따라 농작물을 심고 수확하고 요리할 수 있어야 한다."},
    }
    req.router = type("Router", (), {"generate_text": lambda *a, **kw: ""})()
    costs = []
    req.budget = type("Budget", (), {
        "consume": lambda _self, stage: costs.append(stage),
    })()
    received = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        payload = json.loads(messages[-1]["content"])
        received.append((payload, response_schema))
        assert set(response_schema["properties"]) == {"input"}
        # The last model-facing sibling was decoder-truncated. It cannot
        # contaminate the new row-specific evidence.
        assert "output" not in payload["trusted_sibling_fields"]
        assert "output" in payload["excluded_unfinished_sibling_fields"]
        assert payload["feature_statement"] == req.feature["statement"]
        target = payload["trusted_sibling_fields"]["consumer"]
        return {"input": "Accept authorized season data for " + target + "."}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    projection = [(1, {"module_interfaces": [
        {"input": row["input"]} for row in original]})]
    restored, pages = complete_saturated_concern_rows(
        req, "module_interfaces", [(1, page)], original, projection,
        adaptive_transport=True,
    )
    assert len(received) == 4
    assert [ctx["host_fixed_record_index"] for ctx, _ in received] == list(range(4))
    assert all(ctx["host_fixed_record_count"] == 4 for ctx, _ in received)
    assert len(costs) == 4
    assert all("atomic_row_field_reauthor" in c for c in costs)
    assert [row["input"] for row in restored] == [
        "Accept authorized season data for " + r["consumer"] + "."
        for r in original
    ]
    assert [row["input"] for row in pages[0][1]["module_interfaces"]] == [
        row["input"] for row in restored
    ]
    # Caller-owned source and checkpoint remain immutable.
    assert all(row["input"].startswith("Operation for ") for row in original)
    assert all(row["input"].startswith("Operation for ") for row in projection[0][1]["module_interfaces"])


def test_atomic_row_repair_failing_mid_batch_does_not_publish_partial_rows(
    monkeypatch,
):
    import json
    from minecraft_mod_ai import fixed_template_generation
    page, original = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.router = type("Router", (), {"generate_text": lambda *a, **kw: ""})()
    projection = [(1, {"module_interfaces": [
        {"input": row["input"]} for row in original]})]
    rows_snapshot = deepcopy(original)
    projections_snapshot = deepcopy(projection)
    def model(_router, _role, messages, *, response_schema, **kwargs):
        if "input" in response_schema["properties"]:
            idx = json.loads(messages[-1]["content"])["host_fixed_record_index"]
            if idx == 2:
                return {"input": "Incomplete operation because"}
            return {"input": "Apply the verified record field."}
        if "complete_field" in response_schema["properties"]:
            return {"complete_field": "Incomplete operation because"}
        return {"clauses": ["Incomplete operation because"]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    with pytest.raises(ValueError, match="REAUTHOR_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "module_interfaces", [(1, page)], original, projection,
            adaptive_transport=True,
        )
    assert original == rows_snapshot
    assert projection == projections_snapshot


def test_source_anchored_atomic_row_repair_is_concern_generic(monkeypatch):
    import json
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.worksheet_atomic_chunker import (
        worksheet_adaptive_semantic_page_schema,
    )
    req = _request()
    req.router = type("Router", (), {"generate_text": lambda *a, **kw: ""})()
    page = WorksheetConcernChunk(
        ("atomic_mutations",), {"atomic_mutations": ("commit",)},
    )
    size = worksheet_adaptive_semantic_page_schema(
        "algorithm", page, record_counts={"atomic_mutations": 2},
    )["properties"]["atomic_mutations"]["items"]["properties"]["commit"]["maxLength"]
    original = [
        {"mutations": "Change inventory " + str(i),
         "commit": ("Write commit " + str(i)).ljust(size)[:size]}
        for i in range(2)
    ]
    seen = []
    def model(_router, _role, messages, *, response_schema, **kwargs):
        payload = json.loads(messages[-1]["content"])
        seen.append(payload["trusted_sibling_fields"]["mutations"])
        return {"commit": "Commit the validated inventory mutation."}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    projected = [(0, {"atomic_mutations": [
        {"commit": row["commit"]} for row in original
    ]})]
    final, _ = complete_saturated_concern_rows(
        req, "atomic_mutations", [(0, page)], original, projected,
        adaptive_transport=True,
    )
    assert seen == ["Change inventory 0", "Change inventory 1"]
    assert all(row["commit"] == "Commit the validated inventory mutation."
               for row in final)



def test_atomic_row_repair_and_wide_fallback_never_publish_todo_placeholder(
    monkeypatch,
):
    from minecraft_mod_ai import fixed_template_generation
    page, original = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.router = type("Router", (), {"generate_text": lambda *a, **kw: ""})()
    before = deepcopy(original)
    checkpoint = [(0, {"module_interfaces": [
        {"input": row["input"]} for row in original
    ]})]
    checkpoint_before = deepcopy(checkpoint)
    def model(_router, _role, _messages, *, response_schema, **kwargs):
        if "input" in response_schema["properties"]:
            return {"input": "TODO"}
        if "complete_field" in response_schema["properties"]:
            return {"complete_field": "TODO"}
        return {"clauses": ["TODO"]}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    with pytest.raises(ValueError, match="REAUTHOR_UNRESOLVED"):
        complete_saturated_concern_rows(
            req, "module_interfaces", [(0, page)],
            original, checkpoint, adaptive_transport=True,
        )
    assert original == before
    assert checkpoint == checkpoint_before



def test_atomic_row_repair_requires_distinct_trusted_row_anchors(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    page, source = _four_row_interface_fixture()
    req = _request()
    req.section = "integration"
    req.router = type("Router", (), {"generate_text": lambda *a, **kw: ""})()
    # Different clipped inputs do not prove different fixed row identities.
    # All *trusted* siblings are identical after stripping broken output.
    same = deepcopy(source[0])
    source = [{**same, "input": src["input"]} for src in source]
    projected = [(0, {"module_interfaces": [
        {"input": row["input"]} for row in source
    ]})]
    calls = []
    def model(_router, _role, _messages, *, response_schema, **kwargs):
        calls.append(tuple(response_schema["properties"]))
        if "input" in response_schema["properties"]:
            raise AssertionError("Duplicate source-row anchors must not be guessed")
        return {"complete_field": "Receive the validated event for this interface."}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", model,
    )
    final, _ = complete_saturated_concern_rows(
        req, "module_interfaces", [(0, page)], source, projected,
        adaptive_transport=True,
    )
    assert all("input" not in props for props in calls)
    assert all(row["input"] == "Receive the validated event for this interface."
               for row in final)
