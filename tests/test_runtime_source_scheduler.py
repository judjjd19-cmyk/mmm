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



def _install_producer_lowering_fixture(monkeypatch):
    # Isolate the source-ownership verifier from graph search. The fixture
    # supplies a lowered expression at the compiler boundary, and the real
    # producer validator still decides whether it can be published.
    def lower(router, messages, *, data_name, validate, **kwargs):
        expression = router.fixture_lowered_expression("coder", messages,
            data_name=data_name, parameters={})["expression"]
        validate(expression)
        return expression
    monkeypatch.setattr("minecraft_mod_ai.host_typed_callback.compile_standalone_value", lower)


def test_missing_domain_producer_is_actually_authored_as_one_checked_leaf(monkeypatch):
    _install_producer_lowering_fixture(monkeypatch)
    """No matching getter exists; a bounded author creates a new data producer."""
    class LocalAuthor:
        def __init__(self):
            self.calls = []
        def fixture_lowered_expression(self, role, messages, *, data_name, parameters):
            self.calls.append((role, data_name))
            assert role == "coder"
            assert data_name.startswith("runtime_producer_graph_")
            assert "example.World#getGameTime" in messages[-1]["content"]
            return {
                "expression": 'java.util.Map.of("phase", world.getGameTime() / 1000L)',
                "java_type": "java.util.Map",
            }
    router = LocalAuthor()
    behavior = {
        **_behavior(), "runtime_state_reads": ["phase_map"],
        "source_quote": "Read a dynamic phase map from the real game clock in 1000 tick intervals",
    }
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "example.World#getGameTime": {
            "kind": "METHOD", "owner": "example.World",
            "name": "getGameTime", "access": 1,
            "return_type": "long", "parameters": [],
        },
    }
    plan = plan_runtime_value(
        router, behavior=behavior, source_name="phase_map",
        callback_params=_callback(), symbols=symbols,
        required_java_type="java.util.Map", strict_source=True,
        allow_source_authoring=True)
    assert plan["expression"] == (
        'java.util.Map.of("phase", world.getGameTime() / 1000L)')
    assert plan["provenance"] == "host_authored_checked_source_unverified"
    assert plan["source_symbol_refs"] == ["example.World#getGameTime"]
    assert len(router.calls) == 1
    from minecraft_mod_ai.runtime_source_scheduler import (
        verify_runtime_source_execution_receipt,
    )
    verify_runtime_source_execution_receipt(
        plan, behavior_id="b-source", source_name="phase_map")


def test_atomic_source_author_rejects_model_hallucination_and_constant_data(monkeypatch):
    _install_producer_lowering_fixture(monkeypatch)
    class LocalAuthor:
        def __init__(self, expression):
            self.expression = expression
            self.calls = 0
        def fixture_lowered_expression(self, role, messages, *, data_name, parameters):
            self.calls += 1
            return {"expression": self.expression, "java_type": "java.util.Map"}

    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "real": {"kind": "METHOD", "owner": "example.World",
                 "name": "getGameTime", "access": 1,
                 "return_type": "long", "parameters": []},
    }
    for invalid in (
        'java.util.Map.of("phase", world.getInvented())',
        'java.util.Map.of("phase", 42L)',
        'java.util.Map.of("phase", world.getGameTime()); System.exit(0)',
    ):
        router = LocalAuthor(invalid)
        with pytest.raises(RuntimeSourceWorkRequired) as blocked:
            plan_runtime_value(
                router, behavior={**_behavior(), "runtime_state_reads": ["phase_map"],
                           "source_quote": "Derive phase map from actual game time"},
                source_name="phase_map", callback_params=_callback(),
                symbols=symbols, required_java_type="java.util.Map",
                strict_source=True, allow_source_authoring=True)
        assert router.calls == 1
        assert "SOURCE_AUTHORING_FAILED" in blocked.value.graph["blocking_reason"]


