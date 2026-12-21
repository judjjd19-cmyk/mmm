"""Reuse checked source producers without a detached initialization command."""
import hashlib
import json
import shutil
import subprocess

import pytest

from minecraft_mod_ai.source_runtime_reuse import (
    alias_parts, connected_runtime_source_aliases, forward_expression,
    planned_runtime_binding_manifest, select_source_runtime_bindings,
    trace_runtime_source_output, verify_runtime_binding_manifest,
)
from minecraft_mod_ai.source_platform_member_units import (
    source_platform_units, verify_source_platform_source,
)
from minecraft_mod_ai.java_region_parser import _name, _parse

BEHAVIOR = "example.observation"
SUFFIX = hashlib.sha256(BEHAVIOR.encode()).hexdigest()[:20]
PRODUCER = "produceRuntime0123456789abcdef"
SOURCE_NAME = "current values"


def records():
    purpose = "Current values table"
    return [
        {"record_ref": "resources_and_ui.registries[0]", "record": {
            "identifier": "values", "purpose": purpose,
            "source_requirement_id": "req-1",
            "source_output": {"kind": "value_definition", "name": SOURCE_NAME,
                "java_type": "java.util.List",
                "definition_sha256": hashlib.sha256(purpose.encode()).hexdigest()}}},
    ]


def fixture(monkeypatch):
    from minecraft_mod_ai import runtime_source_scheduler
    # The producer executor's receipt verification has its own integration
    # suite. Here exercise its mandatory invocation and the distinct reuse
    # compiler, with a stub for that external source execution boundary.
    calls = []
    def verify(plan, *, behavior_id, source_name):
        calls.append((behavior_id, source_name))
    monkeypatch.setattr(runtime_source_scheduler,
                        "verify_runtime_source_execution_receipt", verify)
    fact = {"original_requirement_id": "req-1", "registry": records()[0]}
    plan = {"name": PRODUCER, "java_type": "java.util.List",
            "item_types": ["java.lang.Integer"],
            "expression": "java.util.List.of(world)",
            "clock_registry_projection": fact,
            "clock_registry_projection_sha256": "a" * 64}
    slots = {BEHAVIOR: [{"source_name": SOURCE_NAME, "plan": plan}]}
    events = {BEHAVIOR: {"parameters": ["int"], "return_type": "void"}}
    units = source_platform_units(records(), side="COMMON")
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Typed port identity requires no inference")
    heads = select_source_runtime_bindings(Router(), units, slots, events)
    # Actual callback parameter metadata derives the name "int" from
    # primitive spelling; KEYWORDS canonicalizes it to eventArg0.
    parameter = units[0]["host_source_runtime_binding"]["parameters"][0]["name"]
    plan["expression"] = "java.util.List.of(" + parameter + ")"
    for unit in units:
        unit["host_source_runtime_binding"]["expression"] = plan["expression"]
    assert calls == [(BEHAVIOR, SOURCE_NAME)]
    return units, plan, heads


def test_source_binding_never_offers_another_original_requirement(monkeypatch):
    units, plan, _ = fixture(monkeypatch)
    changed = records()
    changed[0]["record"]["source_requirement_id"] = "different"
    units = source_platform_units([changed[0]], side="COMMON")
    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("unrelated source must not be selectable")
    assert select_source_runtime_bindings(NoModel(), units,
        {BEHAVIOR: [{"source_name": SOURCE_NAME, "plan": plan}]},
        {BEHAVIOR: {"parameters": ["int"], "return_type": "void"}}) == {}
    assert "host_source_runtime_binding" not in units[0]


