"""Every admissible edge is considered without an inference per ordered pair."""
import json

from minecraft_mod_ai import design_record_runtime as runtime


def test_relation_pages_preserve_all_candidates_and_resume_without_model_calls(monkeypatch):
    names = [f"panel_{i}" for i in range(12)]
    context = {
        "requirement": "Only panel_0 requires panel_11.",
        "requirements": [], "design_contexts": [], "entity_ids": names,
        "entities": [{"entity_id": name, "kind": "gui",
                      "implementation_obligations": []} for name in names],
    }
    calls, observed, saved = [], [], {}

    def generate(_router, _role, messages, *, response_schema, **_kwargs):
        payload = json.loads(messages[-1]["content"])
        if "edge_adjudication" in payload:
            return {r["candidate_id"]: "accepted:" + next(iter(r["evidence"]))
                    for r in payload["edge_adjudication"]}
        source = payload["source_entity"]["entity_id"]
        candidates = payload["ordinary_edges"]
        assert all(not row["requirement_id"] for row in payload["transfer_evidence"])
        calls.append(candidates)
        observed.extend((source, row["target_id"], row["relation_type"])
                        for row in candidates.values())
        assert response_schema["required"] == ["relations"]
        return {"relations": [{"edge": key} for key, row in candidates.items()
                              if source == "panel_0" and row["target_id"] == "panel_11"
                              and row["relation_type"] == "requires"]}
        return {row["id"]: (row["source_id"] == "panel_0"
                                and row["target_id"] == "panel_11"
                                and row["relation_type"] == "requires")
                for row in candidates}

    monkeypatch.setattr(runtime, "generate_fixed_template_value", generate)
    monkeypatch.setattr(runtime, "deterministic_model_map",
                        lambda _r, jobs, worker, **_kw: [worker(job) for job in jobs])
    records, _ = runtime._run_relations(
        object(), "design/content_relation", context, {},
        lambda key, value: saved.__setitem__(key, value),
    )
    expected = {
        (source, target, relation) for source in names for target in names
        if source != target for relation in runtime._relation_vocabulary()
        if runtime.relation_type_supported_for_content_pair(relation, "gui", "gui")
    }
    assert len(observed) == len(set(observed))
    assert set(observed) == expected
    assert [{k: v for k, v in row.items() if k != "relation_evidence"} for row in records] == [
        {"relation_type": "requires", "source_id": "panel_0", "target_id": "panel_11"}]
    assert records[0]["relation_evidence"]["source_clause"] == context["requirement"]
    assert len(calls) < len(names) * (len(names) - 1)
    first_count = len(calls)
    resumed, _ = runtime._run_relations(
        object(), "design/content_relation", context, saved, None,
    )
    assert resumed == records
    assert len(calls) == first_count


def test_relation_page_rejects_unsolicited_edges(monkeypatch):
    from jsonschema import ValidationError
    import pytest

    monkeypatch.setattr(runtime, "generate_fixed_template_value",
                        lambda *_a, **_kw: {"invented_edge": True})
    monkeypatch.setattr(runtime, "deterministic_model_map",
                        lambda _r, jobs, worker, **_kw: [worker(job) for job in jobs])
    context = {"entity_ids": ["a", "b"], "entities": [
        {"entity_id": name, "kind": "gui", "implementation_obligations": []}
        for name in ("a", "b")], "requirements": [], "design_contexts": []}
    with pytest.raises(ValidationError):
        runtime._run_relations(object(), "design/content_relation", context, {}, None)


