"""Approved dependency recovery, no prompt vocabulary or fake producer IDs."""
from types import SimpleNamespace

from minecraft_mod_ai.generation_source_recovery import (
    SourceDependencyFailure, failure_record, select_recovery_requests,
    invalidate_source_recovery, load_source_recovery_intents,
)
from minecraft_mod_ai.work_graph import WorkNode, WorkGraphPlan, DurableWorkLedger


def _plan():
    def node(key, deps=()):
        return WorkNode(key, "generate:content", key, deps,
                        {"members": [{"module_id": key}]})
    return WorkGraphPlan("test", "proposal", "graph", 3, (
        node("producer"), node("consumer", ("producer",)), node("independent")))


def test_missing_source_requeues_exact_producer_and_consumer(tmp_path, monkeypatch):
    import minecraft_mod_ai.generation_source_recovery as recovery
    plan = _plan()
    path = "src/main/java/example/Producer.java"
    monkeypatch.setattr(recovery, "_approved_java_jobs", lambda _, **kwargs: {
        "p": ("producer", path), "c": ("consumer", "src/main/java/example/Consumer.java"),
    })
    monkeypatch.setattr(recovery, "approved_source_job_edges", lambda _: {"p": set(), "c": {"p"}})
    ledger = DurableWorkLedger(tmp_path / "ledger.sqlite3", proposal_hash="proposal", graph_hash="graph")
    ledger.sync_plan(plan)
    ledger.begin("producer", worker_id="test")
    ledger.succeed("producer", {"status": "PASS"})
    ledger.begin("independent", worker_id="test")
    ledger.succeed("independent", {"status": "PASS"})
    ledger.begin("consumer", worker_id="test")
    ledger.fail("consumer", "missing")
    failure = SourceDependencyFailure("ARTIFACT_REQUIRED_JAVA_SOURCE_NOT_MATERIALIZED", path=path)
    failure.job_id = "c"
    requests = select_recovery_requests(plan, (), {"consumer": failure_record(failure)}, tmp_path)
    assert len(requests) == 1 and requests[0]["seed_node_id"] == "producer"
    impacted = invalidate_source_recovery(ledger, plan, requests)
    assert set(impacted) == {"producer", "consumer"}
    assert ledger.task("producer")["state"] == "pending"
    assert ledger.task("consumer")["state"] == "pending"
    assert ledger.task("independent")["state"] == "succeeded"
    assert load_source_recovery_intents(ledger)["p"]["source_path"] == path
    assert invalidate_source_recovery(ledger, plan, requests) == ()


def test_unapproved_or_present_dependency_is_never_repaired(tmp_path, monkeypatch):
    import minecraft_mod_ai.generation_source_recovery as recovery
    path = "src/main/java/example/Producer.java"
    monkeypatch.setattr(recovery, "_approved_java_jobs", lambda _, **kwargs: {
        "p": ("producer", path), "c": ("consumer", "src/main/java/example/Consumer.java"),
    })
    monkeypatch.setattr(recovery, "approved_source_job_edges", lambda _: {"p": set(), "c": {"p"}})
    plan = _plan()
    failure = SourceDependencyFailure("ARTIFACT_REQUIRED_JAVA_SOURCE_NOT_MATERIALIZED", path=path)
    failure.job_id = "c"
    assert select_recovery_requests(plan, (), {"independent": failure_record(failure)}, tmp_path) == []
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_text("changed")
    assert select_recovery_requests(plan, (), {"consumer": failure_record(failure)}, tmp_path) == []


def test_explicit_source_path_is_a_real_job_dependency(monkeypatch):
    import minecraft_mod_ai.generation_source_recovery as recovery
    import minecraft_mod_ai.task_template_catalog as catalog
    from minecraft_mod_ai.implementation_identity import ExecutorType
    path = "src/main/java/example/Producer.java"
    def job(job_id, spec, requires=(), produces=()):
        return SimpleNamespace(job_id=job_id, owner_module=job_id,
            executor_type=ExecutorType.PYTHON_GENERATOR, canonical_leaf="example",
            deterministic_inputs={"_canonical_inputs": spec},
            requires=requires, produces=produces)
    monkeypatch.setattr(catalog, "canonical_specification_input", lambda leaf, inputs: inputs)
    p = job("p", {"language": "java", "operation": "CREATE_FILE", "target_path": path})
    c = job("c", {"language": "java", "operation": "CREATE_FILE",
                  "target_path": "src/main/java/example/Consumer.java",
                  "bindings": {"required_content_source_paths_json": '["' + path + '"]'}})
    assert recovery.approved_source_job_edges([c, p]) == {"p": set(), "c": {"p"}}


