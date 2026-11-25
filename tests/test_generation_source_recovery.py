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
    monkeypatch.setattr(recovery, "_approved_java_jobs", lambda _: {
        "p": ("producer", path), "c": ("consumer", "src/main/java/example/Consumer.java"),
    })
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
    monkeypatch.setattr(recovery, "_approved_java_jobs", lambda _: {
        "p": ("producer", path), "c": ("consumer", "src/main/java/example/Consumer.java"),
    })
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
