"""Independent edge evidence and saved relation projection recovery."""
import pytest

from minecraft_mod_ai import design_record_runtime as runtime
from minecraft_mod_ai.content_relation_adjudication import (
    review_source_edges, needs_relation_audit, restore_saved_content_relations,
)


def test_transfer_review_reclassifies_live_result_and_rejects_unrelated_pair(monkeypatch):
    entities = {
        "machine": {"entity_id": "machine", "kind": "block", "implementation_obligations": ["Produces part on activation"]},
        "part": {"entity_id": "part", "kind": "item", "implementation_obligations": ["Runtime product"]},
        "fuel": {"entity_id": "fuel", "kind": "item", "implementation_obligations": ["Consumed fuel"]},
        "core": {"entity_id": "core", "kind": "item", "implementation_obligations": ["Break reward"]},
    }
    sources = {
        "part": "Activation awards the part to the player.",
        "fuel": "Activation consumes fuel.",
        "core": "Breaking the machine awards the core.",
    }
    pairs = {("machine", name): {"requirements": [{"requirement_id": name, "requirement": quote}]}
             for name, quote in sources.items()}
    candidates = [{"source_id": "machine", "target_id": target, "relation_type": "drops",
                   "transfer_evidence": {"event": "block_break", "source_clause": "wrong"}}
                  for target in sources]
    def fake(*args, **kw):
        rows = kw["selector_context"]["edge_adjudication"]
        catalogue = kw["selector_context"]["evidence_catalog"]
        assert [catalogue[r["evidence"]["e0"]]["requirement_id"] for r in rows] == ["part", "fuel", "core"]
        assert all(len(r["evidence"]) == 1 for r in rows)
        assert all("transfer_evidence" not in r for r in rows)
        return {"c0": "runtime_item_output:e0", "c1": "not_required", "c2": "block_break:e0"}
    monkeypatch.setattr(runtime, "_relation_selector", fake)
    result = review_source_edges(object(), {}, {}, candidates, entities=entities, pair_contexts=pairs)
    assert {(e["relation_type"], e["target_id"]) for e in result} == {
        ("runtime_item_output", "part"), ("drops", "core")}
    assert all(e["transfer_evidence"]["source_clause"] == sources[e["target_id"]] for e in result)


def test_edge_review_rejects_foreign_candidate_witness(monkeypatch):
    entities = {"a": {"entity_id": "a", "kind": "item"}, "b": {"entity_id": "b", "kind": "gui"}}
    candidates = [{"source_id": "a", "target_id": "b", "relation_type": "opens"}]
    pairs = {("a", "b"): {"requirements": [{"requirement_id": "r", "requirement": "Use a to open b."}]}}
    monkeypatch.setattr(runtime, "_relation_selector", lambda *a, **kw: {"c0": "accepted:e9"})
    from jsonschema import ValidationError
    with pytest.raises(ValidationError):
        review_source_edges(object(), {}, {}, candidates, entities=entities, pair_contexts=pairs)


