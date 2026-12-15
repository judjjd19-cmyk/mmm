"""Verify relation selection -> facts -> registered factories -> timer source identity."""
import hashlib

import pytest

from minecraft_mod_ai import design_record_runtime as runtime
from minecraft_mod_ai.artifact_expansion import expand_facts_to_jobs
from minecraft_mod_ai.block_entity_owner_binding import resolve_block_entity_host_sets, lower_bound_block_factory
from minecraft_mod_ai.content_design_graph import _lower_content_relations
from minecraft_mod_ai.content_relation_adjudication import add_block_entity_host_candidates, review_source_edges
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.host_timed_block_operation import materialized_timer_owners
from minecraft_mod_ai.implementation_fact import FactType, ImplementationFact


def _graph(monkeypatch):
    entities = {name: {"entity_id": name, "kind": kind, "role": role} for name, kind, role in (
        ("press", "block", "A work station"), ("bench", "block", "Alternative work station"),
        ("panel", "block", "Decorative panel"), ("work_storage", "block_entity", "Storage attached to press and bench"))}
    quote = "The press and bench share the work storage block entity type."
    pairs = {("work_storage", name): {"requirements": [{"requirement_id": "r", "requirement": quote}]}
             for name in ("press", "bench", "panel")}
    def choose(*args, **kw):
        return {row["candidate_id"]: ("physical_attachment:" + next(iter(row["evidence"]))
                if row["target_id"] != "panel" else "not_required")
                for row in kw["selector_context"]["edge_adjudication"]}
    monkeypatch.setattr(runtime, "_relation_selector", choose)
    edges = review_source_edges(object(), {}, {}, add_block_entity_host_candidates([], entities),
                                entities=entities, pair_contexts=pairs)
    assert {r["target_id"] for r in edges} == {"bench", "press"}
    assert all(r["relation_evidence"]["attachment"] == "physical_block_entity_host" for r in edges)
    kinds = {name: FactType.BLOCK_ENTITY_EXISTS if row["kind"] == "block_entity" else FactType.BLOCK_EXISTS
             for name, row in entities.items()}
    facts = [ImplementationFact(name + ".exists", kind, name, parent_requirement="r") for name, kind in kinds.items()]
    modules = [ProductionModule(name, row["kind"], {}) for name, row in entities.items()]
    _lower_content_relations(modules, facts, [{**r, "parent_requirement": "r"} for r in edges], kinds)
    return facts


