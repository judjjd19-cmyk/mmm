"""Deterministic derived UI values use the actual declared state graph."""
from minecraft_mod_ai.source_ui_projection import formula_projection
from minecraft_mod_ai.structured_state_runtime import compile_state_expr_ir


STATES = {
    "amount": {"type": "int", "owner": "player"},
    "ready": {"type": "boolean", "owner": "player"},
    "inventory": {"type": "list", "owner": "player"},
}


def formula(expression, owner="r", **extra):
    return {"expression": expression, "source_requirement_id": owner, **extra}


def project(rows, name="result"):
    return formula_projection(name, requirement_id="r", states=STATES, formulae=rows)


def test_formula_chain_uses_transitive_state_and_exact_boolean_ir():
    rows = [formula("subtotal = amount + size(inventory)"),
            formula("result = ready and not (subtotal < 5)")]
    result = project(rows)
    assert result["type"] == "boolean"
    assert set(result["dependencies"]) == set(STATES)
    assert set(result["formula_dependencies"]) == {"subtotal"}
    assert result["projection"]["kind"] == "and"
    java = compile_state_expr_ir(result["projection"], declared=set(STATES), exact_numbers=True)
    assert "$mmmRead" in java and "inventory" in java and "amount" in java
    changed = project([formula("subtotal = amount + size(inventory) + 1"), rows[1]])
    assert changed["getter"] != result["getter"]
    assert changed["formula_sha256"] == result["formula_sha256"]


def test_invalid_or_unowned_formula_graph_never_becomes_a_default():
    for rows in (
        [formula("result = subtotal + amount"), formula("subtotal = result + 1")],
        [formula("result = subtotal + amount"), formula("subtotal = amount", owner="other")],
        [formula("result = subtotal + amount"), formula("subtotal = amount"),
         formula("subtotal = amount + 1")],
        [formula("result = subtotal + amount"), formula("subtotal = amount / 2", rounding="floor")],
        [formula("result = amount and ready")],
        [formula("result = unknown + amount")],
    ):
        assert project(rows) is None


def test_formula_expansion_is_bounded_before_source_generation():
    rows = [formula("f0 = amount")]
    rows.extend(formula(f"f{i} = f{i-1} + f{i-1}") for i in range(1, 12))
    rows.append(formula("result = f11"))
    assert project(rows) is None