def test_authored_new_java_producer_compiles_and_reads_changing_source(tmp_path, monkeypatch):
    _install_producer_lowering_fixture(monkeypatch)
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed in this test process")
    class Author:
        def fixture_lowered_expression(self, role, messages, *, data_name, parameters):
            return {"expression": 'java.util.Map.of("phase", world.getGameTime() / 1000L)',
                    "java_type": "java.util.Map"}
    b = {**_behavior(), "runtime_state_reads": ["phase_map"],
         "source_quote": "Derive phase map from actual game time in 1000 tick intervals"}
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "gameClock": {"kind": "METHOD", "owner": "example.World",
                      "name": "getGameTime", "access": 1,
                      "return_type": "long", "parameters": []},
    }
    plan = plan_runtime_value(
        Author(), behavior=b, source_name="phase_map",
        callback_params=_callback(), symbols=symbols, strict_source=True,
        required_java_type="java.util.Map", allow_source_authoring=True)
    sources = {
        "example/World.java": (
            "package example; public class World {"
            "public long time; public long getGameTime() {return time;}}"),
        "example/NewProducer.java": (
            "package example; public class NewProducer {"
            "public java.util.Map value(World world) { return "
            + plan["expression"] + "; }}"),
        "example/Probe.java": (
            "package example; public class Probe {public static void main(String[] a) {"
            "World w=new World();NewProducer p=new NewProducer();"
            "w.time=100; if(!p.value(w).get(\"phase\").equals(0L)) "
            "throw new AssertionError();"
            "w.time=2800; if(!p.value(w).get(\"phase\").equals(2L)) "
            "throw new AssertionError();"
            "}}"),
    }
    files = []
    for name, source in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.encode("utf-8"))
        files.append(str(path))
    compiled = subprocess.run(
        ["javac", "-proc:none", "-d", str(tmp_path), *files],
        text=True, capture_output=True, timeout=45)
    assert compiled.returncode == 0, compiled.stderr
    execution = subprocess.run(
        ["java", "-cp", str(tmp_path), "example.Probe"],
        text=True, capture_output=True, timeout=20)
    assert execution.returncode == 0, execution.stderr



def test_failed_compiler_source_gets_one_new_atomic_checked_authoring_attempt(monkeypatch):
    _install_producer_lowering_fixture(monkeypatch)
    """A repair does not replay the same journaled source guess indefinitely."""
    class CorrectingAuthor:
        def __init__(self):
            self.calls = []
        def fixture_lowered_expression(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            expression = (
                'java.util.Map.of("phase", world.getGameTime())'
                if len(self.calls) == 1 else
                'java.util.Map.of("phase", world.getGameTime() / 10L)'
            )
            return {"expression": expression, "java_type": "java.util.Map"}
    router = CorrectingAuthor()
    b = {**_behavior(), "runtime_state_reads": ["phase_map"],
         "source_quote": "Derive phase map from actual game time at 10 tick intervals"}
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "clock": {
            "kind": "METHOD", "owner": "example.World", "access": 1,
            "name": "getGameTime", "return_type": "long", "parameters": [],
        },
    }
    kwargs = dict(
        router=router, behavior=b, source_name="phase_map",
        callback_params=_callback(), symbols=symbols,
        required_java_type="java.util.Map", strict_source=True,
        allow_source_authoring=True,
    )
    initial = plan_runtime_value(**kwargs)
    repaired = plan_runtime_value(
        **kwargs, prior_plan=initial,
        compiler_diagnostic="javac: checked producer expression failed")
    assert initial["expression"] != repaired["expression"]
    assert len(router.calls) == 2
    assert router.calls[0] != router.calls[1]
    assert "javac: checked" in repaired["source_work_receipt"]["graph"][
        "compiler_diagnostic"]
    with pytest.raises(RuntimeSourceWorkRequired, match="REPAIR_NO_SEMANTIC_PROGRESS") as blocked:
        plan_runtime_value(
            **kwargs, prior_plan=repaired,
            compiler_diagnostic="javac: source still invalid")
    assert len(router.calls) == 3
    assert blocked.value.graph["blocking_reason"] == "SOURCE_RUNTIME_REPAIR_NO_SEMANTIC_PROGRESS"
    assert blocked.value.graph["rejected_source_expression"] == repaired["expression"]
    assert blocked.value.graph["runtime_verified"] is False
    assert blocked.value.graph["tasks"][-1]["status"] == "blocked"



