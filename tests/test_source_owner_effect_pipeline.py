import pytest
from minecraft_mod_ai.source_owned_producers import frame_source_owner_effect, verify_source_owner_effect
from minecraft_mod_ai.host_java_statement_author import _executable_effect
from minecraft_mod_ai.host_java_member_escalation import validate_complete_source_member
from minecraft_mod_ai.java_region_parser import _parse, _name

@pytest.mark.parametrize("helpers,body,expected", [
    (["private static void update(){ Registry.register(1); }"], "update();", True),
    (["private static void update(){ return; }"], "update();", False),
    (["private static void update(){ update(); }"], "update();", False),
    (["private static void a(){ b(); }", "private static void b(){ Registry.register(1); }"], "a();", True),
    (["private static void a(){ b(); }", "private static void b(){ a(); }"], "a();", False),
    (["private static void syncSourcePartFake(){ Registry.register(1); }"], "syncSourcePartFake();", False),
    (["private static void update(int x){ Registry.register(x); }"], "update();", False),
    ([], "Owner.update();", False),
])
def test_initial_and_final_effect_verification_share_real_helper_bodies(helpers, body, expected):
    frame = {"kind": "method", "prefix": "private static void produceSourcePartX(){",
             "suffix": "}", "host_single_source_record": "record[0]",
             "host_source_producer_owner": "Owner", "host_completed_owner_auxiliaries": helpers}
    resolver = frame_source_owner_effect(frame)
    assert _executable_effect(body, source_connection=True, owned_method_effect=resolver) is expected
    raw, tree = _parse("class Owner {" + "".join(helpers) + frame["prefix"] + body + "}}")
    nested = tree.named_children[0]
    producer = next(n for n in nested.child_by_field_name("body").named_children
                    if _name(n, raw) == "produceSourcePartX")
    assert verify_source_owner_effect(raw, nested, producer) is expected
    if expected:
        assert validate_complete_source_member({"implementation": body}, frame, True)
    else:
        with pytest.raises(ValueError, match="EFFECT_REQUIRED"):
            validate_complete_source_member({"implementation": body}, frame, True)


@pytest.mark.parametrize("body,expected", [
    ("catalog = java.util.List.of(Item.KEY);", True),
    ("java.util.List catalog; catalog = java.util.List.of(Item.KEY);", False),
])
def test_static_owner_field_assignment_is_bound_through_replay(body, expected):
    frame = {"kind": "method", "prefix": "private static void produceSourcePartX(){",
             "suffix": "}", "host_single_source_record": "record[0]",
             "host_source_producer_owner": "Owner", "host_completed_owner_auxiliaries": [],
             "host_source_owner_fields": ["catalog"]}
    raw, tree = _parse("class Owner { private static java.util.List catalog; "
                       + frame["prefix"] + body + "}}")
    nested = tree.named_children[0]
    producer = next(n for n in nested.child_by_field_name("body").named_children
                    if n.type == "method_declaration")
    assert verify_source_owner_effect(raw, nested, producer) is expected
    if expected:
        assert validate_complete_source_member({"implementation": body}, frame, True)
    else:
        with pytest.raises(ValueError, match="EFFECT_REQUIRED"):
            validate_complete_source_member({"implementation": body}, frame, True)
