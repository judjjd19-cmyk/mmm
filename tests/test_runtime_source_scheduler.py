"""Executing missing-producer DAGs, not merely labeling missing work."""
import shutil
import subprocess

import pytest

from minecraft_mod_ai.runtime_source_scheduler import (
    SourceWorkExecutionBlocked, execute_missing_runtime_producer,
    execute_source_work_dag,
)
from minecraft_mod_ai.runtime_source_graph import (
    RuntimeSourceWorkRequired, pending_runtime_source_work,
)
from minecraft_mod_ai.source_runtime_values import plan_runtime_value


class NeverInfer:
    def generate_structured_data(self, *args, **kwargs):
        raise AssertionError("host-owned source jobs must not invent APIs")


def _behavior():
    return {
        "behavior_id": "b-source", "requirement_id": "r-source",
        "source_quote": "Read the required live source value",
        "intent": "Observe live input before applying an effect",
        "runtime_state_reads": ["season_start_times"],
        "runtime_state_writes": [],
    }


def _callback():
    return [{"name": "world", "type": "example.World"}]


def _symbols():
    return {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "example.Calendar": {"kind": "CLASS", "owner": "example.Calendar"},
        "example.World#calendar": {
            "kind": "METHOD", "owner": "example.World", "access": 1,
            "name": "getSeasonCalendar", "return_type": "example.Calendar",
            "parameters": [],
        },
        "example.Calendar#starts": {
            "kind": "METHOD", "owner": "example.Calendar", "access": 1,
            "name": "getSeasonStartTimes", "return_type": "java.util.Map",
            "parameters": [],
        },
    }


def test_compose_new_live_producer_from_inspected_multihop_jvm_api():
    plan = plan_runtime_value(
        NeverInfer(), behavior=_behavior(), source_name="season_start_times",
        callback_params=_callback(), symbols=_symbols(), strict_source=True,
        required_java_type="java.util.Map")
    assert plan["java_type"] == "java.util.Map"
    assert plan["expression"] == "world.getSeasonCalendar().getSeasonStartTimes()"
    assert plan["provenance"] == "host_composed_inspected_source_unverified"
    assert plan["source_symbol_refs"] == [
        "example.World#calendar", "example.Calendar#starts"]
    receipts = plan["source_work_receipt"]["receipts"]
    assert [row["kind"] for row in receipts.values()] == [
        "occurrence_hook", "runtime_producer", "runtime_consumer"]
    assert all(row["runtime_verified"] is False for row in receipts.values())
    assert receipts[next(k for k in receipts if k.startswith(
        "runtime_producer:"))]["status"] == "source_materialized"


def test_compiler_repair_resumes_checked_producer_but_detects_api_drift():
    kwargs = {
        "router": NeverInfer(), "behavior": _behavior(),
        "source_name": "season_start_times", "callback_params": _callback(),
        "symbols": _symbols(), "strict_source": True,
        "required_java_type": "java.util.Map",
    }
    plan = plan_runtime_value(**kwargs)
    assert plan_runtime_value(**kwargs, prior_plan=plan)["expression"] == plan["expression"]
    stale = _symbols()
    stale.pop("example.Calendar#starts")
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(**{**kwargs, "symbols": stale}, prior_plan=plan)
    new = _symbols()
    new["example.Calendar#starts"] = {
        **new["example.Calendar#starts"], "name": "getOtherTimes"}
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(**{**kwargs, "symbols": new}, prior_plan=plan)


def test_scheduler_rejects_ambiguous_paths_missing_sources_and_guess_calls():
    symbols = _symbols()
    symbols["example.Calendar#other"] = {
        **symbols["example.Calendar#starts"], "name": "readSeasonStartTimes"}
    with pytest.raises(RuntimeSourceWorkRequired, match="PRODUCER_WORK_REQUIRED") as blocked:
        plan_runtime_value(
            NeverInfer(), behavior=_behavior(),
            source_name="season_start_times", callback_params=_callback(),
            symbols=symbols, strict_source=True, required_java_type="java.util.Map")
    assert blocked.value.graph["blocking_reason"] == "INSPECTED_PRODUCER_PATH_AMBIGUOUS"
    unverified = _symbols()
    unverified["example.Calendar#starts"]["access"] = 0
    with pytest.raises(RuntimeSourceWorkRequired) as blocked:
        plan_runtime_value(
            NeverInfer(), behavior=_behavior(),
            source_name="season_start_times", callback_params=_callback(),
            symbols=unverified, strict_source=True, required_java_type="java.util.Map")
    assert blocked.value.graph["blocking_reason"] == "INSPECTED_PRODUCER_PATH_NOT_MATERIALIZABLE"