def test_pinned_original_source_symbol_is_not_replaced_by_another_valid_getter():
    """Compiler-valid APIs do not override an explicit immutable source owner."""
    base = dict(router=NeverInfer(), behavior=_behavior(),
                source_name="season_start_times",
                callback_params=_callback(), symbols=_symbols(),
                required_java_type="java.util.Map", strict_source=True)
    plan = plan_runtime_value(
        **base, binding={"verified_symbol_ref": "example.Calendar#starts"})
    assert plan["expression"] == "world.getSeasonCalendar().getSeasonStartTimes()"
    with pytest.raises(RuntimeSourceWorkRequired, match="PRODUCER_WORK_REQUIRED") as exc:
        plan_runtime_value(
            **base, binding={"verified_symbol_ref": "some.unrelated#source"})
    assert exc.value.graph["blocking_reason"] == (
        "VERIFIED_SOURCE_SYMBOL_REF_NOT_USED")


def test_live_producer_semantic_gate_refuses_unrelated_inspected_world_getters():
    from minecraft_mod_ai.runtime_source_scheduler import (
        _source_semantic_getters,
        _source_member_has_semantic_evidence,
    )
    getters = {
        ("world", "sea"): {"member": "getSeaLevel"},
        ("world", "sky"): {"member": "getSkyDarken"},
        ("world", "time"): {"member": "getGameTime"},
    }
    assert _source_semantic_getters(
        "season_start_times", getters,
        source_quote="계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
    ) == {}
    assert _source_semantic_getters(
        "game_time", getters
    ) == {("world", "time"): getters[("world", "time")]}
    assert _source_member_has_semantic_evidence(
        "phase_map", "getGameTime",
        "Derive a phase map from actual game time")
    assert not _source_member_has_semantic_evidence(
        "phase_map", "getSeaLevel",
        "Derive a phase map from actual game time")


def test_checked_live_factory_refuses_odd_map_arity_before_any_artifact_receipt(monkeypatch):
    _install_producer_lowering_fixture(monkeypatch)
    class InvalidFactory:
        def fixture_lowered_expression(self, role, messages, *, data_name, parameters):
            assert data_name.startswith("runtime_producer_graph_")
            return {
                "expression": (
                    "java.util.Map.of(world.getGameTime(), 1L, "
                    "2L, 3L, 4L)"
                ),
                "java_type": "java.util.Map",
            }

    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "clock": {
            "kind": "METHOD", "owner": "example.World",
            "name": "getGameTime", "access": 1,
            "return_type": "long", "parameters": [],
        },
    }
    with pytest.raises(RuntimeSourceWorkRequired) as blocked:
        plan_runtime_value(
            InvalidFactory(),
            behavior={**_behavior(),
                      "runtime_state_reads": ["phase_map"],
                      "source_quote": "Derive a phase map from real game time"},
            source_name="phase_map", callback_params=_callback(),
            symbols=symbols, required_java_type="java.util.Map",
            strict_source=True, allow_source_authoring=True,
        )
    assert "SOURCE_AUTHORING_FAILED" in blocked.value.graph["blocking_reason"]
    assert "SOURCE_AUTHOR_FACTORY_ARITY_INVALID" in blocked.value.graph["blocking_reason"]



