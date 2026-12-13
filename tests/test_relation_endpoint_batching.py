"""Production endpoint batching preserves sparse cross-owner edges."""
from jsonschema import Draft202012Validator
from minecraft_mod_ai import design_record_runtime as runtime


def test_endpoint_batch_schema_covers_cross_feature_targets(monkeypatch):
    entities = {f"node_{i}": {"entity_id": f"node_{i}", "kind": "gui",
                              "requirement_refs": [f"req_{i}"]}
                for i in range(17)}
    normalized = {"requirement": "The first panel requires the final panel.",
                  "requirements": [{"requirement_id": f"req_{i}", "requirement": str(i)}
                                   for i in range(17)]}
    calls = []

    def select(*args, **kw):
        payload = kw["selector_context"]
        source_ids = [x["entity_id"] for x in payload["source_entities"]]
        target_ids = [x["entity_id"] for x in payload["target_entities"]]
        assert "ordinary_edges" not in payload
        if source_ids != ["node_16"]:
            assert "node_16" in target_ids
        else:
            assert "node_16" not in target_ids  # only a self-edge would be possible
        calls.append(source_ids)
        result = {"relations": [
            {"source_id": "node_0", "target_id": "node_16", "relation_type": "requires"}
        ] if "node_0" in source_ids else []}
        Draft202012Validator(kw["response_schema"]).validate(result)
        return result

    monkeypatch.setattr(runtime, "_relation_selector", select)
    monkeypatch.setattr(runtime, "deterministic_model_map",
                        lambda _r, jobs, worker, **kw: [worker(job) for job in jobs])
    result = runtime._propose_endpoint_relations(
        object(), {}, normalized, entities=entities, source_ids=tuple(entities),
        relation_types=("requires", "drops"), progress=None, checkpoint=None)
    assert len(calls) == 3
    assert [x for group in calls for x in group] == list(entities)
    assert [x for group in result for x in group] == [
        {"source_id": "node_0", "target_id": "node_16", "relation_type": "requires"}]
