"""Cross-side work must not lose any original clause or duplicate authority."""
import json
from dataclasses import replace
from types import SimpleNamespace
import pytest
from minecraft_mod_ai.source_platform_partitions import (
    PARTITION_KEY, author_asset_partitions, record_digest,
)
from minecraft_mod_ai.source_platform_work import (
    source_platform_work, complete_source_record_refs, fully_routed_source_platform_refs,
)
from minecraft_mod_ai.source_platform_member_units import source_platform_units
from minecraft_mod_ai.host_version_catalog import host_target
from test_source_platform_production import _plan

def fixture():
    plan = _plan()
    record = plan.structured_sections["resources_and_ui"]["specification"]["assets"][0]
    record["purpose"] = "Store authoritative device data; display its live reading; bind the shared identity"
    ref = "resources_and_ui.assets[0]"
    partition = {"record_sha256": record_digest(record),
                 "routes": ["COMMON", "CLIENT", "COMMON_CLIENT"]}
    return replace(plan, content_design={PARTITION_KEY: {ref: partition}}), record, ref

def test_independent_execution_sides_have_lossless_original_source_and_complete_coverage():
    plan, record, ref = fixture()
    work = source_platform_work(plan, host_target("26.2"))
    selected = [row for row in work if row.record_ref == ref]
    assert [row.side for row in selected] == ["COMMON", "CLIENT"]
    assert all(row.record == record for row in selected)
    common, client = [source_platform_units([row.binding()], side=row.side) for row in selected]
    assert [row["source_platform_atomic"]["index"] for row in common] == [0, 2]
    assert [row["source_platform_atomic"]["index"] for row in client] == [1, 2]
    assert not {row["name"] for row in common} & {row["name"] for row in client}
    assert not {row["source_platform_atomic"]["atomic_ref"] for row in common} & {
        row["source_platform_atomic"]["atomic_ref"] for row in client}
    for row in common + client:
        atom = row["source_platform_atomic"]
        assert atom["source_text"] == record["purpose"][atom["start"]:atom["end"]]
        assert atom["execution_side"] in {"COMMON", "CLIENT"}
    assert ref in complete_source_record_refs(work)
    partial = [row for row in work if row is not selected[1]]
    assert ref not in complete_source_record_refs(partial)
    assert "resources_and_ui.assets" not in fully_routed_source_platform_refs(plan, partial)

def test_stale_record_or_wrong_side_cannot_replay_partition():
    plan, record, ref = fixture()
    work = source_platform_work(plan, host_target("26.2"))
    row = next(row for row in work if row.record_ref == ref and row.side == "CLIENT")
    with pytest.raises(ValueError, match="SIDE_MISMATCH"):
        source_platform_units([row.binding()], side="COMMON")
    plan.structured_sections["resources_and_ui"]["specification"]["assets"][0]["purpose"] += "; a new obligation"
    with pytest.raises(ValueError, match="PARTITION_INVALID"):
        source_platform_work(plan, host_target("26.2"))

def test_generic_planner_selects_each_exact_clause_and_reuses_only_current_manifest(monkeypatch):
    plan, record, ref = fixture()
    calls = []
    def choose(router, role, messages, **kwargs):
        task = json.loads(messages[-1]["content"])
        calls.append(task)
        return {"part0": "COMMON", "part1": "CLIENT", "part2": "COMMON_CLIENT"}
    monkeypatch.setattr("minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value", choose)
    router = SimpleNamespace(generate_text=lambda: None)
    partitions = author_asset_partitions(router, plan)
    assert partitions == plan.content_design[PARTITION_KEY]
    assert len(calls) == 1
    assert "".join(row["source_text"] for row in calls[0]["clauses"]) == record["purpose"]
    assert author_asset_partitions(router, plan, prior=partitions) == partitions
    assert len(calls) == 1

def test_split_asset_requires_both_real_backends(monkeypatch):
    plan, _, _ = fixture()
    monkeypatch.setattr("minecraft_mod_ai.source_platform_work._registered_source_job",
                        lambda context, leaf: leaf != "minecraft/screen/registration")
    with pytest.raises(ValueError, match="PARTITION_BACKEND_UNAVAILABLE"):
        source_platform_work(plan, host_target("26.2"))

def test_model_view_does_not_reassign_other_side_clauses():
    from minecraft_mod_ai.source_platform_partitions import source_partition_prompt_rows
    plan, original, ref = fixture()
    work = source_platform_work(plan, host_target("26.2"))
    common = next(row for row in work if row.record_ref == ref and row.side == "COMMON")
    client = next(row for row in work if row.record_ref == ref and row.side == "CLIENT")
    cv = source_partition_prompt_rows([common.binding()], side="COMMON")[0]
    uv = source_partition_prompt_rows([client.binding()], side="CLIENT")[0]
    assert "display its live reading" not in cv["record"]["purpose"]
    assert "Store authoritative device data" not in uv["record"]["purpose"]
    assert common.record == original == client.record