def make_java(units, plan, heads):
    from minecraft_mod_ai.first_pass_java_declarations import declaration_header
    alias_source = []
    for unit in units:
        b = unit["host_source_runtime_binding"]
        parts = alias_parts(b)
        expression = forward_expression(b["next_method"], parts["parameters"]) if b["next_method"] else plan["expression"]
        alias_source.append(declaration_header("method", unit["name"], parts)
                            + " { return " + expression + "; }")
    param = units[0]["host_source_runtime_binding"]["parameters"][0]["name"]
    outer = """
public class Generic {
    static final class Events {
        static java.util.function.IntConsumer callback;
        static void register(java.util.function.IntConsumer handler) { callback = handler; }
    }
    static java.util.List last;
    public void onInitialize() { this.registerBehaviorSUFFIX(); }
    private void registerBehaviorSUFFIX() { Events.register(this::handleBehaviorSUFFIX); }
    private void handleBehaviorSUFFIX(int ARG) {
        java.util.List value = this.PRODUCER(ARG);
        if (this.matchesBehaviorSUFFIX(ARG, value)) {
            this.applyBehaviorSUFFIX(ARG, value);
        }
    }
    private boolean matchesBehaviorSUFFIX(int ARG, java.util.List value) { return !value.isEmpty(); }
    private void applyBehaviorSUFFIX(int ARG, java.util.List value) { Generic.last = value; }
    private java.util.List PRODUCER(int ARG) { return HEAD; }
    ALIASES
    public static void main(String[] args) {
        new Generic().onInitialize();
        Events.callback.accept(5);
        if (!last.equals(java.util.List.of(5))) throw new AssertionError();
        Events.callback.accept(9);
        if (!last.equals(java.util.List.of(9))) throw new AssertionError();
    }
}
"""
    return (outer.replace("SUFFIX", SUFFIX).replace("ARG", param)
            .replace("PRODUCER", PRODUCER).replace("HEAD", forward_expression(
                heads[PRODUCER], units[0]["host_source_runtime_binding"]["parameters"]))
            .replace("ALIASES", "\n".join(alias_source)))


def test_source_reuse_exact_binding_and_live_callback_compile(monkeypatch, tmp_path):
    units, plan, heads = fixture(monkeypatch)
    manifest = planned_runtime_binding_manifest(units)
    source = make_java(units, plan, heads)
    raw, tree = _parse(source)
    outer = next(n for n in tree.named_children if n.type == "class_declaration")
    body = outer.child_by_field_name("body")
    producer = next(n for n in body.named_children if n.type == "method_declaration"
                    and _name(n, raw) == PRODUCER)
    chain = trace_runtime_source_output(raw, producer, expected_expression=plan["expression"])
    assert chain == [u["name"] for u in units]
    actual = connected_runtime_source_aliases(raw, body, {"registerBehavior" + SUFFIX: 1})
    verify_runtime_binding_manifest(units, actual, manifest,
                                    {BEHAVIOR: {SOURCE_NAME: plan}})
    spec = {"side": "COMMON", "bindings": {"class_name": "Generic",
            "request_feature_entrypoint": True,
            "source_platform_records_json": json.dumps(records())}}
    proof = verify_source_platform_source(source, spec, runtime_bindings=manifest,
                                         runtime_plans={BEHAVIOR: {SOURCE_NAME: plan}})
    assert len(proof["records"]) == 1
    assert all(row["typed_runtime_output_connected"] for row in proof["records"])
    assert not any(row["lifecycle_called"] for row in proof["records"])
    assert proof["runtime_verified"] is False
    if shutil.which("javac") and shutil.which("java"):
        path = tmp_path / "Generic.java"
        path.write_text(source, encoding="utf-8")
        subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
        subprocess.run(["java", "-cp", str(tmp_path), "Generic"],
                       check=True, capture_output=True, text=True)


@pytest.mark.parametrize("damage,error", [
    ("wrong_arg", "SOURCE_RUNTIME_REUSE_ARGUMENT_DRIFT"),
    ("missing_alias", "SOURCE_RUNTIME_REUSE_ALIAS_MISSING_OR_AMBIGUOUS"),
    ("cycle", "SOURCE_RUNTIME_REUSE_CYCLE"),
    ("dead_registration", "SOURCE_RUNTIME_REUSE_CONSUMER_UNCONNECTED"),
    ("wrong_consumer", "SOURCE_RUNTIME_REUSE_CONSUMER_UNCONNECTED"),
])
def test_reuse_cannot_hide_invalid_or_detached_source(monkeypatch, damage, error):
    units, plan, heads = fixture(monkeypatch)
    source = make_java(units, plan, heads)
    first = last = units[0]["name"]
    parameter = units[0]["host_source_runtime_binding"]["parameters"][0]["name"]
    if damage == "wrong_arg":
        source = source.replace("this." + first + "(" + parameter + ")", "this." + first + "(0)")
    elif damage == "missing_alias":
        source = source.replace("java.util.List " + last + "(", "java.util.List missing(")
    elif damage == "cycle":
        source = source.replace("return " + plan["expression"] + ";",
                                "return this." + first + "(" + parameter + ");")
    elif damage == "dead_registration":
        source = source.replace("Events.register(this::handleBehavior" + SUFFIX + ");",
                                "if (false) Events.register(this::handleBehavior" + SUFFIX + ");")
    elif damage == "wrong_consumer":
        source = source.replace("return !value.isEmpty();", "return true;")
        source = source.replace("Generic.last = value;", "Generic.last = java.util.List.of();")
    raw, tree = _parse(source)
    outer = next(n for n in tree.named_children if n.type == "class_declaration")
    body = outer.child_by_field_name("body")
    with pytest.raises(ValueError, match=error):
        connected_runtime_source_aliases(raw, body, {"registerBehavior" + SUFFIX: 1})


