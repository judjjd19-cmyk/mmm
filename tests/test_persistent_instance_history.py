"""Execute generated Java handlers against serialized/reloaded owner instances.

The storage fixture models ValueInput/ValueOutput, not a Minecraft GameTest.
It exercises exact emitted dispatch and persistence fragments using javac.
"""
import shutil
import subprocess

import pytest

from minecraft_mod_ai.block_instance_history import (
    HISTORY_ENTITY_MEMBERS, HISTORY_LOAD, HISTORY_REGISTRY_MEMBERS, HISTORY_SAVE, history_contract,
)
from minecraft_mod_ai.block_instance_tick_abi import PARAMETERS, PROVENANCE
from minecraft_mod_ai.host_block_entity_shell import basic_block_entity_candidate_contract
from minecraft_mod_ai.sampled_history_compiler import (
    bind_sampled_history, render_history_members, render_sampled_dispatch,
)
from minecraft_mod_ai.sampled_value_transition import activation_options, render_value_predicate


def event():
    return {"event_owner": "demo.Registry", "event_id": "demo.Registry#INSTANCE_TICK",
            "event_interface": "demo.Registry.InstanceTickListener", "event_field": "INSTANCE_TICK",
            "method": "tick", "return_type": "void", "parameters": PARAMETERS,
            "block_id": "demo:device", "provenance": PROVENANCE}


def behavior():
    return {"behavior_id": "b", "trigger": "independent sampled condition", "effects": "apply work"}


def test_persistence_contract_is_exact_and_rejects_unstable_membership():
    inputs = [{"name": "sample", "type": "java.util.List", "snapshot_kind": "stable_membership",
               "item_types": ["example.RegistryObject"]}]
    assert not activation_options(event(), inputs)
    inputs[0]["item_types"] = ["java.lang.String"]
    assert len(activation_options(event(), inputs)) == 4
    row = behavior()
    base = history_contract(row, event(), "on_rising_edge", inputs)
    assert base != history_contract({**row, "effects": "changed"}, event(), "on_rising_edge", inputs)
    assert base != history_contract(row, {**event(), "block_id": "demo:other"}, "on_rising_edge", inputs)
    assert base != history_contract(row, event(), "while_true", inputs)
    assert base == history_contract(row, {**event(), "producer_source_sha256": "different"}, "on_rising_edge", inputs)
    mold = basic_block_entity_candidate_contract(package_name="demo.generated", class_name="Registry",
        mod_id="demo", subject="storage", minecraft_version="26.2", bound_block_subject="device")["render_mold"]
    assert mold.count(HISTORY_SAVE) == mold.count(HISTORY_LOAD) == 1
    assert mold.count(HISTORY_REGISTRY_MEMBERS) == 1
    assert mold.count(HISTORY_ENTITY_MEMBERS) == 1


def _compile(tmp_path, feature, program):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed")
    codec = tmp_path / "com/mojang/serialization/Codec.java"
    codec.parent.mkdir(parents=True)
    codec.write_text('''package com.mojang.serialization;
public class Codec<T> {
    public static final Codec<String> STRING = new Codec<>();
    public static <K,V> Codec<java.util.Map<K,V>> unboundedMap(Codec<K> key, Codec<V> value) { return new Codec<>(); }
}''')
    registry = tmp_path / "demo/Registry.java"
    registry.parent.mkdir()
    registry.write_text('''package demo;
public class Registry {
    static class BlockEntity { int dirty; void setChanged() { dirty++; } }
    static class Storage {
        java.util.Map<String, String> data;
        void store(String key, com.mojang.serialization.Codec<java.util.Map<String,String>> c, java.util.Map<String,String> value) { data = new java.util.HashMap<>(value); }
        java.util.Optional<java.util.Map<String,String>> read(String key, com.mojang.serialization.Codec<java.util.Map<String,String>> c) { return java.util.Optional.ofNullable(data); }
    }
    static class GeneratedBlockEntity extends BlockEntity {
''' + HISTORY_ENTITY_MEMBERS + '''
        void save(Storage output) {
''' + HISTORY_SAVE + '''        }
        void load(Storage input) {
''' + HISTORY_LOAD + '''        }
    }
''' + HISTORY_REGISTRY_MEMBERS + '''
    static GeneratedBlockEntity reload(GeneratedBlockEntity old) {
        Storage storage = new Storage(); old.save(storage);
        GeneratedBlockEntity result = new GeneratedBlockEntity(); result.load(storage); return result;
    }
    static class Feature {
''' + feature + '''
    }
    static void expect(int actual, int expected) { if (actual != expected) throw new AssertionError(actual + " != " + expected); }
    public static void main(String[] args) {
''' + program + '\n    }\n}\n')
    subprocess.run(["javac", "-d", str(tmp_path), str(codec), str(registry)], check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "demo.Registry"], check=True, capture_output=True, text=True)