def test_saved_graph_repair_keeps_identities_and_independent_facts(monkeypatch):
    from dataclasses import dataclass
    from minecraft_mod_ai.complete_spec import ProductionModule
    from minecraft_mod_ai.implementation_fact import FactType, ImplementationFact
    from minecraft_mod_ai.content_design_graph import _lower_content_relations
    import minecraft_mod_ai.parallel_model_tasks as parallel
    @dataclass
    class Plan:
        content_design: dict
        requested_prompt: str
        request_scope: dict
    entities = [{"entity_id": name, "kind": kind, "role": name, "requirement_refs": ["r"],
                 "implementation_obligations": [name], "source_clauses": ["Activate machine to grant output."]}
                for name, kind in [("machine", "block"), ("output", "item"), ("fuel", "item")]]
    modules = [ProductionModule(e["entity_id"], e["kind"], {"name": e["entity_id"], "reason": e["role"]})
               for e in entities]
    facts = [ImplementationFact(e["entity_id"] + ".exists", FactType.BLOCK_EXISTS if e["kind"] == "block"
                  else FactType.ITEM_EXISTS, e["entity_id"], parent_requirement="r") for e in entities]
    edges = [{"source_id": "machine", "target_id": name, "relation_type": "drops",
              "parent_requirement": "r", "requirement_refs": ["r"],
              "transfer_evidence": {"event": "block_break", "source_clause": "Activate machine to grant output.",
                                    "requirement_id": "r"}} for name in ("output", "fuel")]
    _lower_content_relations(modules, facts, edges, {"machine": FactType.BLOCK_EXISTS,
                        "output": FactType.ITEM_EXISTS, "fuel": FactType.ITEM_EXISTS})
    design = {"_content_entities": entities, "_content_relations": edges,
              "_implementation_facts": [f.to_dict() for f in facts],
              "modules": [{"module_id": m.module_id, "kind": m.kind, "config": m.config,
                           "depends_on": list(m.depends_on), "required_gates": list(m.required_gates)}
                          for m in modules]}
    plan = Plan(design, "Activate machine to grant output.", {"requirements": [
        {"requirement_id": "r", "statement": "Activate machine to grant output."}]})
    monkeypatch.setattr(parallel, "deterministic_model_map", lambda _r, ids, fn, **kw: [fn(i) for i in ids])
    def select(*a, **kw):
        rows = kw["selector_context"]["edge_adjudication"]
        return {row["candidate_id"]: ("runtime_item_output:" + next(iter(row["evidence"]))
                if row["target_id"] == "output" else "not_required") for row in rows}
    monkeypatch.setattr(runtime, "_relation_selector", select)
    result = restore_saved_content_relations(object(), plan).content_design
    assert not needs_relation_audit(result)
    assert result["_content_entities"] == entities
    assert len([f for f in result["_implementation_facts"] if f["fact_id"].endswith(".exists")]) == 3
    assert not any(f["fact_type"] == "BLOCK_DROP" for f in result["_implementation_facts"])
    assert result["modules"][0]["config"]["runtime_item_outputs"] == ["output"]
    assert "drops" not in result["modules"][0]["config"]
    assert "drops" in plan.content_design["modules"][0]["config"]



def test_empty_sparse_relations_still_review_every_possible_block_entity_host(monkeypatch):
    entities = [{"entity_id": eid, "kind": kind, "requirement_refs": ["r"],
                 "implementation_obligations": [role]}
                for eid, kind, role in (("terminal", "block", "Storage terminal"),
                    ("panel", "block", "Unrelated panel"),
                    ("storage", "block_entity", "Physically hosted by terminal"))]
    quote = "The storage block entity belongs to the placed terminal block."
    context = {"requirement": quote, "requirements": [{"requirement_id": "r", "requirement": quote}],
               "entity_ids": [entity["entity_id"] for entity in entities], "entities": entities}
    seen = []
    def select(*a, **kw):
        payload = kw["selector_context"]
        if "physical_host_selection" in payload:
            selection = payload["physical_host_selection"]
            seen.extend((selection["type"]["entity_id"], row["entity_id"])
                        for row in selection["candidate_blocks"])
            return {"blocks": {row["entity_id"]: row["entity_id"] == "terminal"
                               for row in selection["candidate_blocks"]},
                    "witness": next(iter(selection["witnesses"]))}
        assert "edge_adjudication" not in payload, "physical hosts must have exactly one reviewer"
        return {"relations": []}
    monkeypatch.setattr(runtime, "_relation_selector", select)
    monkeypatch.setattr(runtime, "deterministic_model_map", lambda _r, ids, fn, **kw: [fn(i) for i in ids])
    result, _ = runtime._run_relations(object(), "design/content_relation", context, {}, None)
    assert set(seen) == {("storage", "terminal"), ("storage", "panel")}
    assert [(row["source_id"], row["target_id"], row["relation_type"]) for row in result] == [
        ("storage", "terminal", "requires")]
    assert result[0]["relation_evidence"]["source_clause"] == quote
    assert needs_relation_audit({"_content_entities": entities, "_content_relations": []})


