"""Block-scoped state has an actual server world and target coordinate."""
from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
from minecraft_mod_ai.host_callback_state_context import (
    _identity,
    callback_state_owner_conflicts,
    render_callback_state_context,
)
from minecraft_mod_ai.structured_state_runtime import CALLBACK_STATE_SCOPE_CHOICES

LEVEL = "net.minecraft.world.level.Level"
SERVER = "net.minecraft.server.level.ServerLevel"
KEY = "net.minecraft.resources.ResourceKey"
ID = "net.minecraft.resources.Identifier"
POS = "net.minecraft.core.BlockPos"
HIT = "net.minecraft.world.phys.BlockHitResult"


def _api(*, pack=True):
    symbols = {kind: {"kind": "CLASS", "owner": kind, "access": 1}
               for kind in (LEVEL, SERVER, KEY, ID, POS, HIT)}
    symbols[SERVER]["superclass"] = LEVEL
    methods = [(LEVEL, "dimension", KEY), (KEY, "identifier", ID),
               (HIT, "getBlockPos", POS)]
    if pack:
        methods.append((POS, "asLong", "long"))
    for owner, name, result in methods:
        symbols[owner + "#" + name] = {
            "kind": "METHOD", "owner": owner, "name": name,
            "access": 1, "parameters": [], "return_type": result,
        }
    return FileAPIEvidence(symbols, target_path="src/main/java/example/Feature.java",
                           owner="example.Feature")


def test_actual_clicked_position_and_dimension_are_required():
    assert "block" in CALLBACK_STATE_SCOPE_CHOICES
    inputs = [(LEVEL, "level"), (HIT, "hit")]
    identity = _identity(_api(), inputs, "block")
    assert identity is not None
    expression, getter = identity
    assert f"level instanceof {SERVER}" in expression
    assert 'dimension().identifier().toString() + ":" + hit.getBlockPos().asLong()' in expression
    assert getter == "toString()"
    assert "hit == null" in expression
    assert _identity(_api(), [(LEVEL, "level")], "block") is None
    assert _identity(_api(), [(HIT, "hit")], "block") is None
    # An event exposing both the position and hit result is admissible only
    # with the actual packed-coordinate equality guard.
    combined = _identity(_api(), inputs + [(POS, "other")], "block")
    assert combined is not None
    assert "other == null" in combined[0]
    assert "hit == null" in combined[0]
    assert "hit.getBlockPos() == null" in combined[0]
    assert "other.asLong() != hit.getBlockPos().asLong()" in combined[0]
    assert _identity(_api(), inputs + [(POS, "other"), (POS, "extra")], "block") is None
    assert _identity(_api(pack=False), inputs, "block") is None
    direct = _identity(_api(), [(SERVER, "world"), (POS, "pos")], "block")
    assert direct is not None and "pos.asLong()" in direct[0]


def test_block_scope_admission_and_lowering_use_same_identity():
    behavior = {"behavior_id": "fixture", "state_reads": ["growth"],
                "state_writes": ["growth"]}
    owners = {"growth": "block"}
    api = _api()
    assert callback_state_owner_conflicts(
        {"parameters": [LEVEL, HIT]}, behavior, owners, api) == ()
    assert callback_state_owner_conflicts(
        {"parameters": [LEVEL]}, behavior, owners, api) == ("block",)
    identity = _identity(api, [(LEVEL, "level"), (HIT, "hit")], "block")
    frame = {"kind": "method", "prefix": f"boolean f({LEVEL} level, {HIT} hit) {{",
             "suffix": "}", "host_callback_state_contexts": {"block": identity}}
    code, context = render_callback_state_context(frame)
    assert "return false;" in code[1]
    assert 'Map.entry("block", ' in code[-1]
    assert context in code[-1]

def test_block_state_isolated_and_persistent_in_generated_java(tmp_path):
    import shutil
    import subprocess

    import pytest

    from minecraft_mod_ai.production_state_compiler import render_production_state_java

    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    section = {"specification": {
        "variables": [{"name": "progress", "owner": "block", "type": "long",
                       "unit": "steps", "default": "0", "domain": "integer >= 0"}],
        "transitions": [], "invariants": [], "initialization": [],
        "updates": [], "cleanup": [], "concurrency": [],
    }}
    state = tmp_path / "AuthoredStateModel.java"
    state.write_text(render_production_state_java(section, package_name="proof"))
    probe = tmp_path / "BlockStateProbe.java"
    probe.write_text("""package proof;
public class BlockStateProbe {
 static long read(java.util.Map<String,Object> c) {
  return ((Number)AuthoredStateModel.getState("progress", c)).longValue();
 }
 static void check(boolean ok) { if (!ok) throw new AssertionError(); }
 public static void main(String[] args) {
  var a = java.util.Map.<String,Object>of("block", "minecraft:overworld:123");
  var b = java.util.Map.<String,Object>of("block", "minecraft:overworld:456");
  var c = java.util.Map.<String,Object>of("block", "minecraft:the_nether:123");
  AuthoredStateModel.setState("progress", 7L, a);
  AuthoredStateModel.setState("progress", 9L, b);
  check(read(a) == 7 && read(b) == 9 && read(c) == 0);
  Object saved = AuthoredStateModel.exportState("progress");
  AuthoredStateModel.clearScopedState();
  check(read(a) == 0 && read(b) == 0 && read(c) == 0);
  AuthoredStateModel.importState("progress", saved);
  check(read(a) == 7 && read(b) == 9 && read(c) == 0);
  try {
   AuthoredStateModel.setState("progress", 100L, java.util.Map.of());
   throw new AssertionError();
  } catch (IllegalArgumentException expected) {}
 }
}""")
    compiled = subprocess.run([javac, "-d", str(tmp_path), str(state), str(probe)],
                              capture_output=True, text=True, timeout=30)
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run([java, "-cp", str(tmp_path), "proof.BlockStateProbe"],
                              capture_output=True, text=True, timeout=30)
    assert executed.returncode == 0, executed.stderr
