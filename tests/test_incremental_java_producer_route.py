"""Route genuine producer dependencies to host-owned member units."""
from __future__ import annotations

from minecraft_mod_ai.incremental_java_work_order import host_member_route_for_missing_producers
from minecraft_mod_ai.incremental_java_pipeline import compose_source, load_candidate


def _symbols():
    return {"net.minecraft.server.MinecraftServer": {
        "kind": "CLASS", "owner": "net.minecraft.server.MinecraftServer", "access": 1}}


def test_missing_original_occurrence_routes_to_source_site_compiler():
    graph = host_member_route_for_missing_producers(
        [{"behavior_id": "b1", "trigger": "Custom player input",
          "effects": "Move a block"}],
        {}, _symbols(), [],
    )
    assert graph and any(row["kind"] == "custom_event_source"
                         for row in graph["tasks"])


def test_missing_runtime_observation_is_a_separate_producer_job():
    graph = host_member_route_for_missing_producers(
        [{"behavior_id": "b2", "trigger": "On custom world action",
          "runtime_state_reads": ["server_time"],
          "effects": "Apply a custom condition"}],
        {"server_time": {"binding": "world_state", "observation": "server_time",
                         "semantic_status": "host_classified_unbound_read"}},
        _symbols(), [],
    )
    assert graph and any(row["kind"] == "runtime_producer"
                         for row in graph["tasks"])


def test_host_member_mode_bypasses_incremental_ast_ownership():
    called = []

    def legacy(router, spec, messages, **kwargs):
        context = kwargs["construction_context"]
        assert context["host_direct_feature_source"] is False
        called.append(context["host_source_owned"])
        return "class Generated {}"

    context = {
        "host_direct_feature_source": True, "host_source_owned": True,
        "incremental_state": {"engine": "host_members"},
    }
    result = compose_source(
        None, {}, [], source_context=[], construction_context=context,
        behaviors=[{"behavior_id": "b1"}], legacy_author=legacy,
    )
    assert result == "class Generated {}" and called == [True]
    assert load_candidate({"source": result, "diagnostic": "bad syntax"},
                          context["incremental_state"], True)["source"] == result