def test_recovery_requires_actual_job_edge_and_accepts_noncreating_consumer(tmp_path, monkeypatch):
    import minecraft_mod_ai.generation_source_recovery as recovery
    import minecraft_mod_ai.task_template_catalog as catalog
    from minecraft_mod_ai.implementation_identity import ExecutorType
    path = "src/main/java/example/Producer.java"
    def job(job_id, module, target, operation, required=()):
        return SimpleNamespace(job_id=job_id, owner_module=module,
            executor_type=ExecutorType.PYTHON_GENERATOR, canonical_leaf="example",
            deterministic_inputs={"_canonical_inputs": {"language": "java",
                "target_path": target, "operation": operation,
                "bindings": {"required_content_source_paths_json": __import__("json").dumps(required)}}},
            requires=(), produces=())
    monkeypatch.setattr(catalog, "canonical_specification_input", lambda leaf, inputs: inputs)
    producer = job("p", "producer", path, "CREATE_FILE")
    consumer = job("c", "consumer", "src/main/java/example/Consumer.java",
                   "INSERT_MEMBER", [path])
    unrelated = job("c", "consumer", "src/main/java/example/Consumer.java", "INSERT_MEMBER")
    failure = SourceDependencyFailure("ARTIFACT_REQUIRED_JAVA_SOURCE_NOT_MATERIALIZED", path=path)
    failure.job_id = "c"
    failures = {"consumer": failure_record(failure)}
    assert select_recovery_requests(_plan(), [producer, unrelated], failures, tmp_path) == []
    result = select_recovery_requests(_plan(), [producer, consumer], failures, tmp_path)
    assert len(result) == 1 and result[0]["job_id"] == "p"


def test_recovery_rejects_own_required_source_before_execution(monkeypatch):
    import minecraft_mod_ai.generation_source_recovery as recovery
    import minecraft_mod_ai.task_template_catalog as catalog
    from minecraft_mod_ai.implementation_identity import ExecutorType
    import pytest
    path = "src/main/java/example/Self.java"
    monkeypatch.setattr(catalog, "canonical_specification_input", lambda leaf, inputs: inputs)
    job = SimpleNamespace(job_id="self", owner_module="m",
        executor_type=ExecutorType.PYTHON_GENERATOR, canonical_leaf="example",
        deterministic_inputs={"_canonical_inputs": {"language": "java",
            "operation": "CREATE_FILE", "target_path": path,
            "bindings": {"required_content_source_paths_json": __import__("json").dumps([path])}}},
        requires=(), produces=())
    with pytest.raises(ValueError, match="SOURCE_RECOVERY_SELF_DEPENDENCY"):
        recovery.approved_source_job_edges([job])


