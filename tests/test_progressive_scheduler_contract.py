"""First-feature cold-start scheduling is route- and dependency-aware."""
from __future__ import annotations

from minecraft_mod_ai.progressive_builds import select_first_native_feature
from minecraft_mod_ai.work_graph import _node


def _native(module_id: str, stage: str = "content", deps=("prepare-project",)):
    return _node(
        "generate-" + module_id,
        "generate:" + stage,
        deps,
        {
            "kind": "module-shard",
            "generation_stage": stage,
            "members": [{"module_id": module_id, "kind": "block", "config": {}}],
            "production_routes": [{
                "module_id": module_id, "kind": "block",
                "owner": "native_host", "stage": stage,
            }],
        },
    )


def _model_owner(module_id: str):
    return _node(
        "generate-" + module_id, "generate:content", ("prepare-project",),
        {
            "kind": "module-shard",
            "generation_stage": "content",
            "members": [{"module_id": module_id, "kind": "block", "config": {}}],
            "production_routes": [{
                "module_id": module_id, "kind": "block",
                "owner": "artifact_graph", "stage": "content",
            }],
        },
    )


def test_canonical_artifact_owner_is_llm_lane_not_cpu_even_for_block():
    native = _native("native")
    model = _model_owner("model")
    assert native.resource_class == "cpu_io"
    assert model.resource_class == "llm"


def test_missing_or_mixed_producer_routing_fails_closed_to_model_lane():
    base = {
        "kind": "module-shard",
        "generation_stage": "content",
        "members": [{"module_id": "a", "kind": "item", "config": {}}],
    }
    unknown = _node("unknown", "generate:content", (), base)
    assert unknown.resource_class == "llm"
    mixed = _node("mixed", "generate:content", (), {
        **base,
        "production_routes": [{"module_id": "different", "owner": "native_host"}],
    })
    assert mixed.resource_class == "llm"


def test_cold_start_prefers_ready_native_feature_not_model_or_research():
    native = _native("native")
    blocked = _native("blocked", deps=("generate-prerequisite",))
    model = _model_owner("model")
    research = _node(
        "generate-research", "generate:content", ("prepare-project",),
        {
            "kind": "module-shard",
            "generation_stage": "content",
            "members": [{
                "module_id": "research", "kind": "integration",
                "config": {"integration_type": "mmm_research_shard"},
            }],
            "production_routes": [{
                "module_id": "research", "owner": "native_host",
            }],
        },
    )
    nodes = [model, blocked, research, native]
    states = {
        "prepare-project": "succeeded",
        "generate-prerequisite": "pending",
        **{node.node_id: "pending" for node in nodes},
    }
    assert select_first_native_feature(nodes, states) == native.node_id
    states["generate-native"] = "succeeded"
    assert select_first_native_feature(nodes, states) is None


def test_cold_start_does_not_ignore_pending_dependencies():
    native = _native("native", deps=("generate-prerequisite",))
    states = {
        "generate-native": "pending",
        "generate-prerequisite": "pending",
    }
    assert select_first_native_feature([native], states) is None
    states["generate-prerequisite"] = "succeeded"
    assert select_first_native_feature([native], states) == "generate-native"


def test_generation_dependency_graph_is_the_only_sibling_cancellation_scope():
    from pathlib import Path

    import minecraft_mod_ai.complete_orchestrator as runner

    source = Path(runner.__file__).read_text()
    assert 'page_scope.note_failure' not in source, (
        "A content node's error must not stop unrelated registry pages."
    )
    assert 'ledger.raise_if_cancelled()' in source, "An explicit run cancellation must still be honored."