def test_live_context_pressure_bisects_relation_page_without_dropping_edges(monkeypatch):
    from minecraft_mod_ai.llama_finish_reason_contract import (
        CONTEXT_PRESSURE, LlamaCompletionBoundaryError,
    )
    import inspect
    import json

    names = [f"gui_{i}" for i in range(6)]
    context = {
        "requirement": "Synthetic fixture: all admitted GUI relation candidates are required.",
        "requirements": [],
        "design_contexts": [],
        "entity_ids": names,
        "entities": [
            {"entity_id": name, "kind": "gui", "implementation_obligations": []}
            for name in names
        ],
    }
    seen = []
    calls = []
    error_params = inspect.signature(LlamaCompletionBoundaryError)

    def generate(_router, _role, messages, *, response_schema, **_kw):
        payload = json.loads(messages[-1]["content"])
        if "edge_adjudication" in payload:
            return {r["candidate_id"]: "accepted:" + next(iter(r["evidence"]))
                    for r in payload["edge_adjudication"]}
        candidates = payload["ordinary_edges"]
        calls.append(len(payload["target_entities"]))
        if len(payload["target_entities"]) > 1:
            # Use a typed transport error, not a generic failure or a
            # guessed prompt-size boundary. Adapt to the constructor contract.
            kwargs = {}
            for key in error_params.parameters:
                if key == "kind":
                    kwargs[key] = CONTEXT_PRESSURE
                elif key == "reason":
                    kwargs[key] = "test input too large"
                elif key == "message":
                    kwargs[key] = "live transport pressure"
                elif key == "partial_message":
                    kwargs[key] = None
                elif error_params.parameters[key].default is inspect._empty:
                    kwargs[key] = "test"
            raise LlamaCompletionBoundaryError(**kwargs)
        source = payload["source_entity"]["entity_id"]
        seen.extend((source, row["target_id"], row["relation_type"])
                    for row in candidates.values())
        return {"relations": [{"edge": key} for key in candidates]}

    monkeypatch.setattr(runtime, "generate_fixed_template_value", generate)
    monkeypatch.setattr(runtime, "deterministic_model_map",
                        lambda _r, jobs, worker, **_kw: [worker(job) for job in jobs])
    records, _ = runtime._run_relations(object(), "design/content_relation", context, {}, None)
    assert len(records) == len(seen) == len(set(seen))
    assert max(calls) > 1
    assert 1 in calls



def test_proposed_drops_distinguish_destructive_loot_from_live_item_output(monkeypatch):
    # Two distinct runtime products and a genuine break drop for the same
    # owner. The old boolean-only lowering would treat all three as loot.
    context = {
        "requirement": "A machine grants products A and B on activation. Breaking the machine drops its core.",
        "requirements": [{"requirement_id": "r", "requirement":
            "A machine grants products A and B on activation. Breaking the machine drops its core."}],
        "entity_ids": ["machine", "a", "b", "core"],
        "entities": [
            {"entity_id": "machine", "kind": "block", "requirement_refs": ["r"],
             "implementation_obligations": ["machine"]},
            *[{"entity_id": item, "kind": "item", "requirement_refs": ["r"],
               "implementation_obligations": [item]} for item in ("a", "b", "core")],
        ],
    }
    observed = []
    saved = {}

    def generate(_router, _role, messages, *, response_schema, **_kwargs):
        payload = json.loads(messages[-1]["content"])
        if "edge_adjudication" not in payload:
            return {"relations": [
                {"edge": key, "event": "block_break",
                 "evidence_id": payload["transfer_evidence"][0]["id"]}
                for key in payload["item_transfer_edges"]
            ]}
        result = {}
        for edge in payload["edge_adjudication"]:
            observed.append(edge["target_id"])
            event = "block_break" if edge["target_id"] == "core" else "runtime_item_output"
            quote = ("Breaking the machine drops its core." if event == "block_break"
                     else "A machine grants products A and B on activation.")
            witness = next(local for local, digest in edge["evidence"].items()
                           if payload["evidence_catalog"][digest]["requirement_id"] == "r"
                           and quote in payload["evidence_catalog"][digest]["text"])
            result[edge["candidate_id"]] = f"{event}:{witness}"
        return result

    monkeypatch.setattr(runtime, "generate_fixed_template_value", generate)
    monkeypatch.setattr(runtime, "deterministic_model_map",
                        lambda _r, jobs, worker, **_kw: [worker(job) for job in jobs])
    records, _ = runtime._run_relations(
        object(), "design/content_relation", context, saved,
        lambda key, value: saved.__setitem__(key, value),
    )
    assert set(observed) == {"a", "b", "core"}
    assert {(row["relation_type"], row["target_id"]) for row in records} == {
        ("runtime_item_output", "a"), ("runtime_item_output", "b"), ("drops", "core"),
    }
    assert all(row["transfer_evidence"]["requirement_id"] == "r" for row in records)
    assert all(row["transfer_evidence"]["source_clause"] ==
               context["requirements"][0]["requirement"] for row in records)
    before = list(observed)
    resumed, _ = runtime._run_relations(
        object(), "design/content_relation", context, saved, None,
    )
    assert resumed == records
    assert observed == before


