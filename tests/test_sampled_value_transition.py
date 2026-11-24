"""Actual Java runtime tests of the generic snapshot transition compiler."""
import shutil
import subprocess

import pytest

from minecraft_mod_ai.sampled_value_transition import (
    activation_options, history_field_name, render_history_field,
    render_value_dispatch, render_value_predicate, resolve_activation,
)


OWNER = {"parameters": ["net.minecraft.server.level.ServerLevel"]}
FIELD = history_field_name("0123456789abcdef0123")


def test_snapshot_types_and_owner_are_checked():
    rows = [
        {"name": "number", "type": "int"},
        {"name": "unknown", "type": "java.util.List"},
        {"name": "stable", "type": "java.util.Set", "snapshot_kind": "stable_membership"},
    ]
    choices = activation_options(OWNER, rows)
    assert len(choices) == 8
    assert "value_change_0" in choices and "value_change_2" in choices
    assert "value_change_1" not in choices
    assert not activation_options({"parameters": ["int"]}, rows)
    with pytest.raises(ValueError, match="UNBOUND"):
        resolve_activation("value_change_1", OWNER, rows)


@pytest.mark.parametrize("mode", ["value_change_0", "value_transition_0",
                                 "guarded_value_change_0", "guarded_value_transition_0"])
@pytest.mark.parametrize("kind", ["int", "java.util.List", "java.util.Set"])
def test_generated_java_executes_each_value_transition(tmp_path, mode, kind):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed")
    row = {"name": "sample", "type": kind, "snapshot_kind": "stable_membership"}
    plan = resolve_activation(mode, OWNER, [row])
    history = render_history_field(FIELD, "Object")
    predicate = ("return allowed;" if plan["guarded"] else
                 render_value_predicate(plan, field=FIELD, owner="owner"))
    dispatch = render_value_dispatch(
        plan, field=FIELD, owner="owner", condition="matches", effect="apply",
        arguments="owner, sample")
    if kind == "int":
        a, b = "1", "2"
    else:
        collection = "java.util.ArrayList" if kind.endswith("List") else "java.util.HashSet"
        a = "new " + collection + "(java.util.List.of(1))"
        b = "new " + collection + "(java.util.List.of(2))"
    initial = 1 if plan["apply_initial"] else 0
    source = f"""
    public class TransitionTest {{
        {history}
        int count = 0;
        boolean allowed = true, succeed = true;
        boolean matches(Object owner, {kind} sample) {{ {predicate} }}
        boolean apply(Object owner, {kind} sample) {{
            if (!succeed) return false;
            ++count;
            return true;
        }}
        void handle(Object owner, {kind} sample) {{ {dispatch} }}
        void expect(int n) {{ if (count != n) throw new AssertionError(count + " != " + n); }}
        public static void main(String[] args) {{
            TransitionTest x = new TransitionTest();
            Object a = new Object(), b = new Object();
            x.handle(a, {a}); x.expect({initial});
            x.handle(a, {a}); x.expect({initial});
            x.succeed = false;
            x.handle(a, {b}); x.expect({initial});
            x.succeed = true;
            x.handle(a, {b}); x.expect({initial + 1});
            x.handle(a, {b}); x.expect({initial + 1});
            x.handle(a, {a}); x.expect({initial + 2});
            x.handle(b, {a}); x.expect({initial * 2 + 2});
            x.handle(b, {b}); x.expect({initial * 2 + 3});
            x.handle(a, {a}); x.expect({initial * 2 + 3});
        }}
    }}
    """
    path = tmp_path / "TransitionTest.java"
    path.write_text(source, encoding="utf-8")
    subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "TransitionTest"],
                   check=True, capture_output=True, text=True)


def test_snapshot_is_detached_from_collection_container(tmp_path):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed")
    plan = resolve_activation("value_change_0", OWNER, [{
        "name": "sample", "type": "java.util.List", "snapshot_kind": "stable_membership",
    }])
    history = render_history_field(FIELD, "Object")
    predicate = render_value_predicate(plan, field=FIELD, owner="owner")
    dispatch = render_value_dispatch(plan, field=FIELD, owner="owner",
                                     condition="matches", effect="apply",
                                     arguments="owner, sample")
    src = f"""
    public class CopyTest {{
        {history}
        int calls;
        boolean matches(Object owner, java.util.List sample) {{ {predicate} }}
        boolean apply(Object owner, java.util.List sample) {{ calls++; return true; }}
        void handle(Object owner, java.util.List sample) {{ {dispatch} }}
        public static void main(String[] args) {{
            CopyTest x = new CopyTest();
            Object owner = new Object();
            java.util.List<Integer> values = new java.util.ArrayList<>();
            values.add(1); x.handle(owner, values);
            values.add(2); x.handle(owner, values);
            x.handle(owner, values);
            if (x.calls != 2) throw new AssertionError(x.calls);
        }}
    }}
    """
    path = tmp_path / "CopyTest.java"
    path.write_text(src, encoding="utf-8")
    subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "CopyTest"], check=True, capture_output=True, text=True)
