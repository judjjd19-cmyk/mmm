"""State ABI belongs to the host, including value types and declared names."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_production_state_compiler import _state_section

from minecraft_mod_ai.construction_source_repair import assemble_java_implementation
from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
from minecraft_mod_ai.production_state_compiler import render_production_state_java


def _source():
    variables = [
        {"name": name, "type": kind, "default": default, "owner": "server", "unit": "value", "domain": "test"}
        for name, kind, default in [
            ("credits", "long", "9"), ("count", "int", "7"), ("ready", "boolean", "true"),
            ("factor", "double", "2.5"), ("label", "string", "ready"),
        ]
    ]
    return render_production_state_java(_state_section(variables=variables), package_name="proof")


def test_host_generated_state_accessors_execute_with_exact_value_types(tmp_path):
    javac = shutil.which("javac")
    assert javac, "This regression requires an actual JDK compiler"
    state = tmp_path / "proof/AuthoredStateModel.java"
    state.parent.mkdir()
    state.write_text(_source(), encoding="utf-8")
    probe = state.with_name("StateProbe.java")
    probe.write_text('''package proof;
public class StateProbe {
    public static void main(String[] args) {
        long credits = AuthoredStateModel.readState_credits();
        int count = AuthoredStateModel.readState_count();
        boolean ready = AuthoredStateModel.readState_ready();
        double factor = AuthoredStateModel.readState_factor();
        String label = AuthoredStateModel.readState_label();
        if (credits != 9L || count != 7 || !ready || factor != 2.5d || !"ready".equals(label)) throw new AssertionError("defaults");
        AuthoredStateModel.writeState_credits(25L);
        java.util.Map<String, Object> context = new java.util.HashMap<>();
        context.put("credits", 41L);
        if (AuthoredStateModel.readState_credits(context) != 25L) throw new AssertionError("event input shadowed server state");
        if (AuthoredStateModel.readState_credits() != 25L) throw new AssertionError("read mutated state");
        AuthoredStateModel.writeState_credits(53L, context);
        if (AuthoredStateModel.readState_credits(context) != 53L || AuthoredStateModel.readState_credits() != 53L) throw new AssertionError("write context");
        if (((Number)context.get("credits")).longValue() != 41L) throw new AssertionError("input context mutated");
        AuthoredStateModel.setState("count", null);
        if (AuthoredStateModel.readState_count() != 7) throw new AssertionError("declared default");
        System.out.println("STATE_ACCESS_PASS");
    }
}
''', encoding="utf-8")
    compiled = subprocess.run([javac, "-proc:none", "-d", str(tmp_path), str(state), str(probe)], capture_output=True, text=True, timeout=30, check=False)
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run([str(Path(javac).with_name('java')), "-cp", str(tmp_path), "proof.StateProbe"], capture_output=True, text=True, timeout=30, check=False)
    assert executed.returncode == 0, executed.stderr
    assert "STATE_ACCESS_PASS" in executed.stdout


def _frame():
    from minecraft_mod_ai.host_typed_state_access import state_access_contract
    apis = [java_api_declarations(_source(), path="src/main/java/proof/AuthoredStateModel.java")]
    return {"kind": "method", "prefix": "private String handle() {\n", "suffix": "\n}",
            "host_state_access": state_access_contract(apis)}


def test_production_get_state_list_argument_is_rejected_before_compiler():
    # Exact failure shape from production-logs (19), not a fictitious new API.
    body = 'String selectedSection = AuthoredStateModel.getState("selected_section", java.util.List.of(player.getUUID().toString())); return selectedSection;'
    with pytest.raises(ValueError, match="JAVA_HOST_RAW_STATE_ACCESS") as caught:
        assemble_java_implementation(json.dumps({"implementation": body}), _frame())
    assert "readState_label" in str(caught.value)
    assert "selected_section" in str(caught.value)
    assert caught.value.failed_source


@pytest.mark.parametrize("call", ['clearScopedState()', 'exportState("label")', 'importState("label", "replacement")', 'defaultStateSnapshot("label", "replacement")'])
def test_persistence_lifecycle_cannot_be_called_by_a_generated_behavior(call):
    with pytest.raises(ValueError, match="JAVA_HOST_RAW_STATE_ACCESS"):
        assemble_java_implementation(json.dumps({"implementation": f"AuthoredStateModel.{call}; return null;"}), _frame())
def test_only_declared_typed_state_names_are_admitted():
    with pytest.raises(ValueError, match="JAVA_HOST_STATE_ACCESS_UNKNOWN"):
        assemble_java_implementation(json.dumps({"implementation": "return AuthoredStateModel.readState_selected_section();"}), _frame())
    body = 'String text = "AuthoredStateModel.getState(\\\"unused\\\")"; /* AuthoredStateModel.setState("x", null); */ return proof.AuthoredStateModel.readState_label();'
    assert "return proof.AuthoredStateModel.readState_label();" in assemble_java_implementation(json.dumps({"implementation": body}), _frame())


def test_host_prompt_exposes_typed_state_api_without_its_forbidden_raw_bridge(tmp_path, monkeypatch):
    from copy import deepcopy

    from test_construction_host_source import SPEC, _context

    from minecraft_mod_ai.construction_host_source import _build_host_java_prompt

    relative = "src/main/java/proof/AuthoredStateModel.java"
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(_source())
    evidence = {
        "target_api": [{"kind": "METHOD", "owner": "proof.AuthoredStateModel",
                        "name": "getState", "parameters": ["String"], "return_type": "Object"}],
        "source": [{"path": relative, "code": _source()}],
        "class_members": [{"verified_class": "proof.AuthoredStateModel", "members": [
            {"kind": "METHOD", "owner": "proof.AuthoredStateModel", "name": "getState"},
            {"kind": "METHOD", "owner": "proof.AuthoredStateModel", "name": "readState_credits"},
        ]}],
    }
    original = deepcopy(evidence)
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._evidence", lambda *a, **k: evidence)
    _, _, _, prompt, access = _build_host_java_prompt(
        None, SPEC, _context(tmp_path), package="example", name="Bridge", owner="example.Bridge",
        behaviors=[], source_context=[{"path": relative}],
    )
    exposed = json.dumps(prompt)
    assert "getState" not in exposed
    assert "setState" not in exposed
    assert "readState_credits" in exposed
    assert "writeState_credits" in exposed
    assert access[0]["owner"] == "proof.AuthoredStateModel"
    assert evidence == original


def test_method_references_cannot_bypass_state_contract():
    with pytest.raises(ValueError, match="JAVA_HOST_RAW_STATE_ACCESS"):
        assemble_java_implementation(json.dumps({"implementation": "java.util.function.Function<String, Object> read = AuthoredStateModel::getState; return null;"}), _frame())
    with pytest.raises(ValueError, match="JAVA_HOST_RAW_STATE_ACCESS"):
        assemble_java_implementation(json.dumps({"implementation": 'return proof /* qualifier */ . AuthoredStateModel.getState("label");'}), _frame())


def test_raw_state_transport_is_retired():
    from minecraft_mod_ai.model_router import ModelRouter
    assert not hasattr(ModelRouter, "generate_java_source")
    assert not hasattr(ModelRouter, "generate_source_member_candidate")


def test_accessor_identity_matches_existing_runtime_normalization():
    source = render_production_state_java(_state_section(variables=[{
        "name": " credits ", "type": " long ", "default": " 9 ",
        "owner": "server", "unit": "credits", "domain": "nonnegative",
    }]), package_name="proof")
    assert "long readState_credits()" in source
    assert 'Object value = getState("credits", context);' in source
    assert "readState_ credits" not in source


@pytest.mark.parametrize("side", ["COMMON", "CLIENT"])
def test_host_state_contract_reaches_generated_members_lifecycle_and_repair(tmp_path, monkeypatch, side):
    from test_construction_host_source import SPEC, Router, _context

    from minecraft_mod_ai.construction_host_source import compose_host_java_source

    state_path = "src/main/java/proof/AuthoredStateModel.java"
    state_file = tmp_path / state_path
    state_file.parent.mkdir(parents=True)
    state_file.write_text(_source(), encoding="utf-8")
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._evidence", lambda *a, **k: {})
    monkeypatch.setattr("minecraft_mod_ai.construction_coverage.record_authored_source_calls", lambda *a, **k: None)

    def compile_source(source, *a, **k):
        if "return missing;" in source or "missing();" in source:
            line = next(i for i, text in enumerate(source.splitlines(), 1) if "return missing;" in text or "missing();" in text)
            raise RuntimeError(f"Bridge.java:{line}: error: cannot find symbol")

    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._verify_full_source", compile_source)
    calls = []

    class StateFrameRouter(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if "implementation" not in parameters.get("properties", {}):
                return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)
            calls.append(data_name)
            payloads = [json.loads(row["content"]) for row in messages if row["role"] == "user"]
            assert any(
                entry.get("owner") == "proof.AuthoredStateModel"
                for task in payloads for entry in task.get("host_state_access", ())
            )
            if data_name.startswith("repair_"):
                signature = " ".join(str(task.get("current_member", "")) for task in payloads)
                body = 'System.out.println("repaired");' if "void " in signature else "return true;"
            elif "entrypoint" in data_name:
                body = "missing();"
            else:
                body = "return missing;"
            return {"implementation": body}
    context = _context(tmp_path)
    spec = {**SPEC, "side": side}
    prerequisites = [{"path": state_path}]
    java_sources = [state_file]
    if side == "CLIENT":
        # This isolated fixture supplies an actual, compilable interface ABI,
        # not a fabricated production Minecraft classpath.
        from minecraft_mod_ai import construction_author
        from minecraft_mod_ai.host_prerequisite_api import inspected_prerequisite_symbols
        interface_path = "src/client/java/net/fabricmc/api/ClientModInitializer.java"
        interface = tmp_path / interface_path
        interface.parent.mkdir(parents=True)
        interface.write_text(
            "package net.fabricmc.api; public interface ClientModInitializer {"
            " public void onInitializeClient(); }", encoding="utf-8")
        context["symbols"].update(inspected_prerequisite_symbols([
            java_api_declarations(interface.read_text(encoding="utf-8"), path=interface_path)
        ]))
        spec["target_path"] = "src/client/java/example/Bridge.java"
        java_sources.append(interface)

        def lifecycle_graph(_router, task, graph_context):
            assert task.owner_symbol == "example.Bridge#onInitializeClient()"
            writer = next(
                key for key, row in graph_context["symbols"].items()
                if row.get("owner") == "proof.AuthoredStateModel"
                and row.get("name") == "writeState_credits"
                and row.get("parameters") == ["long"]
            )
            calls.append("submit_java_entrypoint_source_typed_graph")
            nodes = [
                {"node_id": "credit", "op": "literal", "typed_result": "long",
                 "input_refs": [], "attributes": {"value": 25}},
                {"node_id": "write", "op": "call", "typed_result": "void",
                 "input_refs": ["credit"], "attributes": {"symbol_ref": writer}},
            ]
            graph_context["completion_validator"](nodes)
            return nodes

        # Replace only model graph decisions. Host scope, state binding,
        # rendering, validation and the final javac check remain active.
        monkeypatch.setattr(construction_author, "author_task_operations", lifecycle_graph)

    generated = compose_host_java_source(StateFrameRouter(), spec, context,
                                         package="example", name="Bridge", owner="example.Bridge",
                                         source_context=prerequisites)
    assert any(name.startswith("repair_") for name in calls)
    if side == "CLIENT":
        assert "submit_java_entrypoint_source_typed_graph" in calls
        assert "proof.AuthoredStateModel.writeState_credits(" in generated
    bridge = tmp_path / spec["target_path"]
    bridge.parent.mkdir(parents=True, exist_ok=True)
    bridge.write_text(generated, encoding="utf-8")
    javac = shutil.which("javac")
    assert javac, "This regression requires javac"
    compiled = subprocess.run(
        [javac, "-proc:none", "-d", str(tmp_path / "classes"),
         *(str(path) for path in java_sources), str(bridge)],
        capture_output=True, text=True, timeout=40, check=False,
    )
    assert compiled.returncode == 0, compiled.stderr



def test_scoped_typed_accessors_do_not_expose_contextless_calls(tmp_path):
    """Authoritative player/ship state requires its owner identity at the API."""
    source = render_production_state_java(_state_section(variables=[
        {"name": "hull", "type": "int", "default": "100",
         "owner": "ship", "unit": "hitpoints", "domain": "0..100"},
    ]), package_name="proof")
    assert "readState_hull(java.util.Map<String, Object> context)" in source
    assert "writeState_hull(int value, java.util.Map<String, Object> context)" in source
    assert "readState_hull()" not in source
    assert "writeState_hull(int value)" not in source

    javac = shutil.which("javac")
    if not javac:
        pytest.skip("JDK required")
    state = tmp_path / "AuthoredStateModel.java"
    state.write_text(source, encoding="utf-8")
    probe = tmp_path / "ScopedAccessorProbe.java"
    probe.write_text(r"""package proof;
public class ScopedAccessorProbe {
    public static void main(String[] args) {
        var a = java.util.Map.<String,Object>of("ship", "ship-1");
        var b = java.util.Map.<String,Object>of("ship", "ship-2");
        AuthoredStateModel.writeState_hull(80,a);
        if (AuthoredStateModel.readState_hull(a)!=80) throw new AssertionError();
        if (AuthoredStateModel.readState_hull(b)!=100) throw new AssertionError();
    }
}""", encoding="utf-8")
    built = subprocess.run(
        [javac, "-d", str(tmp_path), str(state), str(probe)],
        capture_output=True, text=True, timeout=40,
    )
    assert built.returncode == 0, built.stderr
    run = subprocess.run(
        [str(Path(javac).with_name("java")), "-cp", str(tmp_path),
         "proof.ScopedAccessorProbe"],
        capture_output=True, text=True, timeout=40,
    )
    assert run.returncode == 0, run.stderr
