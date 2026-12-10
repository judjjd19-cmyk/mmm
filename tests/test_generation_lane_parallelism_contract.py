from __future__ import annotations

from types import SimpleNamespace

import pytest

import minecraft_mod_ai.complete_orchestrator as orchestrator_module
import minecraft_mod_ai.scheduler_parallel_safety_contract as safety
import minecraft_mod_ai.work_graph as work_graph_module
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.scale_policy import ScalePolicy

safety.install(
    work_graph_module=work_graph_module,
    orchestrator_module=orchestrator_module,
)


def _module_node(stage: str, members: list[dict], *, routes=None):
    return work_graph_module._node(
        f"generate-{stage}-test",
        f"generate:{stage}",
        ("prepare-project",),
        {
            "kind": "module-shard",
            "generation_stage": stage,
            "members": members,
            **({"production_routes": routes} if routes is not None else {}),
        },
    )


def test_deterministic_generation_domains_use_cpu_lane() -> None:
    content = _module_node(
        "content",
        [{"module_id": "ore", "kind": "block", "config": {}}],
        routes=[{"module_id": "ore", "owner": "native_host"}],
    )
    system = _module_node(
        "system",
        [{"module_id": "quests", "kind": "quest", "config": {}}],
    )
    entity = _module_node(
        "entity",
        [{"module_id": "warden", "kind": "entity", "config": {}}],
    )

    assert content.resource_class == "cpu_io"
    assert system.resource_class == "cpu_io"
    assert entity.resource_class == "cpu_io"


@pytest.mark.parametrize("routes", [
    None,
    [{"module_id": "ore", "owner": "artifact_graph"}],
    [{"module_id": "wrong_module", "owner": "native_host"}],
])
def test_content_without_exact_native_owner_stays_on_llm_lane(routes) -> None:
    content = _module_node("content", [{"module_id": "ore", "kind": "block", "config": {}}], routes=routes)
    assert content.resource_class == "llm"


def test_unknown_integration_is_rejected_before_generation() -> None:
    module = ProductionModule(
        module_id="third_party_bridge",
        kind="integration",
        config={"integration_type": "unknown_custom_bridge"},
    )
    with pytest.raises(work_graph_module.WorkGraphError, match="DETERMINISTIC_BACKEND_REQUIRED"):
        work_graph_module._module_stage(module)


def test_builtin_sidecar_integration_is_deterministic_cpu_work() -> None:
    module = ProductionModule(
        module_id="local_ai",
        kind="integration",
        config={"integration_type": "mmm_local_ai_sidecar"},
    )
    assert work_graph_module._module_stage(module) == "content"
    node = _module_node(
        "content",
        [
            {
                "module_id": "local_ai",
                "kind": "integration",
                "config": {"integration_type": "mmm_local_ai_sidecar"},
            }
        ],
        routes=[{"module_id": "local_ai", "owner": "native_host"}],
    )
    assert node.resource_class == "cpu_io"


def test_anchor_fencing_is_additive_to_fail_closed_stage_admission() -> None:
    assert not hasattr(safety, "_stage_write_lock")
    assert safety._SERIAL_CPU_STAGES == (
        "generate:content",
        "generate:system",
        "generate:entity",
        "generate:host",
    )


def test_custom_java_cannot_enter_generation_shards(monkeypatch) -> None:
    monkeypatch.setenv("MMM_LLAMA_ACTIVE_PARALLEL", "1")
    modules = tuple(
        ProductionModule(
            module_id=f"custom_{index}",
            kind="custom_java",
            config={"summary": f"custom {index}"},
        )
        for index in range(100)
    )
    policy = SimpleNamespace(entity_shard_size=24, java_shard_size=48)
    with pytest.raises(work_graph_module.WorkGraphError, match="DETERMINISTIC_BACKEND_REQUIRED"):
        list(work_graph_module._module_shards(modules, policy=policy))


def test_admitted_content_modules_retain_bounded_shards() -> None:
    modules = tuple(
        ProductionModule(module_id=f"block_{index}", kind="block", config={})
        for index in range(100)
    )
    policy = SimpleNamespace(entity_shard_size=24, java_shard_size=48)
    shards = list(work_graph_module._module_shards(modules, policy=policy))
    assert [stage for stage, _ in shards] == ["content", "content", "content"]
    assert [len(members) for _, members in shards] == [48, 48, 4]


def test_entities_use_small_pipeline_shards(monkeypatch) -> None:
    monkeypatch.delenv("MMM_ENTITY_PIPELINE_SHARD_SIZE", raising=False)
    modules = tuple(
        ProductionModule(
            module_id=f"entity_{index}",
            kind="entity",
            config={},
        )
        for index in range(5)
    )
    shards = list(work_graph_module._module_shards(modules, policy=ScalePolicy()))
    assert [stage for stage, _ in shards] == ["entity", "entity", "entity"]
    assert [len(members) for _, members in shards] == [2, 2, 1]


def test_artifact_graph_feature_dependencies_are_not_coalesced_without_progressive_builds(monkeypatch):
    """A later feature must see the prior committed Java source on every run path."""
    monkeypatch.setenv("MMM_PROGRESSIVE_BUILDS", "0")
    features = tuple(
        ProductionModule(
            module_id=f"feature_{i}", kind="integration",
            config={"integration_type": "artifact_graph_owned"},
            depends_on=(f"feature_{i-1}",) if i else (),
        )
        for i in range(3)
    )
    shards = list(work_graph_module._module_shards(
        features, policy=SimpleNamespace(java_shard_size=48, entity_shard_size=24),
        routes={feature.module_id: SimpleNamespace(stage="content", owner="artifact_graph")
                for feature in features},
    ))
    assert [stage for stage, _members in shards] == ["content"] * 3
    assert [[m.module_id for m in members] for _, members in shards] == [
        ["feature_0"], ["feature_1"], ["feature_2"],
    ]