def test_item_transfer_uses_original_evidence_without_copying_text(monkeypatch):
    # The witness contains quoted fields whose order/punctuation used to be
    # reconstructed by the model and rejected despite a correct cause.
    import pytest
    from jsonschema import ValidationError

    edge = {"source_id": "machine", "target_id": "part", "relation_type": "drops"}
    source = {"entity_id": "machine", "kind": "block"}
    target = {"entity_id": "part", "kind": "item"}
    evidence = 'Implement obligation: {"next_step": "spawn_part", "operation": "assemble", "output": "part"}'
    pair = {"requirements": [{"requirement_id": "r", "requirement": evidence}]}

    def classify(selection):
        monkeypatch.setattr(runtime, "_relation_selector",
            lambda *a, **kw: _validate_selection(kw["response_schema"], selection))
        return runtime._classify_selected_drop(
            object(), {}, {}, edge=edge, source_entity=source, target_entity=target,
            pair_context=pair, progress=None, checkpoint=None)

    def _validate_selection(schema, selection):
        from jsonschema import Draft202012Validator
        value = {"selection": selection}
        Draft202012Validator(schema).validate(value)
        return value

    result = classify("runtime_item_output:e0")
    assert result["relation_type"] == "runtime_item_output"
    assert result["transfer_evidence"] == {
        "event": "runtime_item_output", "requirement_id": "r",
        "source_clause": evidence,
    }
    assert classify("not_required") is None
    with pytest.raises(ValidationError):
        classify("runtime_item_output:invented")


def test_non_transfer_proposal_omits_repeated_witness_text_without_losing_source(monkeypatch):
    quote = "The menu requires a specific control. " * 500
    context = {
        "requirement": "Original global brief",
        "requirements": [{"requirement_id": "r", "requirement": quote}],
        "design_contexts": [], "entity_ids": ["menu", "control"],
        "entities": [{"entity_id": name, "kind": "gui",
                      "requirement_refs": ["r"], "implementation_obligations": []}
                     for name in ("menu", "control")],
    }
    calls = []
    def generate(_router, _role, messages, **_kw):
        payload = json.loads(messages[-1]["content"])
        assert payload["requirements"][0]["requirement"] == quote
        assert payload["transfer_evidence"] == [
            {"id": "e0", "requirement_id": "", "text": context["requirement"]}]
        assert messages[-1]["content"].count(quote) == 1
        calls.append(payload)
        return {"relations": []}
    monkeypatch.setattr(runtime, "generate_fixed_template_value", generate)
    monkeypatch.setattr(runtime, "deterministic_model_map",
                        lambda _r, jobs, worker, **_kw: [worker(job) for job in jobs])
    saved = {}
    records, _ = runtime._run_relations(object(), "design/content_relation", context, {},
                                       lambda key, value: saved.__setitem__(key, value))
    assert records == []
    assert len(calls) == 2
    runtime._run_relations(object(), "design/content_relation", context, saved, None)
    assert len(calls) == 2
