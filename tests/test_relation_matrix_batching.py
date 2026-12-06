"""Every admissible edge is considered without an inference per ordered pair."""
import json

from minecraft_mod_ai import design_record_runtime as runtime


def test_relation_pages_preserve_all_candidates_and_resume_without_model_calls(monkeypatch):
    names = [f"panel_{i}" for i in range(12)]
    context = {
        "requirements": [], "design_contexts": [], "entity_ids": names,
        "entities": [{"entity_id": name, "kind": "gui",
                      "implementation_obligations": []} for name in names],
    }
    calls, observed, saved = [], [], {}

    def generate(_router, _role, messages, *, response_schema, **_kwargs):
        payload = json.loads(messages[-1]["content"])
        candidates = payload["relation_candidates"]
        calls.append(candidates)
        observed.extend((row["source_id"], row["target_id"], row["relation_type"])
                        for row in candidates)
        assert set(response_schema["required"]) == {row["id"] for row in candidates}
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
    assert records == [{"relation_type": "requires", "source_id": "panel_0",
                        "target_id": "panel_11"}]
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
    import pytest
    import inspect
    import json

    names = [f"gui_{i}" for i in range(6)]
    context = {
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
        records = json.loads(messages[-1]["content"])["relation_candidates"]
        calls.append(len(records))
        if len(records) > 1:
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
        row = records[0]
        seen.append((row["source_id"], row["target_id"], row["relation_type"]))
        return {row["id"]: True}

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
        if "relation_candidates" in payload:
            return {row["id"]: row["relation_type"] == "drops"
                    for row in payload["relation_candidates"]}
        edge = payload["proposed_edge"]
        observed.append(edge["target_id"])
        event = "block_break" if edge["target_id"] == "core" else "runtime_item_output"
        quote = ("Breaking the machine drops its core." if event == "block_break"
                 else "A machine grants products A and B on activation.")
        witness = next(row for row in payload["evidence"]
                       if row["requirement_id"] == "r" and quote in row["text"])
        return {"event": event, "evidence_id": witness["id"], "quote": quote}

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
    before = list(observed)
    resumed, _ = runtime._run_relations(
        object(), "design/content_relation", context, saved, None,
    )
    assert resumed == records
    assert observed == before


def test_item_transfer_requires_exact_source_evidence(monkeypatch):
    import pytest

    edge = {"source_id": "machine", "target_id": "part", "relation_type": "drops"}
    source = {"entity_id": "machine", "kind": "block"}
    target = {"entity_id": "part", "kind": "item"}
    pair = {"requirements": [{"requirement_id": "r", "requirement":
                             "Activation grants a part."}]}
    monkeypatch.setattr(runtime, "_relation_selector",
                        lambda *a, **kw: {"event": "block_break", "evidence_id": "e0",
                                         "quote": "Breaking the machine grants a part."})
    with pytest.raises(runtime.TemplateBlocked, match="TEMPLATE_ITEM_TRANSFER_SOURCE_EVIDENCE_INVALID"):
        runtime._classify_selected_drop(
            object(), {}, {}, edge=edge, source_entity=source, target_entity=target,
            pair_context=pair, progress=None, checkpoint=None,
        )
    monkeypatch.setattr(runtime, "_relation_selector",
                        lambda *a, **kw: {"event": "not_required", "evidence_id": "none",
                                         "quote": ""})
    assert runtime._classify_selected_drop(
        object(), {}, {}, edge=edge, source_entity=source, target_entity=target,
        pair_context=pair, progress=None, checkpoint=None,
    ) is None
