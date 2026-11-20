"""Structural planner checks: source scope -> sparse DAG -> original validators."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest

from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.planning_detail_template import WORKSHEET_SECTIONS
from minecraft_mod_ai.planning_work_graph import (
    eligible_concerns, mandatory_concerns, author_feature_work_graph,
)
from minecraft_mod_ai import authored_structured_design as design


FEATURE = {
    "requirement_id": "req_source_owned",
    "statement": "The player may use a persistent interface and update a value.",
    "implementation_role": "gameplay",
    "source_span": {"text": "A player can use the UI to update stored game state."},
}


class GraphRouter:
    def __init__(self, concerns):
        self.concerns = concerns
        self.calls = 0

    def generate_text(self, role, messages, **kwargs):
        assert role == "planner"
        self.calls += 1
        schema = kwargs["response_schema"]
        assert set(schema["properties"]) == {"work_surfaces"}
        assert schema["additionalProperties"] is False
        assert "active_source_span" in messages[-1]["content"]
        return json.dumps({"work_surfaces": self.concerns})


def test_graph_derived_from_canonical_concern_catalog_without_magic_task_names():
    refs = eligible_concerns()
    assert refs
    assert len(set(refs)) == len(refs)
    for section in WORKSHEET_SECTIONS:
        assert any(ref.startswith(section + ".") for ref in refs)
    for role in ("gameplay", "interface", "infrastructure", "other"):
        assert mandatory_concerns(role) <= set(refs)


def test_graph_is_sparse_source_scoped_and_preserves_state_symbol_closure():
    router = GraphRouter([
        "state", "state_transitions", "interaction",
        "persistence",
    ])
    graph = author_feature_work_graph(
        router, "Create a mod with the supplied player action",
        feature=FEATURE,
    )
    assert router.calls == 1
    assert graph["state_model"]["variables"] == 1
    assert graph["state_model"]["transitions"] == 1
    assert graph["algorithm"]["steps"] == 1  # host gameplay execution role
    assert graph["resources_and_ui"]["interactions"] == 1
    assert graph["persistence"]["save_triggers"] == 1
    assert not any(graph["authority_and_network"].values())
    assert not any(graph["failure_and_limits"].values())
    assert all(
        graph[s][c] == 1
        for s, cs in {
            "behavior_contract": (
                "actors", "entry_conditions", "outputs", "success_postconditions",
            ),
            "integration": ("entry_points", "responsibilities"),
            "verification": ("success_cases",),
        }.items()
        for c in cs
    )
    assert sum(sum(x.values()) for x in graph.values()) < 22


def test_graph_rejects_unknown_concern_and_compacts_repeated_type_identity():
    with pytest.raises(Exception):
        author_feature_work_graph(
            GraphRouter(["not_a_surface"]), "Source-owned action",
            feature=FEATURE,
        )
    graph = author_feature_work_graph(
        GraphRouter(["branching", "branching"]),
        "Source-owned action", feature=FEATURE,
    )
    assert graph["algorithm"]["branches"] == 1
    assert sum(graph["algorithm"].values()) == 2  # steps + branch, once each


def test_graph_checkpoint_reuses_exact_source_scope_without_model_replay():
    class Checkpoint:
        def __init__(self): self.saved = None
        def load_request_design_stage(self, _feature, _shared, _stage, evidence):
            return deepcopy(self.saved[1]) if self.saved and self.saved[0] == evidence else None
        def save_request_design_stage(self, _feature, _shared, _stage, evidence, data):
            self.saved = (deepcopy(evidence), deepcopy(data))
    router = GraphRouter(["branching"])
    checkpoint = Checkpoint()
    first = author_feature_work_graph(
        router, "One gameplay feature", feature=FEATURE, checkpoint=checkpoint,
    )
    second = author_feature_work_graph(
        router, "One gameplay feature", feature=FEATURE, checkpoint=checkpoint,
    )
    assert first == second
    assert router.calls == 1


def test_scoped_author_visits_only_selected_dag_nodes(monkeypatch):
    router = GraphRouter(["state", "state_transitions", "interaction"])
    visited = []

    def authored_section(request, *, allow_parallel):
        visited.append((request.section, dict(request.record_counts)))
        assert len(request.chunks) < len(DETAIL_RECORDS[request.section]) * 4
        return {
            "specification": {
                **{concern: [] for concern in DETAIL_RECORDS[request.section]},
                "inapplicable_concerns": [],
            },
            "constraint_evidence_refs": [],
        }
    def forbidden(*_args, **_kwargs):
        raise AssertionError("old per-section cardinality model call ran")
    monkeypatch.setattr(design, "_author_section", authored_section)
    monkeypatch.setattr(design, "_generate_section_record_counts", forbidden)
    result = design.author_structured_sections(
        router, "A player can use the UI to update stored game state",
        feature=FEATURE,
    )
    sections = set(result)
    assert sections == {
        "behavior_contract", "state_model", "algorithm",
        "integration", "resources_and_ui", "verification",
    }
    assert not sections.intersection({
        "authority_and_network", "persistence", "failure_and_limits",
    })
    assert router.calls == 1
    assert len(visited) == len(sections)
    for section, counts in visited:
        assert sum(counts.values()) < len(counts) or len(counts) == 1
        if section == "state_model":
            assert counts["variables"] == 1
            assert counts["transitions"] == 1


def test_no_scope_keeps_existing_full_worksheet_contract(monkeypatch):
    visited = []
    monkeypatch.setattr(design, "_generate_section_record_counts",
                        lambda _router, _prompt, *, section, completed: {
                            concern: 0 for concern in DETAIL_RECORDS[section]
                        })
    def author(request, *, allow_parallel):
        visited.append(request.section)
        return {
            "specification": {
                **{concern: [] for concern in DETAIL_RECORDS[request.section]},
                "inapplicable_concerns": [],
            },
            "constraint_evidence_refs": [],
        }
    monkeypatch.setattr(design, "_author_section", author)
    from minecraft_mod_ai import source_transfer_intent
    monkeypatch.setattr(
        source_transfer_intent,
        "classify_source_transfer_intent",
        lambda *_args, **_kwargs: "not_a_state_transfer",
    )
    design.author_structured_sections(object(), "One source action", feature=None)
    assert set(visited) == set(WORKSHEET_SECTIONS)


def test_followup_feature_reuses_shared_state_without_inventing_second_declaration():
    graph = author_feature_work_graph(
        GraphRouter(["state"]), "Update existing state",
        feature=FEATURE,
        shared_state_variables=[{
            "name": "counter", "owner": "player", "type": "number",
            "default": "0", "domain": "nonnegative", "unit": "count",
        }],
    )
    assert graph["state_model"]["variables"] == 0
    assert graph["state_model"]["updates"] == 1


def test_adversarial_trace37_all_optional_choices_cannot_allocate_all_73_concerns():
    """On the exact failure shape, model-wide enthusiasm stays a finite seed."""
    from minecraft_mod_ai.planning_work_graph import _WORK_SURFACE_CONCERNS
    router = GraphRouter(list(_WORK_SURFACE_CONCERNS))
    graph = author_feature_work_graph(
        router, "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
        feature={"requirement_id": "crop", "statement": "Plant seasonal crops",
                 "implementation_role": "gameplay",
                 "source_span": {"text": "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."}},
    )
    assert router.calls == 1
    assert sum(sum(counts.values()) for counts in graph.values()) <= (
        len(mandatory_concerns("gameplay"))
        + sum(len(refs) for refs in _WORK_SURFACE_CONCERNS.values())
    )
    assert sum(sum(counts.values()) for counts in graph.values()) < 35
    assert graph["integration"]["initialization_order"] == 0
    assert graph["persistence"]["migration"] == 0
    assert graph["authority_and_network"]["invalid_packets"] == 0