def test_checked_live_producer_rejects_unstated_numeric_conversion_threshold(monkeypatch):
    _install_producer_lowering_fixture(monkeypatch)
    """Even an inspected getter cannot authorize an invented scale."""
    class Model:
        def fixture_lowered_expression(self, role, messages, *, data_name, parameters):
            assert data_name.startswith("runtime_producer_graph_")
            return {
                "expression": 'java.util.Map.of("phase", world.getGameTime() / 9000L)',
                "java_type": "java.util.Map",
            }

    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "clock": {"kind": "METHOD", "owner": "example.World",
                  "name": "getGameTime", "access": 1,
                  "return_type": "long", "parameters": []},
    }
    b = {**_behavior(), "runtime_state_reads": ["phase_map"],
         "source_quote": "Derive phase map from actual game time"}
    with pytest.raises(RuntimeSourceWorkRequired) as exc:
        plan_runtime_value(
            Model(), behavior=b, source_name="phase_map",
            callback_params=_callback(), symbols=symbols,
            required_java_type="java.util.Map", strict_source=True,
            allow_source_authoring=True)
    assert "SOURCE_AUTHOR_UNGROUNDED_NUMERIC_LITERAL" in (
        exc.value.graph["blocking_reason"])


def test_missing_source_uses_existing_materialized_java_getter_without_model_guess():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    source = (
        "package example; public final class CropCatalog {"
        "public static java.util.List<String> getAvailableCropList() "
        '{ return java.util.List.of("carrot", "potato"); } }'
    )
    page = java_api_declarations(
        source, path="src/main/java/example/CropCatalog.java",
    )
    behavior = {
        **_behavior(), "runtime_state_reads": ["available crop list"],
    }
    plan = plan_runtime_value(
        NeverInfer(), behavior=behavior, source_name="available crop list",
        callback_params=_callback(), symbols={}, strict_source=True,
        required_java_type="java.util.List",
        materialized_prerequisite_api=[page],
    )
    assert plan["expression"] == "example.CropCatalog.getAvailableCropList()"
    assert plan["java_type"] == "java.util.List"
    assert plan["source_symbol_refs"] == [
        "materialized:example.CropCatalog#getAvailableCropList()",
    ]
    assert plan["runtime_verified"] is False
    assert plan["source_work_receipt"]["graph"].get(
        "materialized_prerequisite_api_sha256",
    )


def test_previous_generated_java_body_change_invalidates_producer_receipt():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    def catalog(crop):
        return java_api_declarations(
            "package example; public final class CropCatalog {"
            "public static java.util.List<String> getAvailableCropList() "
            '{ return java.util.List.of("' + crop + '"); } }',
            path="src/main/java/example/CropCatalog.java",
        )
    args = {
        "router": NeverInfer(),
        "behavior": {**_behavior(), "runtime_state_reads": ["available crop list"]},
        "source_name": "available crop list", "callback_params": _callback(),
        "symbols": {}, "strict_source": True,
        "required_java_type": "java.util.List",
    }
    original = plan_runtime_value(**args, materialized_prerequisite_api=[
        catalog("carrot")])
    with pytest.raises(ValueError, match="REPAIR_MATERIALIZED_API_DRIFT"):
        plan_runtime_value(**args, prior_plan=original,
                           materialized_prerequisite_api=[catalog("potato")])


def test_untrusted_instance_or_unrelated_prerequisite_getters_do_not_bind():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    from minecraft_mod_ai.runtime_source_scheduler import (
        _materialized_prerequisite_source_candidates,
    )
    method_template = (
        "package example; public class Catalog {{"
        "public {modifier} java.util.List<String> {name}() "
        '{{ return java.util.List.of("carrot"); }} }}'
    )
    def page(modifier, name):
        return java_api_declarations(
            method_template.format(modifier=modifier, name=name),
            path="src/main/java/example/Catalog.java",
        )
    instance = page("", "getAvailableCropList")
    unrelated = page("static", "getPlayerHunger")
    trusted = page("static", "getAvailableCropList")
    assert _materialized_prerequisite_source_candidates(
        "available crop list", [instance], None) == []
    assert _materialized_prerequisite_source_candidates(
        "available crop list", [unrelated], None) == []
    assert _materialized_prerequisite_source_candidates(
        "available crop list",
        [{**trusted, "authority": "model_claim"}], None) == []
    assert _materialized_prerequisite_source_candidates(
        "available crop list",
        [{**trusted, "source_sha256": "bad"}], None) == []


