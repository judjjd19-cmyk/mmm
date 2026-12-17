"""The physical state transport uses the actual bound block entity, not a second map."""
import pytest

from minecraft_mod_ai.placed_instance_state_runtime import validate_fields, bind_state_runtime, registry_members
from minecraft_mod_ai.production_state_compiler import render_production_state_java
from minecraft_mod_ai.host_block_entity_shell import basic_block_entity_candidate_contract


def variables():
    return [
        {"name": "phase", "owner": "block", "type": "int", "unit": "unitless", "default": "0", "domain": "0 to 3"},
        {"name": "ready", "owner": "block", "type": "boolean", "unit": "unitless", "default": "false", "domain": "boolean"},
        {"name": "player_points", "owner": "player", "type": "int", "unit": "unitless", "default": "0", "domain": "nonnegative"},
    ]


def test_exact_fields_and_host_mold():
    assert validate_fields(["ready", "phase"], variables()) == ("phase", "ready")
    for fields in (["missing"], ["player_points"], ["phase", "phase"]):
        with pytest.raises(ValueError):
            validate_fields(fields, variables())
    section = {"specification": {"variables": variables()}}
    ordinary = render_production_state_java(section, package_name="example")
    placed = render_production_state_java(section, package_name="example", placed_fields=["phase", "ready"])
    assert "runPlacedState(" not in ordinary
    assert 'java.util.Set.of("phase", "ready")' in placed
    assert "PLACED_STATE_LIVE_OWNER_REQUIRED" in placed
    assert "PLACED_STATE_EXPORT_FORBIDDEN" in placed
    assert "PLACED_STATE_IMPORT_FORBIDDEN" in placed
    assert "commit.accept(after, java.util.Map.copyOf(encoded));" in placed
    assert "$mmmPlacedActive.remove();" in placed
    with pytest.raises(ValueError, match="CANONICAL_MOLD_DRIFT"):
        bind_state_runtime("class Fake {}", ["phase"], variables())


def test_bound_registry_persistence_and_exact_type_set():
    mold = basic_block_entity_candidate_contract(package_name="example.generated", class_name="Storage",
        mod_id="example", subject="storage", minecraft_version="26.2",
        bound_block_subjects=("first", "second"))["render_mold"]
    assert mold.count('output.store("mmmPlacedState"') == 1
    assert mold.count('input.read("mmmPlacedState"') == 1
    assert "actual != BLOCK_0 && actual != BLOCK_1" in mold
    assert "java.util.Map.copyOf(instance.mmmPlacedState)" in mold
    assert "instance.setChanged();" in mold
    assert "actual != BLOCK" in registry_members(1)


def test_creator_uuid_is_isolated_persistent_and_write_once(tmp_path):
    import shutil
    import subprocess
    from minecraft_mod_ai.placed_instance_state_runtime import ACTOR_MEMBERS, ENTITY_MEMBERS, LOAD, SAVE
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java toolchain unavailable")
    registry = registry_members(1)
    # Execute generated lifecycle methods with an in-memory typed save transport.
    source = """import java.util.*;
public class ActorTest {
    record Codec<T>() { static final Codec<String> STRING = new Codec<>(); }
    static final Codec<Map<String,String>> MMM_INSTANCE_HISTORY_CODEC = new Codec<>();
    static class Data {
        final Map<String,Object> data = new HashMap<>();
        <T> void store(String key, Codec<T> codec, T value) { data.put(key, value); }
        @SuppressWarnings("unchecked")
        <T> Optional<T> read(String key, Codec<T> codec) { return Optional.ofNullable((T)data.get(key)); }
    }
    static class BlockEntity {
        boolean removed;
        boolean isRemoved() { return removed; }
        void setChanged() {}
    }
    static class GeneratedBlockEntity extends BlockEntity {
""" + ENTITY_MEMBERS + """
        void save(Data output) {
""" + SAVE + """
        }
        void load(Data input) {
""" + LOAD + """
        }
    }
""" + registry[registry.index(ACTOR_MEMBERS):] + """
    public static void main(String[] args) {
        var a = new GeneratedBlockEntity();
        var b = new GeneratedBlockEntity();
        var first = UUID.randomUUID();
        var second = UUID.randomUUID();
        assert placementActor(a) == null;
        createdStateCommit(first).accept(a, Map.of("phase", "1"));
        createdStateCommit(second).accept(b, Map.of());
        commitPlacedState(a, Map.of("phase", "2"));
        assert first.equals(placementActor(a)) && second.equals(placementActor(b));
        var saved = new Data();
        a.save(saved);
        var restored = new GeneratedBlockEntity();
        restored.load(saved);
        assert first.equals(placementActor(restored));
        assert snapshotPlacedState(restored).equals(Map.of("phase", "2"));
        try {
            createdStateCommit(second).accept(restored, Map.of());
            throw new AssertionError();
        } catch (IllegalStateException expected) {}
        assert first.equals(placementActor(restored));
        restored.removed = true;
        assert placementActor(restored) == null;
        a.load(new Data());
        assert placementActor(a) == null;
        saved.data.put("mmmPlacementActor", "x".repeat(36));
        b.load(saved);
        assert placementActor(b) == null;
    }
}
"""
    path = tmp_path / "ActorTest.java"
    path.write_text(source.replace("com.mojang.serialization.Codec", "Codec"), encoding="utf-8")
    subprocess.run(["javac", str(path)], check=True, cwd=tmp_path)
    subprocess.run(["java", "-ea", "-cp", str(tmp_path), "ActorTest"], check=True, cwd=tmp_path)