def test_scheduler_topological_execution_and_receipt_replay():
    graph = pending_runtime_source_work(
        _behavior(), "season_start_times", required_java_type="java.util.Map",
        binding=None, inspected_callback=_callback(), source_record_refs=[])
    calls = []
    def task(row, previous):
        calls.append(row["kind"])
        return {"kind": row["kind"], "count": len(previous)}
    handlers = {name: task for name in (
        "occurrence_hook", "runtime_producer", "runtime_consumer")}
    first = execute_source_work_dag(graph, handlers)
    assert calls == ["occurrence_hook", "runtime_producer", "runtime_consumer"]
    again = execute_source_work_dag(graph, handlers, accepted=first["receipts"])
    assert again["receipts"] == first["receipts"]
    assert len(calls) == 3
    tampered = {k: dict(v) for k, v in first["receipts"].items()}
    producer = next(k for k in tampered if k.startswith("runtime_producer"))
    tampered[producer]["result"] = {"unverified": "changed"}
    third = execute_source_work_dag(graph, handlers, accepted=tampered)
    assert calls.count("runtime_producer") == 2
    assert third["receipts"][producer]["result"] == first["receipts"][producer]["result"]
    cyclic = dict(graph)
    cyclic["tasks"] = [dict(t) for t in graph["tasks"]]
    cyclic["tasks"][0]["depends_on"] = [cyclic["tasks"][2]["id"]]
    with pytest.raises(ValueError, match="DEPENDENCY_CYCLE_OR_UNKNOWN"):
        execute_source_work_dag(cyclic, handlers)