def test_split_record_reaches_both_real_artifact_jobs_and_client_waits_for_common():
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.task_template_catalog import canonical_specification_input
    from minecraft_mod_ai.artifact_job import validate_artifact_job_graph
    plan, original, ref = fixture()
    adapter = host_target("26.2")
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=adapter, mod_id="tankdemo", package_name="test.tank",
        content_modules=(), content_jobs=(), platform_work=source_platform_work(plan, adapter))
    validate_artifact_job_graph(jobs, module_ids=[m.module_id for m in modules])
    specs = [(job, canonical_specification_input(job.canonical_leaf,
                 job.deterministic_inputs["_canonical_inputs"])) for job in jobs]
    common_job, common_spec = next((job, spec) for job, spec in specs if spec["side"] == "COMMON")
    client_job, client_spec = next((job, spec) for job, spec in specs if spec["side"] == "CLIENT")
    assert set(common_job.produces) <= set(client_job.requires)
    assert common_job.owner_module in next(m.depends_on for m in modules if m.module_id == client_job.owner_module)
    for side, spec, expected in (("COMMON", common_spec, [0, 2]), ("CLIENT", client_spec, [1, 2])):
        rows = json.loads(spec["bindings"]["source_platform_records_json"])
        row = next(r for r in rows if r["record_ref"] == ref)
        assert row["record"] == original
        assert [u["source_platform_atomic"]["index"] for u in source_platform_units([row], side=side)] == expected


def test_sync_candidate_restores_exact_callback_plan_or_reauthorizes():
    from minecraft_mod_ai.incremental_java_pipeline import candidate_data, load_candidate
    from minecraft_mod_ai.source_sync_callback import sync_callback_name
    record = {"state": "pressure", "recipients": ["Gauge"], "trigger": "tick",
              "source_requirement_id": "req"}
    rows = [{"record_ref": "authority_and_network.synchronization[0]", "record": record}]
    spec = {"side": "COMMON", "bindings": {"request_feature_entrypoint": "test.Owner",
            "source_platform_records_json": json.dumps(rows)}}
    atom = source_platform_units(rows, side="COMMON")[0]["source_platform_atomic"]
    ref = atom["atomic_ref"]
    plan = {"atom": {**atom, "record": record}, "method": sync_callback_name(atom),
            "work": {"state_names": ["pressure"]}, "value_sources": {"pressure": {"expression": "read()"}}}
    source = "class Owner { void " + plan["method"] + "() {} }"
    pending = candidate_data(source, "javac diagnostic", {
        "engine": "host_members", "required_runtime_value_producers": {},
        "source_sync_callback_plans": {ref: plan}})
    state = {}
    assert load_candidate(pending, state, True, spec=spec)
    assert state["source_sync_callback_plans"] == {ref: plan}
    missing = dict(pending)
    missing.pop("source_sync_callback_plans_json")
    assert load_candidate(missing, state, True, spec=spec) == {}
    assert "source_sync_callback_plans" not in state
    invalid = dict(pending, source_sync_callback_plans_json=json.dumps({}))
    with pytest.raises(ValueError, match="MANIFEST_COVERAGE_DRIFT"):
        load_candidate(invalid, {}, True, spec=spec)


def test_saved_common_work_can_split_without_reasking_the_ui_read(monkeypatch):
    from minecraft_mod_ai.source_cross_side_reads import _catalogue, _digest

    plan, _, ref = fixture()
    record = plan.structured_sections["resources_and_ui"]["specification"]["assets"][0]
    record["purpose"] = "Authoritative device registry, update the live value; UI reads the value."
    split = record["purpose"].index(",") + 1
    common_end = record["purpose"].index(";") + 1
    snapshot = {"mode": "operation", "fields": [],
                "source_sha256": _digest(record["purpose"][common_end:])}
    catalogue_hash = _digest(_catalogue(plan.structured_sections))
    prior = {ref: {"record_sha256": record_digest(record), "routes": ["COMMON", "COMMON_CLIENT"],
                  "read_bindings": {"catalogue_sha256": catalogue_hash, "atoms": {"1": snapshot}}}}
    calls = []

    def choose(router, role, messages, **kwargs):
        clauses = json.loads(messages[-1]["content"])["clauses"]
        assert len(clauses) == 1
        assert clauses[0]["allowed_ends"] == [split, common_end]
        calls.append(clauses)
        return {"part0": [{"end": split, "side": "COMMON"},
                          {"end": common_end, "side": "COMMON"}]}

    monkeypatch.setattr("minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value", choose)
    router = SimpleNamespace(generate_text=lambda: None)
    updated = author_asset_partitions(router, plan, prior=prior)
    assert updated[ref]["routes"] == ["COMMON", "COMMON", "COMMON_CLIENT"]
    assert updated[ref]["read_bindings"]["atoms"] == {"2": snapshot}
    assert prior[ref]["read_bindings"]["atoms"] == {"1": snapshot}
    plan = replace(plan, content_design={PARTITION_KEY: updated})
    work = [row for row in source_platform_work(plan, host_target("26.2")) if row.record_ref == ref]
    common, client = [source_platform_units([row.binding()], side=row.side) for row in work]
    assert "".join(row["source_platform_atomic"]["source_text"] for row in common) == record["purpose"]
    assert client[0]["source_platform_atomic"]["source_text"] == record["purpose"][common_end:]
    assert author_asset_partitions(router, plan, prior=updated) == updated
    assert len(calls) == 1
