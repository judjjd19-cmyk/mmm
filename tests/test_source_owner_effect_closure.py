"""Owner-local method calls must reach actual effects."""
import pytest

from minecraft_mod_ai.java_region_parser import _parse, _name
from minecraft_mod_ai.source_owned_producers import verify_source_owner_effect

@pytest.mark.parametrize(("body", "helper", "expected"), [
    ("Owner.registerAux();", "", False),
    ("Owner.registerAux();", "Owner.registerAux();", False),
    ("Owner.registerAux();", "External.register(value);", True),
    ("registerAux();", "External.register(value);", True),
    ("return; Owner.registerAux();", "External.register(value);", False),
    ("if (false) Owner.registerAux();", "External.register(value);", False),
])
def test_source_owner_effect_closure(body, helper, expected):
    raw, root = _parse("class Owner { private static void produceSourcePartA() { "
                       + body + " } private static void registerAux() { "
                       + helper + " } }")
    nested = root.named_children[0]
    producer = next(n for n in nested.child_by_field_name("body").named_children
                    if n.type == "method_declaration" and _name(n, raw) == "produceSourcePartA")
    assert verify_source_owner_effect(raw, nested, producer) is expected