def _dispatch(mode, kind, *, item_types=(), after_success=""):
    values, clocks = {}, {}
    inputs = [{"name": "sample", "type": kind, "snapshot_kind": "stable_membership", "item_types": list(item_types)}]
    bind_sampled_history(behavior(), event(), mode, inputs, "matchesBehavior" + "a" * 20, values, clocks)
    assert not list(render_history_members(clocks, values))
    transition, clock = values.get("b"), clocks.get("b")
    predicate = (render_value_predicate(transition, field=transition["field"], owner="owner")
                 if transition and not transition["guarded"] else "return allowed;")
    dispatch = render_sampled_dispatch(transition, clock, inputs=["owner", "sample"], condition="matches", effect="apply",
        arguments="owner, sample", tick="sample", after_success=after_success)
    assert "WeakHashMap" not in dispatch and "InstanceHistory" in dispatch
    return f'''
        int count, completions; boolean allowed = true, succeeds = true;
        boolean failEffect, failCompletion, reenter;
        boolean matches(BlockEntity owner, {kind} sample) {{ {predicate} }}
        boolean apply(BlockEntity owner, {kind} sample) {{
            if (!succeeds) return false;
            count++;
            if (reenter) {{ reenter = false; handle(owner, sample); }}
            if (failEffect) throw new IllegalStateException("effect failed");
            return true;
        }}
        void publish() {{
            completions++;
            if (failCompletion) throw new IllegalStateException("publication failed");
        }}
        void handle(BlockEntity owner, {kind} sample) {{ {dispatch} }}
'''


@pytest.mark.parametrize("mode", ["value_change_0", "value_transition_0", "guarded_value_change_0", "guarded_value_transition_0"])
def test_reload_preserves_value_history_and_independent_owners(tmp_path, mode):
    initial = int("value_change" in mode)
    feature = _dispatch(mode, "java.lang.String")
    _compile(tmp_path, feature, f'''
        Feature f = new Feature(); GeneratedBlockEntity a = new GeneratedBlockEntity(), b = new GeneratedBlockEntity();
        f.handle(a, null); expect(f.count, {initial});
        a = reload(a); f = new Feature(); f.handle(a, null); expect(f.count, 0);
        f.succeeds = false; f.handle(a, "N"); expect(f.count, 0);
        a = reload(a); f.succeeds = true; f.handle(a, "N"); expect(f.count, 1);
        a = reload(a); f.handle(a, "N"); expect(f.count, 1);
        f.handle(a, null); expect(f.count, 2);
        f.handle(b, null); expect(f.count, {initial + 2});
        f.handle(b, "N"); expect(f.count, {initial + 3});
    ''')


@pytest.mark.parametrize("kind,items,first,equivalent,changed", [
    ("java.util.List", ("java.lang.String",), 'java.util.List.of("ab", "c")', 'java.util.List.of("ab", "c")', 'java.util.List.of("a", "bc")'),
    ("java.util.Set", ("java.lang.String",), 'new java.util.LinkedHashSet<>(java.util.List.of("a", "b"))',
     'new java.util.LinkedHashSet<>(java.util.List.of("b", "a"))', 'java.util.Set.of("a", "c")'),
    ("double", (), "Double.NaN", "Double.longBitsToDouble(0x7ff8000000000001L)", "-0.0"),
])
def test_stable_membership_and_numeric_snapshot_equality(tmp_path, kind, items, first, equivalent, changed):
    _compile(tmp_path, _dispatch("value_change_0", kind, item_types=items), f'''
        Feature f = new Feature(); GeneratedBlockEntity a = new GeneratedBlockEntity();
        f.handle(a, {first}); expect(f.count, 1); a = reload(a); f = new Feature();
        f.handle(a, {equivalent}); expect(f.count, 0);
        f.handle(a, {changed}); expect(f.count, 1); a = reload(a);
        f.handle(a, {changed}); expect(f.count, 1);
    ''')