def test_selected_host_set_reaches_all_registration_jobs_and_timer(tmp_path, monkeypatch):
    facts = _graph(monkeypatch)
    assert resolve_block_entity_host_sets(facts) == {"work_storage": ("bench", "press")}
    jobs = expand_facts_to_jobs(facts, mod_id="testmod", package_name="example.testmod",
                                version_context=host_target("26.2").version_context)
    registries = {j.owner_module: j for j in jobs if j.template_id == "fabric/block/register_basic"}
    assert registries["bench"].deterministic_inputs["bound_block_factory"].endswith(".createBoundBlock0")
    assert registries["press"].deterministic_inputs["bound_block_factory"].endswith(".createBoundBlock1")
    assert "bound_block_factory" not in registries["panel"].deterministic_inputs
    for subject in ("bench", "press"):
        assert "work_storage.block_entity_registry_artifact" in registries[subject].requires
        fragment = f"new Block(BlockBehaviour.Properties.of().setId(ModBlockIds.{subject.upper()}_KEY));"
        assert lower_bound_block_factory(fragment, subject.upper(),
            registries[subject].deterministic_inputs["bound_block_factory"]).endswith(fragment[len("new Block"):])
    owner = next(j for j in jobs if j.canonical_leaf == "minecraft/block_entity/registry")
    spec = owner.deterministic_inputs["_canonical_inputs"]["block_entity_registry_input"]
    source = spec["render_mold"]
    assert "GeneratedBlockEntity::new, BLOCK_0, BLOCK_1).build()" in source
    assert 'Bound block was not registered: testmod:bench' in source
    assert 'Bound block was not registered: testmod:press' in source
    assert "BLOCK = Registry.register" not in source
    path = tmp_path / spec["target_path"]
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    context = {"project_root": str(tmp_path), "target": {"minecraft_version": "26.2"},
               "host_verified_prerequisite_api": [{"authority": "materialized_prerequisite_declarations",
                "path": spec["target_path"], "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}]}
    timer_owner, = materialized_timer_owners(context).values()
    assert timer_owner["block_ids"] == ["testmod:bench", "testmod:press"]
    path.write_text(source.replace("BLOCK_0, BLOCK_1).build()", "BLOCK_0).build()"), encoding="utf-8")
    context["host_verified_prerequisite_api"][0]["source_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert materialized_timer_owners(context) == {}


def test_multiple_hosts_require_each_proof_and_reject_factory_collision(monkeypatch):
    from dataclasses import replace
    facts = _graph(monkeypatch)
    one = next(f for f in facts if f.fact_type == FactType.CONTENT_RELATION)
    changed = [replace(f, value={"relation": "requires"}) if f is one else f for f in facts]
    with pytest.raises(ValueError, match="BLOCK_ENTITY_ATTACHMENT_AMBIGUOUS"):
        resolve_block_entity_host_sets(changed)
    another = [*facts, ImplementationFact("other.exists", FactType.BLOCK_ENTITY_EXISTS, "other"),
               ImplementationFact("other.requires.bench", FactType.CONTENT_RELATION, "other", "bench", {"relation": "requires"})]
    with pytest.raises(ValueError, match="BLOCK_ENTITY_BLOCK_FACTORY_CONFLICT"):
        resolve_block_entity_host_sets(another)


@pytest.mark.parametrize('mode,hosts,accepted', [
    ('existing_blocks', ['bench', 'press'], True),
    ('owned_block', [], True),
    ('unresolved', [], False),
    ('owned_block', ['press'], True),
])
def test_empty_edge_adjudication_requires_separate_physical_owner_decision(monkeypatch, mode, hosts, accepted):
    from copy import deepcopy
    from minecraft_mod_ai.content_relation_adjudication import recover_missing_physical_hosts
    entities = {
        'storage': {'entity_id': 'storage', 'kind': 'block_entity',
                    'role': 'Registered shared storage type', 'requirement_refs': ['r']},
        **{name: {'entity_id': name, 'kind': 'block', 'role': 'Placed station',
                   'requirement_refs': ['r']} for name in ('bench', 'press')},
    }
    pairs = {('storage', name): {'requirements': [{'requirement_id': 'r',
             'requirement': 'The registered storage attaches to the placed station.'}]}
             for name in ('bench', 'press')}
    candidates = add_block_entity_host_candidates([], entities)
    before = deepcopy((entities, candidates, pairs))
    calls = []

    def choose(*args, **kw):
        payload = kw['selector_context']['physical_host_selection']
        calls.append(payload)
        assert {row['entity_id'] for row in payload['candidate_blocks']} == {'bench', 'press'}
        assert payload['type']['entity_id'] == 'storage'
        from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
        assert_atomic_model_schema(kw["response_schema"], surface="physical-host-set")
        props = kw["response_schema"]["properties"]
        witness = next(iter(payload['witnesses']))
        if "blocks" in props:
            return {'blocks': {key: key in hosts for key in props["blocks"]["properties"]},
                    'witness': witness}
        return {'disposition': mode, 'witness': witness}

    monkeypatch.setattr(runtime, '_relation_selector', choose)
    if not accepted:
        with pytest.raises(ValueError, match='BLOCK_ENTITY_HOST_SET_UNRESOLVED'):
            recover_missing_physical_hosts(object(), {}, {}, [], candidates,
                                           entities=entities, pair_contexts=pairs)
    else:
        edges, contracts = recover_missing_physical_hosts(object(), {}, {}, [], candidates,
                                                         entities=entities, pair_contexts=pairs)
        assert {r['target_id'] for r in edges} == set(hosts)
        assert all(r['relation_evidence']['attachment'] == 'physical_block_entity_host' for r in edges)
        assert contracts['storage']['mode'] == ("existing_blocks" if hosts else mode)
        assert contracts['storage']['blocks'] == sorted(hosts)
    assert len(calls) == (1 if hosts else 2)
    assert (entities, candidates, pairs) == before


@pytest.mark.parametrize("mode,hosts", [("existing_blocks", ["bench", "press"]),
                                        ("existing_blocks", ["press"]),
                                        ("owned_block", []), ("unresolved", [])])
def test_partial_host_projection_is_replaced_by_complete_selection(monkeypatch, mode, hosts):
    from copy import deepcopy
    from minecraft_mod_ai.content_relation_adjudication import recover_missing_physical_hosts
    entities = {
        "storage": {"entity_id": "storage", "kind": "block_entity", "role": "Shared storage",
                    "requirement_refs": ["r"]},
        **{name: {"entity_id": name, "kind": "block", "role": "Station", "requirement_refs": ["r"]}
           for name in ("bench", "press", "panel")},
    }
    candidates = add_block_entity_host_candidates([], entities)
    pairs = {("storage", name): {"requirements": [{"requirement_id": "r", "requirement":
              "Storage may attach to the press and bench; the panel is decorative."}]}
             for name in ("bench", "press", "panel")}
    prior = [{"source_id": "storage", "target_id": "bench", "relation_type": "requires"},
             {"source_id": "press", "target_id": "panel", "relation_type": "requires"}]
    before = deepcopy(prior)
    calls = []

    def choose(*args, **kwargs):
        selection = kwargs["selector_context"]["physical_host_selection"]
        calls.append(selection)
        assert {row["entity_id"] for row in selection["candidate_blocks"]} == {"bench", "press", "panel"}
        from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
        assert_atomic_model_schema(kwargs["response_schema"], surface="physical-host-set")
        props = kwargs["response_schema"]["properties"]
        witness = next(iter(selection["witnesses"]))
        if "blocks" in props:
            return {"blocks": {key: key in hosts for key in props["blocks"]["properties"]},
                    "witness": witness}
        return {"disposition": mode, "witness": witness}

    monkeypatch.setattr(runtime, "_relation_selector", choose)
    args = (object(), {}, {}, prior, candidates)
    kwargs = {"entities": entities, "pair_contexts": pairs}
    if mode == "unresolved":
        with pytest.raises(ValueError, match="BLOCK_ENTITY_HOST_SET_UNRESOLVED"):
            recover_missing_physical_hosts(*args, **kwargs)
    else:
        edges, contracts = recover_missing_physical_hosts(*args, **kwargs)
        assert edges[0] == prior[1]
        assert {row["target_id"] for row in edges[1:]} == set(hosts)
        assert all(row["relation_evidence"]["attachment"] == "physical_block_entity_host" for row in edges[1:])
        assert contracts["storage"]["blocks"] == sorted(hosts)
    assert len(calls) == (1 if hosts else 2)
    assert prior == before


@pytest.mark.parametrize("mode", ["owned_block", "unresolved"])
def test_zero_block_candidates_still_require_owned_host_decision(monkeypatch, mode):
    from minecraft_mod_ai.content_relation_adjudication import (
        needs_relation_audit, recover_missing_physical_hosts,
    )
    entities = {"storage": {"entity_id": "storage", "kind": "block_entity",
                            "role": "Placed storage", "requirement_refs": ["r"]}}
    normalized = {"requirements": [
        {"requirement_id": "r", "requirement": "A separate placeable storage object."},
        {"requirement_id": "other", "requirement": "Unrelated feature."},
    ]}
    assert needs_relation_audit({"_content_entities": list(entities.values())})
    calls = []

    def choose(*args, **kwargs):
        context = kwargs["selector_context"]["physical_host_selection"]
        assert context["candidate_blocks"] == []
        assert all(row["requirement_id"] == "r" for row in context["witnesses"].values())
        witness = next(iter(context["witnesses"]))
        properties = kwargs["response_schema"]["properties"]
        calls.append(properties)
        assert "blocks" not in properties, "empty membership is already known by the host"
        return {"disposition": mode, "witness": witness}

    monkeypatch.setattr(runtime, "_relation_selector", choose)
    args = (object(), {}, normalized, [], [])
    kwargs = {"entities": entities, "pair_contexts": {}}
    if mode == "unresolved":
        with pytest.raises(ValueError, match="BLOCK_ENTITY_HOST_SET_UNRESOLVED: storage"):
            recover_missing_physical_hosts(*args, **kwargs)
    else:
        edges, contracts = recover_missing_physical_hosts(*args, **kwargs)
        assert edges == []
        assert contracts["storage"]["mode"] == "owned_block"
        assert contracts["storage"]["blocks"] == []
    assert len(calls) == 1


def test_physical_preflight_never_runs_ordinary_resource_discovery(monkeypatch):
    entities = [{"entity_id": name, "kind": kind, "role": role, "requirement_refs": ["r"],
                 "implementation_obligations": [role]} for name, kind, role in (
        ("station", "block", "Placed station"),
        ("storage", "block_entity", "Attached storage"))]
    quote = "The placed station owns the attached storage."
    context = {"requirement": quote, "requirements": [{"requirement_id": "r", "requirement": quote}],
               "entity_ids": [e["entity_id"] for e in entities], "entities": entities,
               "physical_hosts_only": True, "require_explicit_physical_hosts": True}

    def select(*args, **kwargs):
        payload = kwargs["selector_context"]["physical_host_selection"]
        return {"blocks": {"station": True}, "witness": next(iter(payload["witnesses"]))}

    def unexpected(*args, **kwargs):
        pytest.fail("resource discovery ran before physical ownership was closed")

    monkeypatch.setattr(runtime, "_relation_selector", select)
    monkeypatch.setattr(runtime, "_resource_source_relations", unexpected)
    result, normalized = runtime._run_relations(object(), "design/content_relation", context, {}, None)
    assert [(e["source_id"], e["target_id"]) for e in result] == [("storage", "station")]
    assert normalized["_physical_host_contracts"]["storage"]["blocks"] == ["station"]