def test_block_entity_host_review_rejects_ambiguous_attachment(monkeypatch):
    from minecraft_mod_ai.content_relation_adjudication import add_block_entity_host_candidates
    entities = {eid: {"entity_id": eid, "kind": kind} for eid, kind in (
        ("storage", "block_entity"), ("a", "block"), ("b", "block"))}
    candidates = add_block_entity_host_candidates([], entities)
    pairs = {(row["source_id"], row["target_id"]): {"requirements": [
        {"requirement_id": "r", "requirement": "An ambiguous host"}]} for row in candidates}
    monkeypatch.setattr(runtime, "_relation_selector", lambda *a, **kw: {
        row["candidate_id"]: "accepted:" + next(iter(row["evidence"]))
        for row in kw["selector_context"]["edge_adjudication"]})
    with pytest.raises(ValueError, match="BLOCK_ENTITY_ATTACHMENT_AMBIGUOUS"):
        review_source_edges(object(), {}, {}, candidates, entities=entities, pair_contexts=pairs)



def test_saved_empty_relation_graph_reopens_physical_host_review(monkeypatch):
    from dataclasses import dataclass
    from minecraft_mod_ai.complete_spec import ProductionModule
    from minecraft_mod_ai.implementation_fact import FactType, ImplementationFact
    from minecraft_mod_ai.block_entity_owner_binding import resolve_block_entity_owners
    from minecraft_mod_ai.content_relation_adjudication import audit_identity
    import minecraft_mod_ai.parallel_model_tasks as parallel

    @dataclass
    class Plan:
        content_design: dict
        requested_prompt: str
        request_scope: dict

    quote = "Storage is attached to the placed terminal."
    entities = [{"entity_id": eid, "kind": kind, "role": role,
                 "implementation_obligations": [role], "requirement_refs": ["r"],
                 "source_clauses": [quote]} for eid, kind, role in (
                    ("terminal", "block", "Placed terminal"),
                    ("storage", "block_entity", "Attached storage"))]
    modules = [ProductionModule(row["entity_id"], row["kind"], {}) for row in entities]
    facts = [ImplementationFact("terminal.exists", FactType.BLOCK_EXISTS, "terminal", parent_requirement="r"),
             ImplementationFact("storage.exists", FactType.BLOCK_ENTITY_EXISTS, "storage", parent_requirement="r")]
    design = {"_content_entities": entities, "_content_relations": [],
              "_implementation_facts": [f.to_dict() for f in facts],
              "modules": [{"module_id": m.module_id, "kind": m.kind, "config": m.config,
                           "depends_on": [], "required_gates": []} for m in modules],
              "_relation_audit": "obsolete-audit"}
    original = Plan(design, quote, {"requirements": [{"requirement_id": "r", "statement": quote}]})
    monkeypatch.setattr(parallel, "deterministic_model_map", lambda _r, ids, fn, **kw: [fn(i) for i in ids])
    def select(*args, **kw):
        selection = kw["selector_context"]["physical_host_selection"]
        return {"blocks": {row["entity_id"]: row["entity_id"] == "terminal"
                           for row in selection["candidate_blocks"]},
                "witness": next(iter(selection["witnesses"]))}
    monkeypatch.setattr(runtime, "_relation_selector", select)
    restored = restore_saved_content_relations(object(), original).content_design
    assert design["_content_relations"] == []
    assert restored["_relation_audit"] == audit_identity(restored)
    assert not needs_relation_audit(restored)
    assert resolve_block_entity_owners([ImplementationFact.from_dict(f) for f in restored["_implementation_facts"]]) == {
        "storage": "terminal"}
