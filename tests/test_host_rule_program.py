"""Typed rule values are executable data; no model-authored Java enters them."""
import importlib

import pytest


def symbols():
    return {
        "example.World": {"kind": "CLASS", "owner": "example.World", "access": 1},
        "example.State": {"kind": "CLASS", "owner": "example.State", "access": 1},
        "java.lang.String": {"kind": "CLASS", "owner": "java.lang.String", "access": 17},
        "clock": {"kind": "METHOD", "owner": "example.World", "name": "getTime",
                  "return_type": "long", "parameters": [], "access": 1},
        "danger": {"kind": "METHOD", "owner": "example.World", "name": "explode",
                   "return_type": "boolean", "parameters": [], "access": 1},
        "effects": {"kind": "FIELD", "owner": "example.World", "name": "effects",
                    "return_type": "int", "access": 1},
        "flags": {"kind": "FIELD", "owner": "example.World", "name": "flags",
                  "return_type": "int[]", "access": 1},
        "write": {"kind": "METHOD", "owner": "example.State", "name": "writeState_phase",
                  "return_type": "void", "parameters": ["long"], "static": True, "access": 9},
        "write_other": {"kind": "METHOD", "owner": "example.State", "name": "writeState_money",
                        "return_type": "void", "parameters": ["long"], "static": True, "access": 9},
        "read": {"kind": "METHOD", "owner": "example.State", "name": "readState_phase",
                 "return_type": "long", "parameters": [], "static": True, "access": 9},
        "take_int": {"kind": "METHOD", "owner": "example.World", "name": "take",
                     "return_type": "void", "parameters": ["int"], "access": 1},
        "take_long": {"kind": "METHOD", "owner": "example.World", "name": "take",
                      "return_type": "void", "parameters": ["long"], "access": 1},
    }


def program():
    module = importlib.import_module("minecraft_mod_ai.host_rule_program")
    return module.RuleProgram(symbols(), [{"type": "example.World", "name": "arg0"}],
        {"behavior_id": "boundary", "state_reads": [], "state_writes": ["phase"]},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java",
        state_owners={"example.State"})


def test_clock_arithmetic_and_state_write_are_typed_and_overloads_are_exact():
    p = program()
    clock = p.value("call", [p.inputs[0]], symbol_ref="clock")
    divisor = p.value("literal", type="long", value=24000)
    phase = p.value("binary", [clock, divisor], operator="/")
    assert p.kind(phase) == "long"
    p.effect("call", [phase], symbol_ref="write")
    p.effect("call", [p.inputs[0], phase], symbol_ref="take_long")
    code = p.render()
    assert "24000L" in code and "((long)" in code
    assert "example.State.writeState_phase" in code
    assert p.written_states == {"phase"}
    with pytest.raises(ValueError, match="PARAMETER_TYPE"):
        p.effect("call", [p.inputs[0], phase], symbol_ref="take_int")


def test_value_cannot_call_world_mutation_or_write_other_behavior_state():
    p = program()
    with pytest.raises(ValueError, match="OBSERVATION_CALL"):
        p.value("call", [p.inputs[0]], symbol_ref="danger")
    value = p.value("literal", type="long", value=3)
    with pytest.raises(ValueError, match="STATE_AUTHORITY"):
        p.effect("call", [value], symbol_ref="write_other")
    with pytest.raises(ValueError, match="SYMBOL_MISSING"):
        p.value("call", [], symbol_ref="madeUp(); explode()")


def test_literals_are_escaped_and_cannot_add_source_statements():
    p = program()
    raw = '"; System.exit(0); //'
    literal = p.value("literal", type="java.lang.String", value=raw)
    assert p.source(literal) == '"\\\"; System.exit(0); //"'
    with pytest.raises(ValueError, match="LITERAL"):
        p.value("literal", type="int", value="0; System.exit(0)")


def test_nested_scope_values_do_not_escape_and_empty_effects_are_rejected():
    p = program()
    flags = p.value("field", [p.inputs[0]], symbol_ref="flags")
    element = p.begin_each(flags)
    target = p.value("field", [p.inputs[0]], symbol_ref="effects")
    p.effect("assign", [target, element], operator="+=")
    p.end()
    assert "for (int " in p.render()
    with pytest.raises(ValueError, match="VALUE_SCOPE"):
        p.source(element)
    with pytest.raises(ValueError, match="EFFECT_REQUIRED"):
        program().render()