def test_existing_java_prerequisite_producer_compiles_and_returns_real_data(tmp_path):
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK required")
    source = (
        "package example; public final class CropCatalog {"
        "public static java.util.List<String> getAvailableCropList() "
        '{ return java.util.List.of("carrot", "potato"); } }'
    )
    page = java_api_declarations(
        source, path="src/main/java/example/CropCatalog.java")
    behavior = {**_behavior(), "runtime_state_reads": ["available crop list"]}
    plan = plan_runtime_value(
        NeverInfer(), behavior=behavior, source_name="available crop list",
        callback_params=_callback(), symbols={}, strict_source=True,
        required_java_type="java.util.List",
        materialized_prerequisite_api=[page],
    )
    project = tmp_path / "example"
    project.mkdir()
    (project / "CropCatalog.java").write_text(source)
    (project / "Probe.java").write_text(
        "package example; public final class Probe {"
        "public static void main(String[] args) {"
        'if (!(' + plan["expression"] + ').contains("potato"))'
        ' throw new AssertionError(); } }'
    )
    compiled = subprocess.run(
        ["javac", "-d", str(tmp_path), str(project / "CropCatalog.java"),
         str(project / "Probe.java")],
        capture_output=True, text=True,
    )
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run(
        ["java", "-cp", str(tmp_path), "example.Probe"],
        capture_output=True, text=True,
    )
    assert executed.returncode == 0, executed.stderr


def test_no_argument_callback_can_consume_real_static_producer():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    import hashlib
    source = "package sample; public class Values { public static long getMetric(){ return 7L; } }"
    page = java_api_declarations(source, path="src/main/java/sample/Values.java")
    page["authority"] = "materialized_prerequisite_declarations"
    page["source_sha256"] = hashlib.sha256(source.encode()).hexdigest()
    behavior = {**_behavior(), "runtime_state_reads": ["metric"]}
    graph = pending_runtime_source_work(behavior, "metric", required_java_type="long",
        binding=None, inspected_callback=[], source_record_refs=[])
    result = execute_missing_runtime_producer(graph, callback_params=[], symbols={},
        materialized_prerequisite_api=[page], router=NeverInfer(), behavior=behavior)
    assert result["last_result"]["expression"] == "sample.Values.getMetric()"
    with pytest.raises(SourceWorkExecutionBlocked, match="OCCURRENCE_CALLBACK_ABI_NOT_SELECTED"):
        execute_missing_runtime_producer(graph, callback_params=_callback(), symbols={},
            materialized_prerequisite_api=[page], router=NeverInfer(), behavior=behavior)


def test_pinned_source_cannot_fall_through_to_new_producer_authoring(monkeypatch):
    import minecraft_mod_ai.runtime_registry_projection as projection
    monkeypatch.setattr(projection, "try_clock_registry_projection",
        lambda *a, **kw: pytest.fail("Must not author a substitute for a pinned source"))
    graph = pending_runtime_source_work(_behavior(), "missing", required_java_type=None,
        binding={"verified_symbol_ref":"unavailable"}, inspected_callback=_callback(),
        source_record_refs=[])
    with pytest.raises(SourceWorkExecutionBlocked, match="VERIFIED_SOURCE_SYMBOL_REF_NOT_USED"):
        execute_missing_runtime_producer(graph, callback_params=_callback(), symbols={},
            router=NeverInfer(), allow_source_authoring=True, behavior=_behavior())


def test_authenticated_but_divergent_consumer_result_is_rejected():
    from copy import deepcopy
    from minecraft_mod_ai.runtime_source_scheduler import (
        verify_runtime_source_execution_receipt,
    )
    plan = plan_runtime_value(
        NeverInfer(), behavior=_behavior(), source_name="season_start_times",
        callback_params=_callback(), symbols=_symbols(), strict_source=True,
        required_java_type="java.util.Map")
    execution = plan["source_work_receipt"]
    graph = execution["graph"]
    original = execution["receipts"]
    def recorded(task, dependencies):
        result = deepcopy(original[task["id"]]["result"])
        if task["kind"] == "runtime_consumer":
            result["expression"] = "java.util.Map.of()"
        return result
    plan["source_work_receipt"] = execute_source_work_dag(
        graph, {kind: recorded for kind in (
            "occurrence_hook", "runtime_producer", "runtime_consumer")})
    with pytest.raises(ValueError, match="SOURCE_WORK_EXECUTION_CONSUMER_DRIFT"):
        verify_runtime_source_execution_receipt(
            plan, behavior_id="b-source", source_name="season_start_times")


