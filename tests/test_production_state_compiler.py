from __future__ import annotations

import copy
import shutil
import subprocess

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.production_state_compiler import (
    compile_production_state_section,
    normalize_structured_state_section,
    render_production_state_java,
)


def _state_section(
    *,
    variables=None,
    transitions=None,
    invariants=None,
    initialization=None,
    updates=None,
    cleanup=None,
    concurrency=None,
):
    return {
        "specification": {
            "variables": list(variables or []),
            "transitions": list(transitions or []),
            "invariants": list(invariants or []),
            "initialization": list(initialization or []),
            "updates": list(updates or []),
            "cleanup": list(cleanup or []),
            "concurrency": list(concurrency or []),
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }


def test_distinct_finite_string_state_domains_cannot_be_equated_or_copied():
    section = _state_section(variables=[
        {"name": "navigation_mode", "owner": "world", "type": "string",
         "domain": "mode (manual|automatic)", "default": "manual"},
        {"name": "engine_phase", "owner": "world", "type": "string",
         "domain": "startup|cruise", "default": "startup"},
    ])
    specification = section["specification"]
    left = {"kind": "state_ref", "name": "navigation_mode"}
    right = {"kind": "state_ref", "name": "engine_phase"}
    specification["invariants"] = [{"enforcement": "require equal IDs", "condition": {
        "kind": "compare", "op": "==", "left": left, "right": right,
    }}]
    with pytest.raises(ValueError, match="STRUCTURED_STATE_DOMAIN_DISJOINT"):
        normalize_structured_state_section(section)
    specification["invariants"] = []
    specification["updates"] = [{"trigger": "switch", "mutation": [
        {"target": "navigation_mode", "operator": "=", "value": right},
    ]}]
    with pytest.raises(ValueError, match="STRUCTURED_STATE_DOMAIN_ASSIGNMENT"):
        normalize_structured_state_section(section)
    specification["updates"][0]["mutation"][0]["value"] = {"kind": "literal", "value": "automatic"}
    assert normalize_structured_state_section(section)["specification"]["updates"] == specification["updates"]
    specification["variables"][0]["default"] = "unselected"
    specification["invariants"] = [{"enforcement": "allow unselected", "condition": {
        "kind": "compare", "op": "==", "left": left,
        "right": {"kind": "literal", "value": "unselected"},
    }}]
    assert normalize_structured_state_section(section)["specification"]["invariants"] == specification["invariants"]


def _credits_section() -> dict:
    return _state_section(
        variables=[
            {
                "name": "credits",
                "owner": "player",
                "type": "long",
                "unit": "credits",
                "default": "0",
                "domain": "integer >= 0",
            }
        ],
        invariants=[
            {
                "condition": {
                    "kind": "compare",
                    "op": ">=",
                    "left": {"kind": "state_ref", "name": "credits"},
                    "right": {"kind": "number", "value": "0"},
                },
                "enforcement": "reject negative balances",
            }
        ],
        initialization=[
            {
                "owner": "player",
                "trigger": "player_join",
                "initial_state": [
                    {
                        "target": "credits",
                        "operator": "=",
                        "value": {"kind": "number", "value": "0"},
                    }
                ],
            }
        ],
        updates=[
            {
                "trigger": "reward",
                "mutation": [
                    {
                        "target": "credits",
                        "operator": "+=",
                        "value": {"kind": "number", "value": "1"},
                    }
                ],
                "owner": "server",
            }
        ],
    )


def _plan(section=None) -> AuthoredPlan:
    plan = AuthoredPlan.__new__(AuthoredPlan)
    object.__setattr__(plan, "requested_prompt", "state compiler test")
    object.__setattr__(plan, "text", "# state_model")
    object.__setattr__(plan, "existing_input_sha256", "")
    object.__setattr__(plan, "media_paths", ())
    object.__setattr__(plan, "schema_version", "mmm/authored-plan-v2")
    object.__setattr__(
        plan,
        "structured_sections",
        {} if section is None else {"state_model": section},
    )
    object.__setattr__(plan, "typed_plan_ir", {})
    return plan


def test_missing_state_section_returns_empty_sidecar() -> None:
    assert compile_production_state_section(_plan()) == {}


def test_compile_uses_canonical_structured_authority_without_mutation() -> None:
    raw = _credits_section()
    plan = _plan(raw)
    before = copy.deepcopy(plan.structured_sections)

    compiled = compile_production_state_section(plan)

    assert compiled["specification"]["variables"][0]["name"] == "credits"
    assert compiled["specification"]["invariants"][0]["condition"]["kind"] == "compare"
    assert plan.structured_sections == before


def test_direct_specification_body_is_rejected() -> None:
    with pytest.raises(ValueError, match="PRODUCTION_STATE_SPECIFICATION_REQUIRED"):
        normalize_structured_state_section(_credits_section()["specification"])


def test_invalid_state_identifier_is_not_normalized() -> None:
    section = _credits_section()
    section["specification"]["variables"][0]["name"] = "Ship Status"

    with pytest.raises(ValueError, match="STRUCTURED_STATE_VARIABLE_NAME"):
        normalize_structured_state_section(section)


def test_string_expression_is_rejected_instead_of_reparsed() -> None:
    section = _credits_section()
    section["specification"]["invariants"][0]["condition"] = "credits >= 0"

    with pytest.raises(ValueError, match="STRUCTURED_STATE_EXPRESSION"):
        normalize_structured_state_section(section)


def test_external_subsystem_action_is_rejected_as_state_mutation() -> None:
    section = _credits_section()
    section["specification"]["updates"][0]["mutation"] = "SendPacket"

    with pytest.raises(ValueError, match="STRUCTURED_STATE_MUTATION"):
        normalize_structured_state_section(section)


def test_unknown_typed_ir_function_fails_closed() -> None:
    section = _credits_section()
    section["specification"]["invariants"][0]["condition"] = {
        "kind": "call",
        "name": "mystery",
        "args": [{"kind": "state_ref", "name": "credits"}],
    }

    with pytest.raises(ValueError, match="unsupported function"):
        normalize_structured_state_section(section)


def test_empty_canonical_state_cannot_render_java_owner() -> None:
    with pytest.raises(
        ValueError,
        match="PRODUCTION_STATE_STRUCTURED_AUTHORITY_REQUIRED",
    ):
        render_production_state_java(
            _state_section(),
            package_name="ai.minecraft.state",
        )


def test_rendered_state_java_is_complete_host_owned_class() -> None:
    source = render_production_state_java(
        _credits_section(),
        package_name="ai.minecraft.state",
    )

    assert source.startswith("package ai.minecraft.state;")
    assert "// MMM:TYPED_PLAN_STATE_OWNER" in source
    assert "public final class AuthoredStateModel" in source
    assert "private AuthoredStateModel()" in source
    assert 'setState("credits", Double.valueOf("0"), context);' in source
    assert '$mmmArithmetic("+", $mmmRead("credits", context), Double.valueOf("1"))' in source


def test_invalid_java_symbol_or_package_fails_closed() -> None:
    with pytest.raises(ValueError, match="PRODUCTION_STATE_SYMBOL_INVALID"):
        render_production_state_java(
            _credits_section(),
            package_name="ai.minecraft.state",
            symbol="bad symbol",
        )

    with pytest.raises(ValueError, match="PRODUCTION_STATE_PACKAGE_INVALID"):
        render_production_state_java(
            _credits_section(),
            package_name="bad-package",
        )


def test_generated_player_state_is_isolated_and_survives_persistence(tmp_path):
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    state = tmp_path / "AuthoredStateModel.java"
    state.write_text(render_production_state_java(_credits_section(), package_name="proof"))
    probe = tmp_path / "StateProbe.java"
    probe.write_text('''package proof;
public class StateProbe {
 static void check(boolean value) { if (!value) throw new AssertionError(); }
 static long read(java.util.Map<String,Object> c) { return ((Number)AuthoredStateModel.getState("credits",c)).longValue(); }
 public static void main(String[] args) {
  var a = java.util.Map.<String,Object>of("player", "player-a");
  var b = java.util.Map.<String,Object>of("player", "player-b");
  AuthoredStateModel.setState("credits", 7L, a);
  check(read(a) == 7 && read(b) == 0);
  AuthoredStateModel.applyUpdate("reward", b);
  check(read(a) == 7 && read(b) == 1);
  var forged = java.util.Map.<String,Object>of("player", "player-b", "credits", 999L);
  check(read(forged) == 1);
  Object saved = AuthoredStateModel.exportState("credits");
  AuthoredStateModel.clearScopedState();
  check(read(a) == 0 && read(b) == 0);
  AuthoredStateModel.setState("credits", 50L, a);
  AuthoredStateModel.importState("credits", saved);
  check(read(a) == 7 && read(b) == 1);
  AuthoredStateModel.initializeState("player_join", a);
  check(read(a) == 0 && read(b) == 1);
  try { AuthoredStateModel.setState("credits", 100L); throw new AssertionError(); }
  catch (IllegalArgumentException expected) {}
  AuthoredStateModel.importState("credits", AuthoredStateModel.defaultStateSnapshot("credits", 15L));
  check(read(a) == 15 && read(b) == 15);
  AuthoredStateModel.setState("credits", 30L, a);
  check(read(a) == 30 && read(b) == 15);
  AuthoredStateModel.clearScopedState();
  check(read(a) == 0 && read(b) == 0);
  try { AuthoredStateModel.setState("credits", 100L, java.util.Map.of()); throw new AssertionError(); }
  catch (IllegalArgumentException expected) {}
  try { AuthoredStateModel.importState("credits", 100L); throw new AssertionError(); }
  catch (IllegalArgumentException expected) {}
  var invalid = new java.util.HashMap<String,Object>();
  invalid.put("__mmm_scoped", true);
  invalid.put("owner", "player");
  invalid.put("default", 0L);
  invalid.put("values", java.util.Map.of("player-a", -5L));
  try { AuthoredStateModel.importState("credits", invalid); throw new AssertionError("bad import accepted"); }
  catch (IllegalStateException expected) {}
  check(read(a) == 0 && read(b) == 0);
  invalid.put("values", java.util.Map.of("player-a", "not-a-number"));
  try { AuthoredStateModel.importState("credits", invalid); throw new AssertionError("wrong type imported"); }
  catch (IllegalArgumentException expected) {}
  check(read(a) == 0 && read(b) == 0);
 }
}''')
    compiled = subprocess.run([javac, "-d", str(tmp_path), str(state), str(probe)], capture_output=True, text=True, timeout=30)
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run([java, "-cp", str(tmp_path), "proof.StateProbe"], capture_output=True, text=True, timeout=30)
    assert executed.returncode == 0, executed.stderr



def test_state_invariants_and_arithmetic_rollback_actual_java(tmp_path):
    """Compile and execute the generated state owner, not only inspect strings."""
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")

    section = _credits_section()
    def operation(target, operator, value):
        return {"target": target, "operator": operator,
                "value": {"kind": "number", "value": value}}
    section["specification"]["updates"].extend([
        {"trigger": "charge", "owner": "server", "mutation": [
            operation("credits", "-=", "5")]},
        {"trigger": "double_charge", "owner": "server", "mutation": [
            operation("credits", "+=", "2"), operation("credits", "-=", "8")]},
        {"trigger": "zero_divide", "owner": "server", "mutation": [
            operation("credits", "+=", "10"), operation("credits", "/=", "0")]},
        {"trigger": "normal_bonus", "owner": "server", "mutation": [
            operation("credits", "+=", "3")]},
    ])
    section["specification"]["transitions"].append({
        "from_state": "shop",
        "trigger": "invalid_transition",
        "to_state": "complete",
        "guard": {"kind": "literal", "value": True},
        "mutation": [operation("credits", "-=", "100")],
    })
    state = tmp_path / "AuthoredStateModel.java"
    state.write_text(
        render_production_state_java(section, package_name="proof"),
        encoding="utf-8",
    )
    probe = tmp_path / "AtomicStateProbe.java"
    probe.write_text(r"""package proof;
public class AtomicStateProbe {
    static void check(boolean condition) {
        if (!condition) throw new AssertionError("state invariant or rollback failure");
    }
    static long credits(java.util.Map<String,Object> ctx) {
        return ((Number) AuthoredStateModel.getState("credits",ctx)).longValue();
    }
    public static void main(String[] args) {
        var context = new java.util.HashMap<String,Object>();
        context.put("player", "player-1");
        check(credits(context) == 0);
        try {
            AuthoredStateModel.applyUpdate("charge", context);
            throw new AssertionError("negative balance accepted");
        } catch (IllegalStateException required) {
            check(required.getMessage().contains("STRUCTURED_STATE_INVARIANT_VIOLATION"));
        }
        check(credits(context) == 0);
        try {
            AuthoredStateModel.applyUpdate("double_charge", context);
            throw new AssertionError("partially invalid update accepted");
        } catch (IllegalStateException required) {}
        check(credits(context) == 0);
        try {
            AuthoredStateModel.applyUpdate("zero_divide", context);
            throw new AssertionError("silent divide-by-zero accepted");
        } catch (ArithmeticException required) {
            check(required.getMessage().contains("STRUCTURED_STATE_DIVISION_BY_ZERO"));
        }
        check(credits(context) == 0);
        try {
            AuthoredStateModel.transition("shop", "invalid_transition", context);
            throw new AssertionError("invariant-violating transition accepted");
        } catch (IllegalStateException required) {}
        check(credits(context) == 0);
        try {
            AuthoredStateModel.setState("credits", -9L, context);
            throw new AssertionError("direct state write bypassed invariant");
        } catch (IllegalStateException required) {}
        check(credits(context) == 0);
        AuthoredStateModel.applyUpdate("normal_bonus", context);
        check(credits(context) == 3);
        check(AuthoredStateModel.invariantsHold(context));
    }
}
""", encoding="utf-8")
    compiled = subprocess.run(
        [javac, "-d", str(tmp_path), str(state), str(probe)],
        capture_output=True, text=True, timeout=40, check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run(
        [java, "-cp", str(tmp_path), "proof.AtomicStateProbe"],
        capture_output=True, text=True, timeout=40, check=False,
    )
    assert executed.returncode == 0, executed.stderr



def test_event_input_cannot_shadow_authoritative_global_state(tmp_path):
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")

    section = _state_section(
        variables=[{
            "name": "balance", "owner": "server", "type": "long",
            "unit": "credits", "default": "5", "domain": "integer >= 0",
        }],
        invariants=[{
            "condition": {"kind": "compare", "op": ">=",
                          "left": {"kind": "state_ref", "name": "balance"},
                          "right": {"kind": "number", "value": "0"}},
            "enforcement": "reject negative global balance",
        }],
        updates=[
            {"trigger": "charge", "owner": "server", "mutation": [
                {"target": "balance", "operator": "-=",
                 "value": {"kind": "number", "value": "6"}},
            ]},
            {"trigger": "user_set", "owner": "server", "mutation": [
                {"target": "balance", "operator": "=",
                 "value": {"kind": "context_ref", "name": "userAmount"}},
            ]},
        ],
    )
    java_source = render_production_state_java(section, package_name="proof")
    assert '$mmmContext("userAmount", context)' in java_source
    assert '$mmmRead("balance", context)' in java_source
    (tmp_path / "AuthoredStateModel.java").write_text(java_source, encoding="utf-8")
    (tmp_path / "ShadowingProbe.java").write_text(r"""package proof;
public class ShadowingProbe {
  static void check(boolean value) { if (!value) throw new AssertionError(); }
  static long balance(java.util.Map<String,Object> ctx) {
    return ((Number)AuthoredStateModel.getState("balance",ctx)).longValue();
  }
  public static void main(String[] args) {
    var ctx = new java.util.HashMap<String,Object>();
    ctx.put("balance", 999L);
    check(balance(ctx) == 5); // Input must not shadow stored state.
    try {
      AuthoredStateModel.applyUpdate("charge", ctx);
      throw new AssertionError("bypassed invariant using event input");
    } catch (IllegalStateException expected) {}
    check(balance(ctx) == 5);
    check(((Number)ctx.get("balance")).longValue() == 999);
    ctx.put("userAmount", 3L);
    AuthoredStateModel.applyUpdate("user_set", ctx);
    check(balance(ctx) == 3);
    check(((Number)ctx.get("userAmount")).longValue() == 3);
    ctx.put("balance", 777L);
    check(balance(ctx) == 3);
  }
}""", encoding="utf-8")
    compiled = subprocess.run(
        [javac, "-d", str(tmp_path), str(tmp_path / "AuthoredStateModel.java"),
         str(tmp_path / "ShadowingProbe.java")],
        capture_output=True, text=True, check=False, timeout=35,
    )
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run(
        [java, "-cp", str(tmp_path), "proof.ShadowingProbe"],
        capture_output=True, text=True, check=False, timeout=35,
    )
    assert executed.returncode == 0, executed.stderr



@pytest.mark.parametrize("value_type, invalid_default", [
    ("int", "1.5"),
    ("int", "2147483648"),
    ("int", "-2147483649"),
    ("long", "9223372036854775808"),
    ("long", "-9223372036854775809"),
    ("double", "1e309"),
    ("double", "-1e309"),
])
def test_state_defaults_reject_jvm_invalid_numeric_values(
    value_type, invalid_default,
):
    section = _state_section(
        variables=[{
            "name": "balance", "owner": "player", "type": value_type,
            "unit": "currency", "default": invalid_default, "domain": "numeric",
        }],
    )
    with pytest.raises(ValueError, match="STRUCTURED_STATE_VARIABLE_DEFAULT"):
        normalize_structured_state_section(section)



def test_large_integer_currency_keeps_exact_value_and_rejects_invalid_writes(tmp_path):
    """Real compiled Java probe: state and input remain separate and exact."""
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    initial = "9007199254740993"  # 2**53+1: not representable as a double
    max_long = "9223372036854775807"
    section = _state_section(
        variables=[{
            "name": "credits", "owner": "player", "type": "long",
            "unit": "credits", "default": initial, "domain": "integer >= 0",
        }],
        invariants=[{
            "condition": {"kind": "compare", "op": ">=",
                          "left": {"kind": "state_ref", "name": "credits"},
                          "right": {"kind": "number", "value": "0"}},
            "enforcement": "no negative balance",
        }],
        updates=[
            {"trigger": "income", "owner": "server", "mutation": [{
                "target": "credits", "operator": "+=",
                "value": {"kind": "number", "value": "1"},
            }]},
            {"trigger": "fractional", "owner": "server", "mutation": [{
                "target": "credits", "operator": "+=",
                "value": {"kind": "number", "value": "0.5"},
            }]},
            {"trigger": "too_much", "owner": "server", "mutation": [{
                "target": "credits", "operator": "+=",
                "value": {"kind": "number", "value": "100"},
            }]},
            {"trigger": "bad_input", "owner": "server", "mutation": [{
                "target": "credits", "operator": "=",
                "value": {"kind": "context_ref", "name": "amount"},
            }]},
        ],
    )
    source = render_production_state_java(section, package_name="proof")
    assert "java.math.BigDecimal" in source
    (tmp_path / "AuthoredStateModel.java").write_text(source, encoding="utf-8")
    (tmp_path / "ExactCurrencyProbe.java").write_text(r"""package proof;
public class ExactCurrencyProbe {
    static void check(boolean value) {
        if (!value) throw new AssertionError("incorrect currency arithmetic/state");
    }
    static long credits(java.util.Map<String,Object> ctx) {
        return ((Number) AuthoredStateModel.getState("credits",ctx)).longValue();
    }
    public static void main(String[] args) {
        var ctx = new java.util.HashMap<String,Object>();
        ctx.put("player","player-1");
        ctx.put("credits",999L);
        check(credits(ctx) == 9007199254740993L);
        AuthoredStateModel.applyUpdate("income",ctx);
        check(credits(ctx) == 9007199254740994L);
        check(((Number)ctx.get("credits")).longValue() == 999L);
        try {
            AuthoredStateModel.applyUpdate("fractional",ctx);
            throw new AssertionError("fractional integer permitted");
        } catch (IllegalArgumentException expected) {
            check(expected.getMessage().contains("INTEGER_RANGE_OR_FRACTION"));
        }
        check(credits(ctx) == 9007199254740994L);
        ctx.put("amount", "not a number");
        try {
            AuthoredStateModel.applyUpdate("bad_input",ctx);
            throw new AssertionError("nonnumeric state write permitted");
        } catch (IllegalArgumentException expected) {}
        check(credits(ctx) == 9007199254740994L);
        AuthoredStateModel.setState("credits", 9223372036854775807L, ctx);
        check(credits(ctx) == 9223372036854775807L);
        try {
            AuthoredStateModel.applyUpdate("too_much",ctx);
            throw new AssertionError("integer overflow permitted");
        } catch (IllegalArgumentException expected) {
            check(expected.getMessage().contains("INTEGER_RANGE_OR_FRACTION"));
        }
        check(credits(ctx) == 9223372036854775807L);
        try {
            AuthoredStateModel.setState("not_declared",100L,ctx);
            throw new AssertionError("unknown state accepted");
        } catch (IllegalArgumentException expected) {
            check(expected.getMessage().contains("UNDECLARED_WRITE"));
        }
    }
}
""", encoding="utf-8")
    built = subprocess.run(
        [javac, "-d", str(tmp_path),
         str(tmp_path / "AuthoredStateModel.java"),
         str(tmp_path / "ExactCurrencyProbe.java")],
        capture_output=True, text=True, timeout=40, check=False,
    )
    assert built.returncode == 0, built.stderr
    executed = subprocess.run(
        [java, "-cp", str(tmp_path), "proof.ExactCurrencyProbe"],
        capture_output=True, text=True, timeout=40, check=False,
    )
    assert executed.returncode == 0, executed.stderr


def test_large_numeric_literal_and_numeric_comparison_use_lossless_java_bigdecimal():
    from minecraft_mod_ai.structured_state_runtime import compile_state_expr_ir

    literal = {"kind": "number", "value": "9007199254740993"}
    rendered = compile_state_expr_ir(literal)
    assert rendered == 'new java.math.BigDecimal("9007199254740993")'
    small = compile_state_expr_ir({"kind": "number", "value": "3"})
    assert small == 'Double.valueOf("3")'



def test_unrelated_global_write_does_not_require_player_owner_context(tmp_path):
    """Player invariants may not freeze an unrelated server-owned world state."""
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    section = _state_section(
        variables=[
            {"name": "credits", "owner": "player", "type": "long",
             "unit": "credits", "default": "0", "domain": "integer >= 0"},
            {"name": "world_phase", "owner": "server", "type": "int",
             "unit": "phase", "default": "0", "domain": "integer >= 0"},
        ],
        invariants=[{
            "condition": {
                "kind": "compare", "op": ">=",
                "left": {"kind": "state_ref", "name": "credits"},
                "right": {"kind": "number", "value": "0"},
            },
            "enforcement": "no negative credits",
        }],
    )
    src = render_production_state_java(section, package_name="proof")
    assert 'java.util.Set.of("credits")' in src
    (tmp_path / "AuthoredStateModel.java").write_text(src, encoding="utf-8")
    (tmp_path / "MixedOwnerProbe.java").write_text(r"""package proof;
public class MixedOwnerProbe {
    static void check(boolean value) { if (!value) throw new AssertionError(); }
    public static void main(String[] args) {
        AuthoredStateModel.setState("world_phase", 5L);
        check(((Number)AuthoredStateModel.getState("world_phase")).intValue() == 5);
        var player = java.util.Map.<String,Object>of("player", "player-1");
        try {
            AuthoredStateModel.setState("credits", -1L, player);
            throw new AssertionError("negative player state accepted");
        } catch (IllegalStateException expected) {}
        check(((Number)AuthoredStateModel.getState("credits",player)).longValue() == 0);
    }
}""", encoding="utf-8")
    compiled = subprocess.run(
        [javac, "-d", str(tmp_path), str(tmp_path / "AuthoredStateModel.java"),
         str(tmp_path / "MixedOwnerProbe.java")],
        capture_output=True, text=True, check=False, timeout=40,
    )
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run(
        [java, "-cp", str(tmp_path), "proof.MixedOwnerProbe"],
        capture_output=True, text=True, check=False, timeout=40,
    )
    assert executed.returncode == 0, executed.stderr



def test_scoped_snapshot_import_does_not_validate_unrelated_owner(tmp_path):
    """Import one player's data without requiring an unrelated team's identity."""
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    section = _state_section(
        variables=[
            {"name": "credits", "owner": "player", "type": "long",
             "unit": "credits", "default": "0", "domain": "integer >= 0"},
            {"name": "team_points", "owner": "team", "type": "long",
             "unit": "points", "default": "0", "domain": "integer >= 0"},
        ],
        invariants=[
            {"condition": {"kind": "compare", "op": ">=",
                           "left": {"kind": "state_ref", "name": "credits"},
                           "right": {"kind": "number", "value": "0"}},
             "enforcement": "credits nonnegative"},
            {"condition": {"kind": "compare", "op": ">=",
                           "left": {"kind": "state_ref", "name": "team_points"},
                           "right": {"kind": "number", "value": "0"}},
             "enforcement": "points nonnegative"},
        ],
    )
    source = render_production_state_java(section, package_name="proof")
    (tmp_path / "AuthoredStateModel.java").write_text(source, encoding="utf-8")
    (tmp_path / "ScopedImportProbe.java").write_text(r"""package proof;
public class ScopedImportProbe {
  static void check(boolean value) { if (!value) throw new AssertionError(); }
  public static void main(String[] args) {
    var player = java.util.Map.<String,Object>of("player", "player-7");
    var snapshot = new java.util.HashMap<String,Object>();
    snapshot.put("__mmm_scoped",true);
    snapshot.put("owner","player");
    snapshot.put("default",0L);
    snapshot.put("values",java.util.Map.of("player-7",11L));
    // Team identity is absent; its unrelated invariant must not interfere.
    AuthoredStateModel.importState("credits",snapshot);
    check(((Number)AuthoredStateModel.getState("credits",player)).longValue()==11L);
    var teamA = java.util.Map.<String,Object>of("team", "team-a");
    var teamB = java.util.Map.<String,Object>of("team", "team-b");
    AuthoredStateModel.setState("team_points", 3L, teamA);
    AuthoredStateModel.setState("team_points", 5L, teamB);
    check(((Number)AuthoredStateModel.getState("team_points",teamA)).longValue()==3);
    check(((Number)AuthoredStateModel.getState("team_points",teamB)).longValue()==5);
    try {
       AuthoredStateModel.getState("team_points",player);
       throw new AssertionError("team identity missing");
    } catch (IllegalArgumentException expected) {}
    snapshot.put("values",java.util.Map.of("player-7",-2L));
    try { AuthoredStateModel.importState("credits",snapshot);
      throw new AssertionError("negative restored credit accepted");
    } catch (IllegalStateException expected) {}
    check(((Number)AuthoredStateModel.getState("credits",player)).longValue()==11L);
  }
}""", encoding="utf-8")
    build = subprocess.run(
        [javac, "-d", str(tmp_path), str(tmp_path / "AuthoredStateModel.java"),
         str(tmp_path / "ScopedImportProbe.java")],
        capture_output=True, text=True, timeout=40,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run([java, "-cp", str(tmp_path), "proof.ScopedImportProbe"],
                         capture_output=True, text=True, timeout=40)
    assert run.returncode == 0, run.stderr



def test_ship_state_has_distinct_scoped_instances_in_java(tmp_path):
    """Two spacecraft must not share health/fuel merely because owner != player."""
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    section = _state_section(
        variables=[{
            "name": "hull", "owner": "ship", "type": "int",
            "unit": "health", "default": "100", "domain": "0..100",
        }],
        invariants=[{
            "condition": {
                "kind": "compare", "op": ">=",
                "left": {"kind": "state_ref", "name": "hull"},
                "right": {"kind": "number", "value": "0"},
            },
            "enforcement": "hull cannot be negative",
        }],
    )
    source = render_production_state_java(section, package_name="proof")
    assert '$mmmScopedOwners.put("hull", "ship");' in source
    (tmp_path / "AuthoredStateModel.java").write_text(source, encoding="utf-8")
    (tmp_path / "ShipScopeProbe.java").write_text(r"""package proof;
public class ShipScopeProbe {
    static void check(boolean yes) { if (!yes) throw new AssertionError(); }
    static long hull(java.util.Map<String,Object> ctx) {
        return ((Number)AuthoredStateModel.getState("hull",ctx)).longValue();
    }
    public static void main(String[] args) {
        var a = java.util.Map.<String,Object>of("ship","ship-a");
        var b = java.util.Map.<String,Object>of("ship","ship-b");
        AuthoredStateModel.setState("hull", 75L,a);
        check(hull(a)==75 && hull(b)==100);
        try { AuthoredStateModel.setState("hull",-1L,a);
          throw new AssertionError("bad hull accepted");
        } catch (IllegalStateException expected) {}
        check(hull(a)==75 && hull(b)==100);
        try { AuthoredStateModel.setState("hull",42L);
          throw new AssertionError("ship state unscoped");
        } catch (IllegalArgumentException expected) {}
    }
}""", encoding="utf-8")
    build = subprocess.run(
        [javac, "-d", str(tmp_path), str(tmp_path / "AuthoredStateModel.java"),
         str(tmp_path / "ShipScopeProbe.java")],
        capture_output=True, text=True, timeout=40,
    )
    assert build.returncode == 0, build.stderr
    execute = subprocess.run(
        [java, "-cp", str(tmp_path), "proof.ShipScopeProbe"],
        capture_output=True, text=True, timeout=40,
    )
    assert execute.returncode == 0, execute.stderr


def test_collection_state_declarations_are_structured_not_string_defaults():
    from minecraft_mod_ai.structured_state_runtime import (
        StateSymbolTable, state_concern_schema, mutations_schema,
    )
    section = _state_section(variables=[
        {"name": "farmable", "owner": "server", "type": "list",
         "unit": "crop_ids", "default": "[]", "domain": "crop roster"},
        {"name": "season_index", "owner": "server", "type": "map",
         "unit": "season_to_crop", "default": "{}", "domain": "season registry"},
    ])
    assert normalize_structured_state_section(section)["specification"] == section["specification"]
    schema = state_concern_schema("variables")["properties"]["type"]
    assert {"list", "map"} <= set(schema["enum"])
    owners = StateSymbolTable(section["specification"]["variables"])
    updates = mutations_schema(owners)["items"]["oneOf"]
    assert all(
        choice["properties"]["operator"]["enum"] == ["="]
        for choice in updates
    )
    source = render_production_state_java(section, package_name="proof")
    assert "java.util.List.of()" in source and "java.util.Map.of()" in source


def test_cycle_state_cannot_concatenate_itself_or_an_enum_value():
    section = _state_section(
        variables=[
            {"name": "season", "owner": "server", "type": "string",
             "unit": "season", "default": "spring",
             "domain": "spring|summer|autumn|winter"},
        ],
        updates=[{"trigger": "tick", "mutation": [
            {"target": "season", "operator": "+=",
             "value": {"kind": "state_ref", "name": "season"}}
        ]}],
    )
    with pytest.raises(ValueError, match="STRUCTURED_STATE_STRING_TRANSITION_INVALID"):
        normalize_structured_state_section(section)
    section["specification"]["updates"][0]["mutation"] = [{
        "target": "season", "operator": "=",
        "value": {"kind": "literal", "value": "summer"},
    }]
    normalize_structured_state_section(section)


def test_collection_state_is_type_checked_and_immutable_in_real_java(tmp_path):
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    section = _state_section(variables=[
        {"name": "roster", "owner": "server", "type": "list",
         "unit": "crop_ids", "default": "[]", "domain": "crop roster"},
        {"name": "registry", "owner": "server", "type": "map",
         "unit": "season_to_crop", "default": "{}", "domain": "season registry"},
    ])
    source = tmp_path / "AuthoredStateModel.java"
    source.write_text(render_production_state_java(section, package_name="proof"),
                      encoding="utf-8")
    probe = tmp_path / "CollectionStateProbe.java"
    probe.write_text(r'''package proof;
public class CollectionStateProbe {
    static void check(boolean yes) { if (!yes) throw new AssertionError(); }
    @SuppressWarnings("unchecked")
    public static void main(String[] args) {
        check(((java.util.List<?>) AuthoredStateModel.getState("roster")).isEmpty());
        check(((java.util.Map<?, ?>) AuthoredStateModel.getState("registry")).isEmpty());
        var crops = new java.util.ArrayList<String>(java.util.List.of("wheat", "carrot"));
        var table = new java.util.LinkedHashMap<String,Object>();
        table.put("spring", crops);
        AuthoredStateModel.setState("registry", table);
        AuthoredStateModel.setState("roster", crops);
        crops.add("pumpkin");
        table.put("summer", java.util.List.of("corn"));
        var stored = (java.util.Map<String,Object>)
                AuthoredStateModel.getState("registry");
        var roster = (java.util.List<String>)
                AuthoredStateModel.getState("roster");
        check(roster.equals(java.util.List.of("wheat", "carrot")));
        check(((java.util.List<?>) stored.get("spring")).size() == 2);
        check(!stored.containsKey("summer"));
        try { stored.put("hack", "value"); throw new AssertionError(); }
        catch (UnsupportedOperationException ok) {}
        try { ((java.util.List<String>) stored.get("spring")).add("hack");
              throw new AssertionError(); }
        catch (UnsupportedOperationException ok) {}
        try { AuthoredStateModel.setState("roster", "spring");
              throw new AssertionError(); }
        catch (IllegalArgumentException ok) {}
        try { AuthoredStateModel.importState("registry", java.util.Map.of(1, "bad"));
              throw new AssertionError(); }
        catch (IllegalArgumentException ok) {}
        check(stored.equals(AuthoredStateModel.exportState("registry")));
        AuthoredStateModel.setState("registry", java.util.Map.of());
        AuthoredStateModel.importState("registry", stored);
        check(stored.equals(AuthoredStateModel.getState("registry")));
        var cyclic = new java.util.ArrayList<Object>();
        cyclic.add(cyclic);
        try { AuthoredStateModel.setState("roster", cyclic);
              throw new AssertionError(); }
        catch (IllegalArgumentException ok) {}
    }
}''', encoding="utf-8")
    compiled = subprocess.run(
        [javac, "-d", str(tmp_path), str(source), str(probe)],
        text=True, capture_output=True, timeout=40,
    )
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run(
        [java, "-cp", str(tmp_path), "proof.CollectionStateProbe"],
        text=True, capture_output=True, timeout=40,
    )
    assert executed.returncode == 0, executed.stdout + executed.stderr