def test_boolean_composition_preserves_short_circuit_as_expression_tree():
    p = program()
    no = p.value("literal", type="boolean", value=False)
    yes = p.value("literal", type="boolean", value=True)
    condition = p.value("binary", [no, yes], operator="&&")
    assert p.kind(condition) == "boolean" and "(false && true)" in p.declarations()
    with pytest.raises(ValueError, match="BOOLEAN_REQUIRED"):
        number = p.value("literal", type="int", value=1)
        p.value("binary", [number, yes], operator="&&")


def test_model_authors_clock_formula_by_ids_without_java_or_type_claims():
    import json
    from collections import deque
    p = program()
    replies = deque([
        ("rule_value_operation", {"operation": "call"}),
        ("rule_api_query", {"query": "getTime"}),
        ("rule_api_page", {"symbol": "s0"}),
        ("rule_operand", {"value_ref": "v0"}),
        ("rule_value_operation", {"operation": "literal"}),
        ("rule_literal_type", {"type": "long"}),
        ("rule_literal", {"value": 24000}),
        ("rule_value_operation", {"operation": "binary"}),
        ("rule_binary_operator", {"operator": "/"}),
        ("rule_operand", {"value_ref": "v1"}),
        ("rule_operand", {"value_ref": "v2"}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v3"}),
    ])

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            expected, reply = replies.popleft()
            assert data_name == expected
            task = json.loads(messages[-1]["content"])
            assert len(json.dumps(task)) < 7000
            assert "expression" not in parameters["properties"]
            return reply

    author = importlib.import_module("minecraft_mod_ai.host_rule_author").RuleAuthor(Router(), p)
    value = author.value("Compute a phase index from the actual clock", expected="long")
    assert p.kind(value) == "long" and "24000L" in p.declarations()
    assert not replies


def test_string_equality_uses_value_semantics():
    p = program()
    a = p.value("literal", type="java.lang.String", value="spring")
    b = p.value("literal", type="java.lang.String", value="spring")
    result = p.value("binary", [a, b], operator="==")
    assert p.kind(result) == "boolean" and "java.util.Objects.equals" in p.declarations()


def test_canonical_binding_values_are_host_copied_and_keep_provenance():
    from collections import deque
    p = program()
    replies = deque([
        ("rule_value_operation", {"operation": "data_value"}),
        ("rule_data_page", {"data_id": "approved-calendar"}),
        ("rule_data_value", {"field_id": "d0"}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v1"}),
    ])

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            expected, reply = replies.popleft()
            assert data_name == expected
            return reply

    author = importlib.import_module("minecraft_mod_ai.host_rule_author").RuleAuthor(
        Router(), p, data_pages={"approved-calendar": [{"period_ticks": 17}]})
    value = author.value("Use the approved period without inventing a new number", expected="long")
    assert p.source(value) == "17"
    assert any(row.get("data_origin", {}).get("pointer") == "/0/period_ticks" for row in p.ir)


def test_state_write_authority_also_permits_read_modify_write():
    p = program()
    old = p.value("call", [], symbol_ref="read")
    one = p.value("literal", type="long", value=1)
    updated = p.value("binary", [old, one], operator="+")
    p.effect("call", [updated], symbol_ref="write")
    assert "writeState_phase" in p.render()


def test_shared_object_and_observation_values_are_evaluated_once_lazily(tmp_path):
    import shutil
    import subprocess
    assert shutil.which("javac")
    module = importlib.import_module("minecraft_mod_ai.host_rule_program")
    box = "example.Box"
    api = {
        box: {"kind": "CLASS", "owner": box, "access": 1},
        "new": {"kind": "CONSTRUCTOR", "owner": box, "name": "<init>",
                "access": 1, "parameters": [], "return_type": box},
        "set": {"kind": "METHOD", "owner": box, "name": "setValue", "access": 1,
                "parameters": ["int"], "return_type": "void"},
        "get": {"kind": "METHOD", "owner": box, "name": "getValue", "access": 1,
                "parameters": [], "return_type": "int"},
        "check": {"kind": "METHOD", "owner": box, "name": "check", "access": 9, "static": True,
                  "parameters": [box, "int"], "return_type": "void"},
    }
    p = module.RuleProgram(api, [], {}, owner="example.Bridge", target_path="src/main/java/example/Bridge.java")
    obj = p.value("new", [], symbol_ref="new")
    one = p.value("literal", type="int", value=1)
    p.effect("call", [obj, one], symbol_ref="set")
    observed = p.value("call", [obj], symbol_ref="get")
    p.effect("call", [obj, observed], symbol_ref="check")
    two = p.value("literal", type="int", value=2)
    p.effect("call", [obj, two], symbol_ref="set")
    p.effect("call", [obj, observed], symbol_ref="check")
    zero = p.value("literal", type="int", value=0)
    # A value constructed while planning a short-circuit RHS must not execute
    # unless that RHS is reached. Division by zero makes eagerness observable.
    bad = p.value("binary", [one, zero], operator="/")
    condition = p.value("binary", [bad, zero], operator=">")
    no = p.value("literal", type="boolean", value=False)
    guarded = p.value("binary", [no, condition], operator="&&")
    p.begin_if(guarded)
    p.effect("call", [obj, bad], symbol_ref="set")
    p.end()
    source = "package example; public class Bridge { public boolean run() {\n" + p.render() + "\n} }"
    folder = tmp_path / "example"
    folder.mkdir()
    (folder / "Bridge.java").write_text(source)
    (folder / "Box.java").write_text('''package example; public class Box {
        static int created; int value; public Box(){created++;}
        public void setValue(int v){value=v;} public int getValue(){return value;}
        public static void check(Box b,int old){if(created!=1 || old!=1 || b.value<1) throw new AssertionError("identity/snapshot");}
    }''')
    (folder / "Probe.java").write_text('''package example; public class Probe {
        public static void main(String[] args){if(!new Bridge().run() || Box.created!=1) throw new AssertionError();}
    }''')
    result = subprocess.run(["javac", "-d", str(tmp_path), *map(str, folder.glob("*.java"))], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(["java", "-cp", str(tmp_path), "example.Probe"], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_author_can_narrow_a_computed_clock_and_construct_typed_null():
    from collections import deque
    p = program()
    clock = p.value("call", [p.inputs[0]], symbol_ref="clock")
    replies = deque([
        ("rule_value_operation", {"operation": "cast"}),
        ("rule_cast_type", {"type": "int"}),
        ("rule_operand", {"value_ref": clock}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v2"}),
    ])

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            expected, reply = replies.popleft()
            assert data_name == expected
            return reply

    module = importlib.import_module("minecraft_mod_ai.host_rule_author")
    author = module.RuleAuthor(Router(), p)
    value = author.value("Use the computed clock as an int index", expected="int")
    assert p.kind(value) == "int"
    replies.extend([
        ("rule_value_operation", {"operation": "literal"}),
        ("rule_literal_type", {"type": "example.World"}),
        ("rule_literal", {"value": None}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v3"}),
    ])
    absent = author.value("A typed null to compare a nullable world", expected="example.World")
    assert p.kind(absent) == "example.World" and p.source(absent) == "null"


def test_rule_author_can_build_new_rhs_while_old_numeric_operand_exists():
    from collections import deque
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    p = program()
    p.value("literal", type="long", value=6)
    decisions = deque([
        ("rule_value_operation", {"operation": "binary"}),
        ("rule_binary_operator", {"operator": "/"}),
        ("rule_operand", {"value_ref": "v1"}),
        ("rule_operand", {"value_ref": "build"}),
        ("rule_value_operation", {"operation": "literal"}),
        ("rule_literal_type", {"type": "long"}),
        ("rule_literal", {"value": 3}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v2"}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v3"}),
    ])

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            expected, output = decisions.popleft()
            assert data_name == expected
            if data_name == "rule_operand" and output.get("value_ref") == "build":
                assert "build" in parameters["properties"]["value_ref"]["enum"]
            return output

    result = RuleAuthor(Router(), p).value("A computed ratio", expected="long")
    assert result == "v3"
    assert p.kind(result) == "long"
    assert "3L" in p.declarations()
    assert not decisions


def test_rule_api_query_accepts_static_access_bit_without_static_metadata():
    from types import SimpleNamespace
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    method = {"kind": "METHOD", "owner": "example.Utility",
              "name": "readSeason", "access": 9,
              "parameters": [], "return_type": "int"}
    stub = SimpleNamespace(symbols={"readSeason": method}, values={}, active=set(), behavior={},
                           checker=SimpleNamespace(assignable=lambda *_: False))
    stub._symbol = lambda key, **kwargs: method
    author = RuleAuthor(None, stub)
    author.ask = lambda name, purpose, properties, **kwargs: (
        {"query": "readSeason"} if name == "rule_api_query" else {"symbol": "s0"})
    assert author.symbol("Read the inspected static API", "METHOD") == ("readSeason", method)



def test_rule_program_can_use_materialized_declared_state_accessors():
    from minecraft_mod_ai.host_typed_state_access import verified_state_accessor_symbols
    from minecraft_mod_ai.host_rule_program import RuleProgram

    owner = "example.AuthoredStateModel"
    accessors = verified_state_accessor_symbols([{
        "owner": owner,
        "methods": [
            {"name": "readState_phase",
             "signature": "public static synchronized long readState_phase();"},
            {"name": "writeState_phase",
             "signature": "public static synchronized void writeState_phase(long value);"},
            {"name": "writeState_phase",
             "signature": "public static synchronized void writeState_phase("
                          "long value, java.util.Map<String, Object> context);"},
            {"name": "writeState_unknown",
             "signature": "public static void unrelated(long value);"},
        ],
    }])
    assert accessors[owner]["kind"] == "CLASS"
    methods = {key: row for key, row in accessors.items() if row["kind"] == "METHOD"}
    assert len(methods) == 3
    assert not any(row["name"] == "writeState_unknown" for row in methods.values())
    assert any(row["parameters"] == ["long", "java.util.Map"]
               for row in methods.values())

    classpath = {**symbols(), **accessors}
    classpath["java.util.Map"] = {
        "kind": "CLASS", "owner": "java.util.Map", "access": 1537,
    }
    p = RuleProgram(classpath, [{"type": "example.World", "name": "arg0"}],
        {"behavior_id": "phase-transition", "state_reads": ["phase"],
         "state_writes": ["phase"]},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java",
        state_owners=[owner])
    read = next(key for key, row in methods.items()
                if row["name"] == "readState_phase")
    write = next(key for key, row in methods.items()
                 if row["name"] == "writeState_phase" and row["parameters"] == ["long"])
    old_value = p.value("call", [], symbol_ref=read)
    p.effect("call", [old_value], symbol_ref=write)
    assert p.written_states == {"phase"}
    assert "writeState_phase" in p.render()

    forbidden = RuleProgram(classpath, [], {
        "behavior_id": "no-state-permission", "state_reads": [], "state_writes": [],
    }, owner="example.Bridge", target_path="src/main/java/example/Bridge.java",
        state_owners=[owner])
    with pytest.raises(ValueError, match="STATE_AUTHORITY"):
        forbidden.value("call", [], symbol_ref=read)



def test_rule_literal_type_menu_respects_required_boolean():
    # Production MiMo previously chose ServerLevel + null 48 times while
    # the enclosing task explicitly required a boolean.
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "rule_literal":
                assert parameters["properties"]["value"]["type"] == "boolean"
                return {"value": False}
            assert data_name == "rule_literal_type"
            allowed = parameters["properties"]["type"]["enum"]
            assert allowed == ["boolean"], allowed
            return {"type": "boolean"}

    p = program()
    author = RuleAuthor(Router(), p)
    # A nonprimitive world input is present in p.menu(), but it cannot become
    # a null literal in a boolean-typed predicate.
    author._literal("Boolean intermediary", expected="boolean")


def test_gameplay_trigger_cannot_be_only_a_boolean_literal():
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    p = program()
    constant = p.value("literal", type="boolean", value=True)
    author = RuleAuthor(None, p)
    assert not author._runtime_grounded(constant)
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "rule_value_operation"
            operations = parameters["properties"]["operation"]["enum"]
            assert "literal" not in operations
            assert "use" not in operations
            assert "call" in operations
            raise RuntimeError("menu inspected")

    author.router = Router()
    with pytest.raises(RuntimeError, match="menu inspected"):
        author.value("Original trigger and preconditions, including every branch",
                     expected="boolean", require_grounded=True)


def test_checked_runtime_observation_can_ground_computed_boolean_gate():
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    p = program()
    time = p.value("call", [p.inputs[0]], symbol_ref="clock")
    threshold = p.value("literal", type="long", value=100)
    gate = p.value("binary", [time, threshold], operator=">=")
    pure = p.value("binary", [
        p.value("literal", type="long", value=2),
        p.value("literal", type="long", value=1)], operator=">")
    author = RuleAuthor(None, p)
    assert p.kind(gate) == "boolean"
    assert author._runtime_grounded(gate)
    assert not author._runtime_grounded(pure)



def test_rule_author_uses_checked_callback_observation_to_build_boolean_gate():
    # No natural-language API string search is necessary for getTime: the
    # host exposes an inspected callback-receiver operation and owns its Java.
    from collections import deque
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    responses = deque([
        ("rule_value_operation", {"operation": "observe"}),
        ("rule_checked_observation", {"observation_id": "o0"}),
        ("rule_value_operation", {"operation": "binary"}),
        ("rule_binary_operator", {"operator": ">="}),
        ("rule_operand", {"value_ref": "v1"}),
        ("rule_operand", {"value_ref": "build"}),
        ("rule_value_operation", {"operation": "literal"}),
        ("rule_literal_type", {"type": "long"}),
        ("rule_literal", {"value": 100}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v2"}),
        ("rule_value_operation", {"operation": "use"}),
        ("rule_operand", {"value_ref": "v3"}),
    ])

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            expected, reply = responses.popleft()
            assert data_name == expected
            if data_name == "rule_checked_observation":
                import json
                actual = json.loads(messages[-1]["content"])["candidates"]
                chosen = next(row for row in actual if row["id"] == reply["observation_id"])
                assert chosen["name"] == "getTime"
                assert chosen["symbol_ref"] == "clock"
            return reply

    p = program()
    author = RuleAuthor(Router(), p)
    gate = author.value("World time >= 100", expected="boolean", require_grounded=True)
    assert p.kind(gate) == "boolean"
    assert author._runtime_grounded(gate)
    assert "getTime()" in p.declarations()
    assert not responses



def test_rule_api_search_rejects_incidental_short_substring_matches():
    from types import SimpleNamespace
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    unrelated = {"kind": "METHOD", "owner": "example.MinecraftInventory",
                 "name": "getContents", "access": 9,
                 "parameters": [], "return_type": "int"}
    stub = SimpleNamespace(
        symbols={"unrelated": unrelated}, values={}, active=set(), behavior={},
        checker=SimpleNamespace(assignable=lambda *_: False))
    stub._symbol = lambda key, **kw: unrelated
    author = RuleAuthor(None, stub)
    calls = []
    def answer(name, purpose, properties, **kwargs):
        calls.append(name)
        assert name == "rule_api_query"
        return {"query": "in space combat"}
    author.ask = answer
    with pytest.raises(ValueError, match="RULE_CHECKED_CAPABILITY_REQUIRED"):
        author.symbol("Fight aliens in space", "METHOD")
    assert calls == ["rule_api_query"] * 3



def test_typed_inventory_membership_observation_is_not_mistaken_for_mutation():
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_provenance import runtime_source_expression_proof
    world, inventory = "example.World", "example.Inventory"
    symbols = {
        "java.lang.String": {"kind": "CLASS", "owner": "java.lang.String", "access": 17},
        world: {"kind": "CLASS", "owner": world, "access": 1},
        inventory: {"kind": "CLASS", "owner": inventory, "access": 1},
        "inventory": {"kind": "METHOD", "owner": world, "name": "getInventory",
                      "access": 1, "parameters": [], "return_type": inventory},
        "contains": {"kind": "METHOD", "owner": inventory, "name": "contains",
                     "access": 1, "parameters": ["java.lang.String"],
                     "return_type": "boolean"},
        "delete": {"kind": "METHOD", "owner": inventory, "name": "clear",
                   "access": 1, "parameters": [], "return_type": "void"},
    }
    p = RuleProgram(symbols, [{"type": world, "name": "arg0"}],
        {"behavior_id": "generic-rule", "state_reads": [], "state_writes": []},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java")
    holder = p.value("call", [p.inputs[0]], symbol_ref="inventory")
    needle = p.value("literal", type="java.lang.String", value="a")
    present = p.value("call", [holder, needle], symbol_ref="contains")
    assert p.kind(present) == "boolean"
    assert runtime_source_expression_proof(p, present, "inventory")
    assert not runtime_source_expression_proof(p, present, "Weapon inventory")
    with pytest.raises(ValueError, match="RULE_OBSERVATION_CALL_REQUIRED"):
        p.value("call", [holder], symbol_ref="delete")



def test_impossible_observation_is_removed_from_unchanged_frontier():
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    world = "example.World"
    symbols = {
        world: {"kind": "CLASS", "owner": world, "access": 1},
        "inventory": {"kind": "METHOD", "owner": world, "access": 1,
                      "name": "getInventory", "parameters": [], "return_type": "int"},
    }
    p = RuleProgram(symbols, [{"type": world, "name": "arg0"}], {
        "behavior_id": "no-progress", "state_reads": [], "state_writes": [],
        "required_runtime_observation_name": "Weapon inventory",
    }, owner="example.Bridge", target_path="src/main/java/example/Bridge.java")
    counts = {"operations": 0}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "rule_value_operation":
                counts["operations"] += 1
                allowed = parameters["properties"]["operation"]["enum"]
                if "observe" not in allowed:
                    raise ValueError("alternate checked operation offered")
                return {"operation": "observe"}
            if data_name == "rule_checked_observation":
                return {"observation_id": "o0"}
            raise AssertionError(data_name)

    with pytest.raises(ValueError, match="alternate checked operation offered"):
        RuleAuthor(Router(), p).value(
            "Live boolean inventory condition", expected="boolean",
            require_grounded=True)
    assert counts["operations"] < 10



def test_typed_runtime_api_fallback_finds_checked_collection_membership_when_prose_search_misses():
    """A source-bound Set/Map/long must be exposed by ABI, not query synonyms."""
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    symbols = {
        "java.lang.Object": {"kind": "CLASS", "owner": "java.lang.Object", "access": 1},
        "java.util.Set": {"kind": "CLASS", "owner": "java.util.Set", "access": 0x601},
        "java.util.Map": {"kind": "CLASS", "owner": "java.util.Map", "access": 0x601},
        "set_contains": {
            "kind": "METHOD", "owner": "java.util.Set", "name": "contains",
            "parameters": ["java.lang.Object"], "return_type": "boolean", "access": 1,
        },
        "map_contains": {
            "kind": "METHOD", "owner": "java.util.Map", "name": "containsKey",
            "parameters": ["java.lang.Object"], "return_type": "boolean", "access": 1,
        },
        "set_clear": {
            "kind": "METHOD", "owner": "java.util.Set", "name": "clear",
            "parameters": [], "return_type": "void", "access": 1,
        },
    }
    parameters = [
        {"name": "game_time", "type": "long"},
        {"name": "starts", "type": "java.util.Set"},
        {"name": "crops", "type": "java.util.Map"},
    ]
    behavior = {
        "behavior_id": "typed-source", "state_reads": [], "state_writes": [],
    }
    program = RuleProgram(
        symbols, parameters, behavior, owner="example.Bridge",
        target_path="src/main/java/example/Bridge.java",
    )
    program.behavior["runtime_source_values"] = dict(zip(
        ("game_time", "season_start_times", "crop_season_map"),
        program.inputs, strict=True,
    ))
    requests = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            requests.append(data_name)
            if data_name == "rule_api_query":
                # Reproduces the actual small-model output in production #29.
                return {"query": "Evaluate season_start_times membership and crop_season_map lookup"}
            if data_name == "rule_runtime_typed_api_page":
                import json
                rows = json.loads(messages[-1]["content"])["typed_candidates"]
                assert not any(row["name"] == "clear" for row in rows)
                actual = next(row for row in rows if row["symbol_ref"] == "set_contains")
                assert actual["arguments"][0]
                assert "game_time" in {value["source"] for value in actual["arguments"][0]}
                return {"symbol": actual["id"]}
            raise AssertionError(f"unexpected decision {data_name}")

    author = RuleAuthor(Router(), program)
    ref, row = author.symbol("An original calendar membership condition", "METHOD")
    assert ref == "set_contains" and row["name"] == "contains"
    assert requests.count("rule_api_query") == 3
    assert requests[-1] == "rule_runtime_typed_api_page"

    # The ordinary compiler still owns all Java ABI/type checks and the source
    # dependency. A long is boxed to the actual Object parameter of contains.
    predicate = program.value("call", [program.inputs[1], program.inputs[0]], symbol_ref=ref)
    assert program.kind(predicate) == "boolean"
    assert author._runtime_grounded(predicate)
    # A computed read is cached in a host-generated Supplier. Its reference
    # is a get() call; the actual checked contains invocation must occur in
    # that supplier's initializer/declarations (not in the reference token).
    assert program.source(predicate) == "__mmmValue" + predicate + ".get()"
    assert ".contains(" in program.values[predicate]["initializer"]
    assert ".contains(" in program.declarations()


def test_typed_runtime_api_fallback_never_forges_an_unbound_receiver():
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    symbols = {
        "example.Hidden": {"kind": "CLASS", "owner": "example.Hidden", "access": 1},
        "secret": {"kind": "METHOD", "owner": "example.Hidden", "name": "contains",
                   "access": 1, "parameters": ["java.lang.Object"],
                   "return_type": "boolean"},
    }
    program = RuleProgram(
        symbols, [{"name": "clock", "type": "long"}],
        {"behavior_id": "missing-real-receiver", "state_reads": [], "state_writes": []},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java",
    )
    program.behavior["runtime_source_values"] = {"clock": program.inputs[0]}
    author = RuleAuthor(None, program)
    assert author._typed_runtime_symbol("Requires an actual receiver", "METHOD") is None



def test_rule_predicate_composes_from_bound_collection_and_numeric_inputs_without_textual_api_match():
    """Run the real RuleAuthor.value + JavaOperations, not just a menu lookup."""
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_author import RuleAuthor

    symbols = {
        "java.lang.Object": {"kind": "CLASS", "owner": "java.lang.Object", "access": 1},
        "java.util.Set": {"kind": "CLASS", "owner": "java.util.Set", "access": 0x601},
        "java.util.Map": {"kind": "CLASS", "owner": "java.util.Map", "access": 0x601},
        "set_membership": {
            "kind": "METHOD", "owner": "java.util.Set", "name": "contains",
            "parameters": ["java.lang.Object"], "return_type": "boolean", "access": 1,
        },
    }
    program = RuleProgram(
        symbols, [
            {"name": "gameClock", "type": "long"},
            {"name": "dateSet", "type": "java.util.Set"},
            {"name": "classifications", "type": "java.util.Map"},
        ], {
            "behavior_id": "generic-calendar", "state_reads": [], "state_writes": [],
        },
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java",
    )
    program.behavior["runtime_source_values"] = dict(zip(
        ("game_clock", "date_set", "classifications"),
        program.inputs, strict=True,
    ))
    program.behavior["runtime_value_type_evidence"] = {
        "date_set": {"item_types": ["long"]},
        "classifications": {"key_types": {"spring": "java.lang.String"}},
    }
    choices = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            choices.append(data_name)
            import json
            task = json.loads(messages[-1]["content"])
            if data_name == "rule_grounded_runtime_predicate":
                option = next(x for x in task["routes"]
                              if x["symbol_ref"] == "set_membership"
                              and x["input_refs"] == [
                                  program.inputs[1], program.inputs[0]])
                return {"route_id": option["id"]}
            raise AssertionError(data_name)

    authored = RuleAuthor(Router(), program)
    result = authored.value("Check the actual date membership",
                            expected="boolean", require_grounded=True)
    assert program.kind(result) == "boolean"
    assert authored._runtime_grounded(result)
    assert ".contains(((java.lang.Object)" in program.declarations()
    assert choices == ["rule_grounded_runtime_predicate"]


def test_repeated_pure_rule_expression_is_interned_and_self_compare_is_forbidden():
    from minecraft_mod_ai.host_rule_program import RuleProgram

    p = program()
    key = p.inputs[0]
    with pytest.raises(ValueError, match="RULE_SEMANTIC_IDENTITY_EXPRESSION_FORBIDDEN"):
        p.value("binary", [key, key], operator="==")
    integer = p.value("literal", type="int", value=42)
    before = len(p.values)
    first = p.value("unary", [integer], operator="~")
    assert p.value("unary", [integer], operator="~") == first
    assert len(p.values) == before + 1


def test_source_bound_predicate_rejects_unrelated_api_without_making_up_boolean():
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer
    world, source = "example.World", "example.Source"
    symbols = {
        world: {"kind": "CLASS", "owner": world, "access": 1},
        source: {"kind": "CLASS", "owner": source, "access": 1},
        "unrelated": {"kind": "METHOD", "owner": source, "name": "isPvpAllowed",
                      "return_type": "boolean", "parameters": [], "access": 1},
        "relevant": {"kind": "METHOD", "owner": source, "name": "isClock",
                     "return_type": "boolean", "parameters": ["long"], "access": 1},
    }
    p = RuleProgram(symbols, [
        {"name": "clock", "type": "long"},
        {"name": "source", "type": source},
    ], {"behavior_id": "generic-source", "trigger": "clock",
        "state_reads": [], "state_writes": []},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java")
    p.behavior["runtime_source_values"] = {
        "clock": p.inputs[0], "source": p.inputs[1],
    }
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            import json
            assert data_name == "rule_grounded_runtime_predicate"
            rows = json.loads(messages[-1]["content"])["routes"]
            assert {x["symbol_ref"] for x in rows} == {"relevant"}
            return {"route_id": "source_required"}
    with pytest.raises(RuleMissingRuntimeProducer, match="no_semantically_valid_checked_predicate"):
        RuleAuthor(Router(), p).value(
            "Use the correct source meaning", expected="boolean",
            require_grounded=True)
    assert len(p.values) == 2


def test_rule_no_typed_boolean_route_does_not_offer_self_binary_operator():
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer
    owner = "example.Source"
    symbols = {owner: {"kind": "CLASS", "owner": owner, "access": 1}}
    p = RuleProgram(symbols, [
        {"name": "clock", "type": "long"}, {"name": "collection", "type": owner},
    ], {"behavior_id": "no-source", "state_reads": [],
        "state_writes": [], "trigger": "clock"},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java")
    p.behavior["runtime_source_values"] = {
        "clock": p.inputs[0], "collection": p.inputs[1]}
    class Router:
        def __init__(self):
            self.calls = 0
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            import json
            if data_name == "rule_api_query":
                return {"query": "checked required source"}
            assert data_name == "rule_value_operation"
            options = parameters["properties"]["operation"]["enum"]
            assert "binary" not in options
            self.calls += 1
            return {"operation": "call"}
    router = Router()
    with pytest.raises(RuleMissingRuntimeProducer, match="no_verified_trigger_relation"):
        RuleAuthor(router, p).value(
            "Requires a real relation", expected="boolean", require_grounded=True)
    # A missing relation is rejected before spending ungrounded model calls.
    assert router.calls == 0


def test_typed_map_key_provenance_prevents_false_numeric_lookup():
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer

    mapping = "java.util.Map"
    symbols = {
        "java.lang.Object": {"kind": "CLASS", "owner": "java.lang.Object", "access": 1},
        mapping: {"kind": "CLASS", "owner": mapping, "access": 0x601},
        "key": {"kind": "METHOD", "owner": mapping, "name": "containsKey",
                "parameters": ["java.lang.Object"], "return_type": "boolean",
                "access": 1},
    }
    p = RuleProgram(symbols, [
        {"name": "time", "type": "long"},
        {"name": "map", "type": mapping},
    ], {"behavior_id": "erasure-false-positive",
        "trigger": "time", "state_reads": [], "state_writes": []},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java")
    p.behavior["runtime_source_values"] = {
        "time": p.inputs[0], "map": p.inputs[1]}
    p.behavior["runtime_value_type_evidence"] = {
        "map": {"key_types": {"spring": "java.lang.String"}},
    }
    with pytest.raises(RuleMissingRuntimeProducer, match="no_type_compatible_collection_predicate"):
        RuleAuthor(None, p)._complete_runtime_predicate(
            "A time value must not serve as a string map key")
    assert len(p.values) == 2


def test_failed_rule_operation_rolls_back_partial_operand_and_offers_alternative(monkeypatch):
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    p = program()
    prior = p.value("literal", type="long", value=7)
    author = RuleAuthor(None, p)
    menus = []
    def ask(name, purpose, properties, **kwargs):
        if name == "rule_value_operation":
            menu = properties["operation"]["enum"]
            menus.append(list(menu))
            return {"operation": "call" if "call" in menu else "use"}
        if name == "rule_operand":
            return {"value_ref": prior}
        raise AssertionError(name)
    def failing_symbol(*args, **kwargs):
        p.value("literal", type="long", value=42)
        raise ValueError("unresolved checked receiver")
    monkeypatch.setattr(author, "ask", ask)
    monkeypatch.setattr(author, "symbol", failing_symbol)
    before = set(p.values)
    assert author.value("Compute value", expected="long") == prior
    assert set(p.values) == before
    assert "call" not in menus[-1]
    assert len(menus) == 3
    assert set(p.checker.nodes) == before


def test_failed_effect_operand_build_is_atomic_and_diagnostic_variation_is_bounded(monkeypatch):
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    p = program()
    accepted = p.value("literal", type="long", value=4)
    p.effect("call", [accepted], symbol_ref="write")
    before = (dict(p.values), list(p.ir), list(p.statements), set(p.active))
    author = RuleAuthor(None, p)
    calls = []
    def ask(name, purpose, properties, **context):
        assert name == "rule_effect_operation"
        options = properties["operation"]["enum"]
        if len(calls) < 3:
            assert "call" in options
            return {"operation": "call"}
        assert "call" not in options
        assert "call" in context["rejected_operations"]
        return {"operation": "complete"}
    def symbol(*args, **kwargs):
        return "write", {"name": "writeState_phase"}
    def operands(*args, **kwargs):
        calls.append(len(calls))
        p.value("literal", type="long", value=100 + len(calls))
        raise ValueError("different failure " + str(len(calls)))
    monkeypatch.setattr(author, "ask", ask)
    monkeypatch.setattr(author, "symbol", symbol)
    monkeypatch.setattr(author, "operands", operands)
    assert "writeState_phase" in author.effects()
    assert len(calls) == 3
    assert (p.values, p.ir, p.statements, p.active) == before
    assert p.effects == 1


def test_missing_effect_producer_preserves_specific_recovery_error(monkeypatch):
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer
    p = program()
    author = RuleAuthor(None, p)
    before = dict(p.values)
    monkeypatch.setattr(author, "ask", lambda *a, **k: {"operation": "call"})
    monkeypatch.setattr(author, "symbol", lambda *a, **k: ("write", {"name": "writeState_phase"}))
    def operands(*args, **kwargs):
        p.value("literal", type="long", value=17)
        raise RuleMissingRuntimeProducer("boundary", [{"name": "actual_state", "reason": "missing"}])
    monkeypatch.setattr(author, "operands", operands)
    with pytest.raises(RuleMissingRuntimeProducer) as failure:
        author.effects()
    assert failure.value.missing[0]["name"] == "actual_state"
    assert p.values == before
    assert not p.statements and not p.effects