@pytest.mark.parametrize("has_rejected_candidate,expected_reason", [
    (True, "SOURCE_RUNTIME_REPAIR_NO_SEMANTIC_PROGRESS"),
    (False, "INSPECTED_PRODUCER_PATH_NOT_MATERIALIZABLE"),
])
def test_scheduler_does_not_reissue_a_compiler_rejected_producer(
    has_rejected_candidate, expected_reason,
):
    from copy import deepcopy

    graph = pending_runtime_source_work(
        _behavior(), "season_start_times", required_java_type="java.util.Map",
        binding=None, inspected_callback=_callback(), source_record_refs=[])
    graph["compiler_diagnostic"] = "rejected checked expression"
    graph["rejected_source_expression"] = "world.getSeasonCalendar().getSeasonStartTimes()"
    symbols = _symbols()
    if not has_rejected_candidate:
        del symbols["example.Calendar#starts"]
    original = deepcopy(graph)
    with pytest.raises(SourceWorkExecutionBlocked) as blocked:
        execute_missing_runtime_producer(graph, callback_params=_callback(), symbols=symbols)
    assert blocked.value.reason == expected_reason
    assert blocked.value.node == graph["tasks"][1]["id"]
    assert graph == original
    assert graph["runtime_verified"] is False
    assert graph["tasks"][-1]["status"] == "blocked"


def test_scheduler_can_select_fresh_inspected_path_after_rejection():
    graph = pending_runtime_source_work(
        _behavior(), "season_start_times", required_java_type="java.util.Map",
        binding=None, inspected_callback=_callback(), source_record_refs=[])
    graph["compiler_diagnostic"] = "rejected checked expression"
    graph["rejected_source_expression"] = "world.getSeasonCalendar().getSeasonStartTimes()"
    symbols = _symbols()
    symbols["example.Calendar#other"] = {
        **symbols["example.Calendar#starts"], "name": "readSeasonStartTimes"}
    result = execute_missing_runtime_producer(graph, callback_params=_callback(), symbols=symbols)
    assert result["last_result"]["expression"] == "world.getSeasonCalendar().readSeasonStartTimes()"
    assert result["runtime_verified"] is False


def test_direct_player_state_read_uses_actual_materialized_accessor():
    from minecraft_mod_ai.runtime_source_scheduler import _canonical_state_producer_candidates
    player = "net.minecraft.server.level.ServerPlayer"
    symbols = {
        player: {"kind": "CLASS", "owner": player, "access": 1},
        player + "#getUUID()": {"kind": "METHOD", "owner": player,
            "name": "getUUID", "access": 1, "parameters": [],
            "return_type": "java.util.UUID"},
        "java.util.UUID": {"kind": "CLASS", "owner": "java.util.UUID", "access": 1},
    }
    contracts = [{"owner": "example.State", "state_owners": {"score": "player"},
        "methods": [{"name": "readState_score", "signature":
            "public static int readState_score(java.util.Map<String,Object> context);"}]}]
    params = [{"name": "player", "type": player}]
    plan, = _canonical_state_producer_candidates("score", contracts, "int",
        callback_params=params, symbols=symbols)
    assert plan["expression"] == 'example.State.readState_score(java.util.Map.of("player", player.getUUID()))'
    assert plan["runtime_verified"] is False
    assert not _canonical_state_producer_candidates("score", contracts, "int",
        callback_params=params + [{"name": "other", "type": player}], symbols=symbols)
    assert not _canonical_state_producer_candidates("score", contracts, "int",
        callback_params=[], symbols=symbols)