def test_member_recovery_is_bound_to_exact_approved_atom_and_keeps_other_failures(tmp_path, monkeypatch):
    import json
    import minecraft_mod_ai.task_template_catalog as catalog
    from minecraft_mod_ai.implementation_identity import ExecutorType
    from minecraft_mod_ai.generation_source_recovery import source_recovery_for_atom
    from minecraft_mod_ai.source_platform_member_units import source_platform_units

    monkeypatch.setattr(catalog, "canonical_specification_input", lambda leaf, inputs: inputs)
    records = [{"record_ref": "resources_and_ui.assets[0]",
                "record": {"purpose": "Define the values; Publish the values; Display the values",
                           "source_requirement_id": "r", "kind": "data"}}]
    units = source_platform_units(records, side="COMMON")
    a, b, c = [unit["source_platform_atomic"]["atomic_ref"] for unit in units]
    path = "src/main/java/example/Consumer.java"
    job = SimpleNamespace(job_id="c", owner_module="consumer",
        executor_type=ExecutorType.PYTHON_GENERATOR, canonical_leaf="example",
        deterministic_inputs={"_canonical_inputs": {"language": "java",
            "operation": "CREATE_FILE", "target_path": path, "side": "COMMON",
            "bindings": {"source_platform_records_json": json.dumps(records)}}},
        requires=(), produces=())
    plan = _plan()
    ledger = DurableWorkLedger(tmp_path / "ledger.sqlite3", proposal_hash="proposal", graph_hash="graph")
    ledger.sync_plan(plan)
    ledger.begin("producer", worker_id="test")
    ledger.succeed("producer", {"status": "PASS"})

    def request(ref, code, consumer=None):
        failure = SourceDependencyFailure(code, atomic_ref=ref,
                                          consumer_atomic_ref=consumer,
                                          detail="Exact failure for " + ref)
        failure.job_id = "c"
        return select_recovery_requests(plan, [job], {"consumer": failure_record(failure)}, tmp_path)

    assert request("invented[0]", "SOURCE_MEMBER_PRODUCER_UNRESOLVED") == []
    for ref, code in ((a, "SOURCE_STORAGE_POPULATION_UNRESOLVED"),
                      (b, "SOURCE_PRODUCER_ABI_UNRESOLVED")):
        ledger.begin("consumer", worker_id="test")
        ledger.fail("consumer", "unresolved")
        assert invalidate_source_recovery(ledger, plan, request(ref, code)) == ("consumer",)
    recovery = load_source_recovery_intents(ledger)["c"]
    assert source_recovery_for_atom(recovery, a)["code"] == "SOURCE_STORAGE_POPULATION_UNRESOLVED"
    assert source_recovery_for_atom(recovery, b)["code"] == "SOURCE_PRODUCER_ABI_UNRESOLVED"
    assert source_recovery_for_atom(recovery, "other") is None
    assert source_recovery_for_atom(recovery, a)["diagnostic"] == "Exact failure for " + a
    assert source_recovery_for_atom(recovery, b)["diagnostic"] == "Exact failure for " + b
    ledger.begin("consumer", worker_id="test")
    ledger.fail("consumer", "unresolved")
    assert request(a, "SOURCE_STORAGE_CONSUMER_UNCONNECTED") == []
    assert request(a, "SOURCE_STORAGE_CONSUMER_UNCONNECTED", "invented[0]") == []
    assert invalidate_source_recovery(
        ledger, plan, request(a, "SOURCE_STORAGE_CONSUMER_UNCONNECTED", b)) == ("consumer",)
    recovery = load_source_recovery_intents(ledger)["c"]
    producer = source_recovery_for_atom(recovery, a)
    assert producer["code"] == "SOURCE_STORAGE_CONSUMER_UNCONNECTED"
    assert producer["previous_failures"][0]["code"] == "SOURCE_STORAGE_POPULATION_UNRESOLVED"
    consumer = source_recovery_for_atom(recovery, b)
    assert consumer["producer_atomic_ref"] == a
    assert consumer["previous_failures"][0]["code"] == "SOURCE_PRODUCER_ABI_UNRESOLVED"
    ledger.begin("consumer", worker_id="test")
    ledger.fail("consumer", "same stage")
    assert not invalidate_source_recovery(
        ledger, plan, request(a, "SOURCE_STORAGE_CONSUMER_UNCONNECTED", b))
    assert not invalidate_source_recovery(
        ledger, plan, request(b, "SOURCE_MEMBER_PRODUCER_UNRESOLVED"))
    # A different approved consumer is a different connection failure.
    first = request(a, "SOURCE_STORAGE_CONSUMER_UNCONNECTED", b)
    second = request(a, "SOURCE_STORAGE_CONSUMER_UNCONNECTED", c)
    assert first[0]["fingerprint"] != second[0]["fingerprint"]
    assert invalidate_source_recovery(ledger, plan, second) == ("consumer",)
    ledger.begin("consumer", worker_id="test")
    ledger.fail("consumer", "terminal authoring failure")
    # Exhausted authoring never restarts the unchanged approved job.
    for code in ("SOURCE_MEMBER_EFFECT_AUTHORING_STALLED",
                 "SOURCE_MEMBER_RECOVERY_NO_PROGRESS",
                 "SOURCE_MEMBER_PRODUCER_UNRESOLVED"):
        assert request(b, code) == []
    assert not invalidate_source_recovery(ledger, plan, request(a, "SOURCE_STORAGE_CONSUMER_UNCONNECTED", c))


def test_source_diagnostic_is_bounded_and_survives_wrapped_failure():
    from minecraft_mod_ai.generation_source_recovery import source_recovery_for_atom
    failure = SourceDependencyFailure("SOURCE_MEMBER_PRODUCER_UNRESOLVED",
                                      atomic_ref="atom", detail="x" * 4000)
    failure.job_id = "approved"
    wrapper = RuntimeError("outer")
    wrapper.__cause__ = failure
    record = failure_record(wrapper)
    assert record["job_id"] == "approved"
    assert len(record["diagnostic"]) == 2048
    assert source_recovery_for_atom(record, "atom")["diagnostic"] == record["diagnostic"]
    assert source_recovery_for_atom(record, "different") is None
