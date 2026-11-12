"""Compiler repair cannot undo the host-owned callback compiler boundary."""
import hashlib
import json

import pytest

from minecraft_mod_ai.construction_host_member_repair import repair_compiler_member

BEHAVIOR = {"behavior_id": "generic", "intent": "Increment target effects",
            "trigger": "target.active", "effects": "Increment target.effects",
            "state_reads": [], "state_writes": []}
HASH = hashlib.sha256(b"generic").hexdigest()[:20]


class RepairRouter:
    def __init__(self):
        self.calls = []

    def generate_java_source(self, *args, **kwargs):
        raise AssertionError("Callback repair must never return to free-form Java")

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, messages))
        if "_predicate_" in data_name:
            return {"expression": "target.active"}
        if "_operation_0_assign_" in data_name:
            return {"target": "target.effects", "operator": "+=", "value": "1"}
        if "_operation_0_" in data_name:
            return {"action": "assign"}
        if "_operation_1_" in data_name:
            return {"action": "complete"}
        raise AssertionError(data_name)


@pytest.mark.parametrize("role,return_type,original,expected", [
    ("applyBehavior", "boolean", "target.missing = 1;", "target.effects += 1;"),
    ("matchesBehavior", "boolean", "return target.missing;", "return target.active;"),
])
def test_failing_callback_member_is_repaired_as_operations_with_original_behavior(
    role, return_type, original, expected,
):
    source = ("package example;\npublic class Bridge {\n"
              "private int untouched() { return 17; }\n"
              f"private {return_type} {role}{HASH}(Target target) {{\n"
              f"{original}\n}}\n}}\n")
    router = RepairRouter()
    repaired = repair_compiler_member(
        router, source, "Bridge.java:5: error: cannot find symbol: missing", filename="Bridge.java",
        target_path="src/main/java/example/Bridge.java", owner="example.Bridge",
        symbols={}, api_evidence={}, attempt=1, behaviors=[BEHAVIOR])
    assert expected in repaired
    assert "private int untouched() { return 17; }" in repaired
    prompt = json.loads(router.calls[0][1][1]["content"])
    assert prompt["assigned_behavior"] == BEHAVIOR
    assert "cannot find symbol" in prompt["diagnostic"]


def test_host_dispatch_cannot_be_rewritten_as_return_only_stub():
    source = ("package example;\npublic class Bridge {\n"
              f"private boolean handleBehavior{HASH}(Target target) {{\n"
              "return target.missing;\n}\n}")
    with pytest.raises(ValueError, match="HOST_OWNED_CALLBACK"):
        repair_compiler_member(
            RepairRouter(), source, "Bridge.java:4: error: cannot find symbol", filename="Bridge.java",
            target_path="src/main/java/example/Bridge.java", owner="example.Bridge",
            symbols={}, api_evidence={}, attempt=1, behaviors=[BEHAVIOR])


def test_compiler_repair_preserves_source_owned_observer_semantics():
    from minecraft_mod_ai.feature_source_work_graph import source_observer_for_method
    behavior = {**BEHAVIOR, "runtime_state_reads": [
        "configured_rules", "authored_catalog"]}
    import minecraft_mod_ai.feature_source_work_graph as graph
    task_id = graph._id("runtime_producer", behavior["behavior_id"], "configured_rules")
    method = "observeRuntime" + task_id.partition(":")[2]
    assert source_observer_for_method([behavior], method)[1] == "configured_rules"
    source = ("package example;\npublic class Bridge {\n"
              "private boolean " + method + "(Target target) {\n"
              "return target.missingField;\n}\n}\n")
    class ObservedRepairRouter(RepairRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, messages))
            if "_predicate" in data_name:
                payload = json.loads(messages[-1]["content"])
                return {"expression": "target.getConfiguredRules() != null"}
            raise AssertionError(data_name)
    router = ObservedRepairRouter()
    fixed = repair_compiler_member(
        router, source, "Bridge.java:4: error: cannot find symbol: missingField",
        filename="Bridge.java", target_path="src/main/java/example/Bridge.java",
        owner="example.Bridge", symbols={}, api_evidence={}, attempt=1,
        behaviors=[behavior],
    )
    assert "return target.getConfiguredRules() != null;" in fixed
    assert router.calls
    payload = json.loads(router.calls[0][1][1]["content"])
    assert payload["observed_source_name"] == "configured_rules"
    assert len(payload["source_owned_work"]["source_tasks"]) == 1


def test_unknown_reserved_observer_cannot_fall_back_to_unscoped_java():
    source = ("package example;\npublic class Bridge {\n"
              "private boolean observeRuntimedeadbeefdeadbeef(Target target) {\n"
              "return target.missingField;\n}\n}\n")
    with pytest.raises(ValueError, match="SOURCE_OBSERVER_REPAIR_PROVENANCE_REQUIRED"):
        repair_compiler_member(
            RepairRouter(), source,
            "Bridge.java:4: error: cannot find symbol: missingField",
            filename="Bridge.java", target_path="src/main/java/example/Bridge.java",
            owner="example.Bridge", symbols={}, api_evidence={}, attempt=1,
            behaviors=[BEHAVIOR],
        )


def test_recovery_does_not_overwrite_rejected_member_with_producer_plan(monkeypatch):
    """A failed predicate's original Java bytes must survive type recovery."""
    import minecraft_mod_ai.host_callback_repair as repair
    import minecraft_mod_ai.host_source_callback_values as values
    from minecraft_mod_ai.java_region_parser import _parse, _text

    behavior = {
        **BEHAVIOR,
        "runtime_state_reads": ["authored_table"],
    }
    method_name = "matchesBehavior" + HASH
    local = "__mmmRuntimeValueData"
    rejected = (
        f"private boolean {method_name}(example.World world, "
        f"java.util.Map {local}) {{\nreturn unknownSymbol;\n}}")
    raw, root = _parse("class MmmTest {\n" + rejected + "\n}")
    owner = next(n for n in root.named_children
                 if n.type == "class_declaration")
    method = next(n for n in owner.child_by_field_name("body").named_children
                  if n.type == "method_declaration")
    original = _text(raw, method)
    frame = {
        "kind": "method",
        "prefix": f"private boolean {method_name}(example.World world, "
                  f"java.util.Map {local}) {{\n",
        "suffix": "\n}",
    }
    monkeypatch.setattr(values, "callback_repair_inputs",
                        lambda *a, **k: [{
                            "name": local, "type": "java.util.Map",
                            "observation": "authored_table",
                        }])
    monkeypatch.setattr(values, "verify_repaired_callback_values",
                        lambda *a, **k: None)
    captured = {}

    def author(_router, messages, **kwargs):
        captured["original"] = kwargs["rejected_compiler_member"]
        captured["inputs"] = kwargs["frame"]["host_runtime_value_inputs"]
        return frame["prefix"] + "return true;" + frame["suffix"]

    monkeypatch.setattr(repair, "author_callback_body", author)
    updated = repair.repair_callback_body(
        RepairRouter(), raw=raw, node=method, original=original, frame=frame,
        diagnostic="unknown symbol", target_path="src/main/java/example/MmmTest.java",
        symbols={}, behaviors=[behavior], api_evidence={},
        prerequisite_api=[], neighbor_signatures=[], attempt=1,
        runtime_value_producer_plans={"generic": {"authored_table": {
            "key_types": {"known": "boolean"}}}},
    )
    assert "return true;" in updated
    assert captured["original"] == original
    assert isinstance(captured["original"], str)
    assert captured["inputs"][0]["key_types"] == {"known": "boolean"}