def test_original_producer_expression_cannot_be_changed_by_alias(monkeypatch):
    units, plan, heads = fixture(monkeypatch)
    source = make_java(units, plan, heads).replace(
        "return " + plan["expression"] + ";", "return java.util.List.of(0);")
    raw, tree = _parse(source)
    outer = next(n for n in tree.named_children if n.type == "class_declaration")
    producer = next(n for n in outer.child_by_field_name("body").named_children
                    if n.type == "method_declaration" and _name(n, raw) == PRODUCER)
    with pytest.raises(ValueError, match="ORIGINAL_CONTENT_CHANGED"):
        trace_runtime_source_output(raw, producer, expected_expression=plan["expression"])


@pytest.mark.parametrize("kind", ["assets", "data_resources", "registries", "displayed_state"])
def test_same_requirement_does_not_discharge_another_atom(monkeypatch, kind):
    _, plan, _ = fixture(monkeypatch)
    other = {"record_ref": "resources_and_ui." + kind + "[1]", "record": {
        "purpose": "Independent operation", "source_requirement_id": "req-1"}}
    units = source_platform_units([other], side="CLIENT" if kind == "displayed_state" else "COMMON")
    assert select_source_runtime_bindings(None, units,
        {BEHAVIOR: [{"source_name": SOURCE_NAME, "plan": plan}]},
        {BEHAVIOR: {"parameters": ["int"], "return_type": "void"}}) == {}
    assert all("host_source_runtime_binding" not in u for u in units)


def test_untyped_record_cannot_be_reused_even_with_same_record_identity(monkeypatch):
    _, plan, _ = fixture(monkeypatch)
    data = records()
    del data[0]["record"]["source_output"]
    plan["clock_registry_projection"]["registry"] = data[0]
    units = source_platform_units(data, side="COMMON")
    assert select_source_runtime_bindings(None, units,
        {BEHAVIOR: [{"source_name": SOURCE_NAME, "plan": plan}]},
        {BEHAVIOR: {"parameters": ["int"], "return_type": "void"}}) == {}


def test_whole_record_uses_one_compiled_value_across_consumers():
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    ref = "resources_and_ui.data_resources[7]"
    row = {"record_ref": ref, "record": {
        "source_requirement_id": "routes", "kind": "registry", "owner": "Transit",
        "purpose": "Fare by destination; shared by all terminals."}}
    units = source_platform_units([row], side="COMMON")
    api = [{"authority": "materialized_prerequisite_declarations",
            "source_sha256": "a" * 64, "types": [{
                "owner": "demo.Items", "publicly_accessible": True,
                "registered_fields": ["PASS"],
                "registration_keys": {"PASS": {"id": "demo:ticket"}}}]}]
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            assert json.loads(messages[-1]["content"])["registered_ids"] == ["demo:ticket"]
            return {"entries": [{"key": "north", "value": {"registered": 0}}]}

    events, slots, shared = {}, {}, None
    for owner in ("board", "transfer"):
        behavior = {"behavior_id": owner, "requirement_id": "routes",
                    "source_quote": "Make a rail pass system.",
                    "runtime_state_reads": [ref], "runtime_state_writes": ["player.trip_registry"],
                    "effects": "Look up the fare. Update the trip registry."}
        shared = plan_runtime_value(
            router=Router(), behavior=behavior, source_name=ref,
            binding={"binding": "world_state", "original_name": ref,
                     "semantic_status": "host_classified_unbound_read", "observation": ref},
            callback_params=[], symbols={}, source_records=[row], materialized_prerequisite_api=api,
            strict_source=True, allow_source_authoring=True, shared_plan=shared)
        events[owner] = {"parameters": []}
        slots[owner] = [{"source_name": ref, "plan": shared}]
    heads = select_source_runtime_bindings(None, units, slots, events)
    assert len(calls) == len(heads) == 1
    assert '"demo:ticket"' in shared["expression"]
    assert all(unit["host_source_runtime_binding"]["expression"] == shared["expression"]
               for unit in units)
    other = source_platform_units([{**row, "record": {**row["record"], "purpose": "Timetable"}}],
                                  side="COMMON")
    assert not select_source_runtime_bindings(None, other, slots, events)