def test_saved_rising_edge_is_rearmed_only_by_false_sample(tmp_path):
    _compile(tmp_path, _dispatch("on_rising_edge", "long"), '''
        Feature f = new Feature(); GeneratedBlockEntity a = new GeneratedBlockEntity();
        f.handle(a, 0L); expect(f.count, 1); a = reload(a); f = new Feature();
        f.handle(a, 1L); expect(f.count, 0);
        f.allowed = false; f.handle(a, 2L); a = reload(a); f.allowed = true;
        f.succeeds = false; f.handle(a, 3L); expect(f.count, 0);
        a = reload(a); f.succeeds = true; f.handle(a, 3L); expect(f.count, 1);
    ''')


def test_saved_exact_clock_sample_deduplicates_repeated_and_adjacent_values(tmp_path):
    _compile(tmp_path, _dispatch("once_per_sample_value", "long"), '''
        Feature f = new Feature(); GeneratedBlockEntity a = new GeneratedBlockEntity();
        f.handle(a, 24000L); expect(f.count, 1); a = reload(a); f = new Feature();
        f.handle(a, 24000L); expect(f.count, 0);
        f.handle(a, 24001L); expect(f.count, 1);
        f.succeeds = false; f.handle(a, 24002L); a = reload(a); f.succeeds = true;
        f.handle(a, 24002L); expect(f.count, 2); f.handle(a, 24002L); expect(f.count, 2);
    ''')


@pytest.mark.parametrize("mode", ["value_change_0", "value_transition_0",
    "guarded_value_change_0", "guarded_value_transition_0", "on_rising_edge", "once_per_sample_value"])
@pytest.mark.parametrize("failure", ["failEffect", "failCompletion"])
def test_uncertain_sample_attempt_is_not_replayed_after_reload(tmp_path, mode, failure):
    feature = _dispatch(mode, "long", after_success="this.publish();")
    inputs = [{"name": "sample", "type": "long", "snapshot_kind": "stable_membership", "item_types": []}]
    key = history_contract(behavior(), event(), mode, inputs)["key"]
    before = ('f.handle(a, 0L);' if "value_transition" in mode else "")
    # The committed history must stay at its actual previous value, including
    # the baseline for non-initial value transitions.
    _compile(tmp_path, feature, f'''
        Feature f = new Feature(); GeneratedBlockEntity a = new GeneratedBlockEntity();
        {before}
        String old = readInstanceHistory(a, "{key}");
        f.{failure} = true;
        try {{ f.handle(a, 1L); throw new AssertionError("expected failure"); }}
        catch (IllegalStateException expected) {{}}
        expect(f.count, 1);
        if (!java.util.Objects.equals(old, readInstanceHistory(a, "{key}")))
            throw new AssertionError("partial attempt committed history");
        a = reload(a); f = new Feature();
        f.handle(a, 1L); f.handle(a, 2L); expect(f.count, 0);
        GeneratedBlockEntity b = new GeneratedBlockEntity();
        {"f.handle(b, 0L);" if "value_transition" in mode else ""}
        f.handle(b, 1L); expect(f.count, 1); expect(f.completions, 1);
    ''')


@pytest.mark.parametrize("mode", ["value_change_0", "on_rising_edge", "once_per_sample_value"])
def test_reentrant_sample_attempt_is_not_executed_twice(tmp_path, mode):
    _compile(tmp_path, _dispatch(mode, "long", after_success="this.publish();"), '''
        Feature f = new Feature(); GeneratedBlockEntity a = new GeneratedBlockEntity();
        f.reenter = true; f.handle(a, 1L);
        expect(f.count, 1); expect(f.completions, 1);
        a = reload(a); f = new Feature(); f.handle(a, 1L); expect(f.count, 0);
    ''')