def test_produced_expression_is_real_java_and_tracks_changing_runtime_value(tmp_path):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed in this test process")
    plan = plan_runtime_value(
        NeverInfer(), behavior=_behavior(), source_name="season_start_times",
        callback_params=_callback(), symbols=_symbols(), strict_source=True,
        required_java_type="java.util.Map")
    sources = {
        "example/World.java": (
            "package example; public class World {"
            "private Calendar calendar = new Calendar();"
            "public Calendar getSeasonCalendar(){return calendar;} "
            "public void setStart(long v){calendar.start=v;}}"),
        "example/Calendar.java": (
            "package example; public class Calendar {"
            "public long start=3L; "
            "public java.util.Map<String,Long> getSeasonStartTimes() "
            "{return java.util.Map.of(\"start\", start);}}"),
        "example/Bridge.java": (
            "package example; public class Bridge {"
            "public java.util.Map produceRuntime(example.World world){"
            "return " + plan["expression"] + "; }}"),
        "example/Probe.java": (
            "package example; public class Probe {"
            "public static void main(String[] args){"
            "World w=new World();Bridge b=new Bridge();"
            "if(!b.produceRuntime(w).get(\"start\").equals(3L)) throw new AssertionError();"
            "w.setStart(19L);"
            "if(!b.produceRuntime(w).get(\"start\").equals(19L)) throw new AssertionError();"
            "}}"),
    }
    files = []
    for name, body in sources.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body.encode("utf-8"))
        files.append(str(target))
    result = subprocess.run(
        ["javac", "-proc:none", "-d", str(tmp_path), *files],
        capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(
        ["java", "-cp", str(tmp_path), "example.Probe"],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr



def test_materialized_global_state_getter_is_implemented_without_callback_api():
    """The source job creates a producer for state without any JVM receiver getter."""
    behavior = {
        "behavior_id": "b-g", "requirement_id": "r-g",
        "source_quote": "Read the canonical global state value",
        "intent": "Use the actual changing global state",
        "runtime_state_reads": ["progress_count"],
        "runtime_state_writes": [],
    }
    contracts = [{
        "owner": "example.AuthoredStateModel",
        "state_owners": {"progress_count": "global"},
        "methods": [
            {"name": "readState_progress_count",
             "signature": (
                 "public static synchronized long readState_progress_count() "
                 "{return current;}"
             )},
        ],
    }]
    result = plan_runtime_value(
        NeverInfer(), behavior=behavior, source_name="progress_count",
        callback_params=_callback(), symbols={
            "example.World": {"kind": "CLASS", "owner": "example.World"},
        }, required_java_type="long", strict_source=True,
        verified_state_access=contracts)
    assert result["expression"] == "example.AuthoredStateModel.readState_progress_count()"
    assert result["java_type"] == "long"
    assert result["source_symbol_refs"][0].startswith(
        "materialized:example.AuthoredStateModel#readState_progress_count")
    assert result["provenance"] == "host_composed_inspected_source_unverified"
    assert plan_runtime_value(
        NeverInfer(), behavior=behavior, source_name="progress_count",
        callback_params=_callback(), symbols={
            "example.World": {"kind": "CLASS", "owner": "example.World"},
        }, required_java_type="long", strict_source=True,
        verified_state_access=contracts, prior_plan=result)["expression"] == result["expression"]

    wrong = [{
        **contracts[0], "state_owners": {"progress_count": "player"}
    }]
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            NeverInfer(), behavior=behavior, source_name="progress_count",
            callback_params=_callback(), symbols={},
            required_java_type="long", strict_source=True,
            verified_state_access=wrong)


def test_global_state_producer_java_executes_live_state_updates(tmp_path):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed in this test process")
    contracts = [{
        "owner": "example.AuthoredStateModel",
        "state_owners": {"score": "server"},
        "methods": [
            {"name": "readState_score",
             "signature": (
                 "public static synchronized int readState_score() "
                 "{return current;}"
             )},
        ],
    }]
    behavior = {
        "behavior_id": "b-score", "requirement_id": "r-score",
        "source_quote": "Observe the authoritative score",
        "intent": "Observe actual server score",
        "runtime_state_reads": ["score"], "runtime_state_writes": [],
    }
    plan = plan_runtime_value(
        NeverInfer(), behavior=behavior, source_name="score",
        callback_params=_callback(), symbols={},
        required_java_type="int", strict_source=True,
        verified_state_access=contracts)
    sources = {
        "example/AuthoredStateModel.java": (
            "package example; public class AuthoredStateModel {"
            "private static int current=2;"
            "public static synchronized int readState_score(){return current;}"
            "public static void set(int v){current=v;}}"),
        "example/Consumer.java": (
            "package example; public class Consumer {"
            "public int value(World world){return "
            + plan["expression"] + ";}}"),
        "example/World.java": "package example; public class World {}",
        "example/Probe.java": (
            "package example; public class Probe {public static void main(String[] x) {"
            "Consumer c=new Consumer();World w=new World();"
            "if(c.value(w)!=2) throw new AssertionError();"
            "AuthoredStateModel.set(18);"
            "if(c.value(w)!=18) throw new AssertionError();"
            "}}"),
    }
    files = []
    for name, body in sources.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body.encode("utf-8"))
        files.append(str(target))
    result = subprocess.run(
        ["javac", "-proc:none", "-d", str(tmp_path), *files],
        text=True, capture_output=True, timeout=45)
    assert result.returncode == 0, result.stderr
    assert subprocess.run(
        ["java", "-cp", str(tmp_path), "example.Probe"],
        capture_output=True, text=True, timeout=20).returncode == 0



def test_producer_attestation_is_replayed_by_the_real_final_proof_gate():
    from copy import deepcopy
    from minecraft_mod_ai.runtime_source_scheduler import (
        verify_runtime_source_execution_receipt,
    )
    plan = plan_runtime_value(
        NeverInfer(), behavior=_behavior(), source_name="season_start_times",
        callback_params=_callback(), symbols=_symbols(), strict_source=True,
        required_java_type="java.util.Map")
    verify_runtime_source_execution_receipt(
        plan, behavior_id="b-source", source_name="season_start_times")
    tampered = deepcopy(plan)
    producer = next(key for key in tampered["source_work_receipt"]["receipts"]
                    if key.startswith("runtime_producer:"))
    tampered["source_work_receipt"]["receipts"][producer]["result"][
        "expression"] = "java.util.Map.of()"
    with pytest.raises(ValueError, match="SOURCE_WORK_EXECUTION_RECEIPT_INVALID"):
        verify_runtime_source_execution_receipt(
            tampered, behavior_id="b-source", source_name="season_start_times")
    unowned = deepcopy(plan)
    unowned["source_work_receipt"]["graph"]["source_name"] = "a_different_state"
    with pytest.raises(ValueError, match="SOURCE_WORK_EXECUTION_OWNER_DRIFT"):
        verify_runtime_source_execution_receipt(
            unowned, behavior_id="b-source", source_name="season_start_times")
