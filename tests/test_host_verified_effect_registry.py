"""Registry producer contracts, independent of any particular mod request."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from minecraft_mod_ai.host_verified_effect_registry import verified_effect_registry_source
from minecraft_mod_ai.host_verified_registry_value import _descriptor

REGISTRY = "net.minecraft.core.Registry"
BUILTIN = "net.minecraft.core.registries.BuiltInRegistries"
IDENTIFIER = "net.minecraft.resources.Identifier"
EFFECT = "net.minecraft.world.effect.MobEffect"
CATEGORY = "net.minecraft.world.effect.MobEffectCategory"
STRING = "java.lang.String"
OBJECT = "java.lang.Object"


def inventory():
    rows = {}
    for owner in (REGISTRY, BUILTIN, IDENTIFIER, EFFECT, CATEGORY):
        rows[owner] = {"kind": "CLASS", "owner": owner, "name": owner.rsplit(".", 1)[-1],
                       "access": 1, "namespace": "OFFICIAL", "source_hash": "fixture",
                       "source_path": "fixture.jar", "side": "COMMON"}
    def method(owner, name, args, returns, access):
        kind = "CONSTRUCTOR" if name == "<init>" else "METHOD"
        desc = "(" + "".join(_descriptor(x) for x in args) + ")" + _descriptor(returns)
        rows[owner + "#" + name + desc] = {**rows[owner], "kind": kind, "name": name,
            "access": access, "parameters": list(args), "return_type": returns, "throws": []}
    method(EFFECT, "<init>", (CATEGORY, "int"), "void", 4)
    method(REGISTRY, "register", (REGISTRY, IDENTIFIER, OBJECT), OBJECT, 9)
    method(IDENTIFIER, "fromNamespaceAndPath", (STRING, STRING), IDENTIFIER, 9)
    for owner, field, type_ in [(BUILTIN, "MOB_EFFECT", REGISTRY),
            *((CATEGORY, item, CATEGORY) for item in ("BENEFICIAL", "HARMFUL", "NEUTRAL"))]:
        rows[owner + "#" + field + _descriptor(type_)] = {
            **rows[owner], "kind": "FIELD", "name": field, "return_type": type_, "access": 9}
    return rows


def render(category, color, *, name="EffectRegistration", path="example", symbols=None,
           beneficial=None, router=None):
    identity = {"minecraft_version": "26.2", "mod_id": "proof", "registry_path": path,
                "fact_type": "STATUS_EFFECT"}
    config = {"category": category, "color": color}
    if beneficial is not None:
        config["beneficial"] = beneficial
    spec = {"language": "java", "side": "COMMON",
            "bindings": {**identity, "module_config_json": json.dumps(config)}}
    contract = {"canonical_leaf": "minecraft/effect/registry", "bindings": identity,
                "identifiers": {"effect_identity": "proof:" + path}}
    return verified_effect_registry_source(
        router, spec, contract, inventory() if symbols is None else symbols,
        package="proof", name=name)


@pytest.mark.parametrize("category", ["beneficial", "harmful", "neutral"])
def test_concrete_value_uses_selected_category_and_no_model(category):
    source = render(category, "#123abc")
    assert CATEGORY + "." + category.upper() in source
    assert "super(category, color)" in source
    assert "0x123ABC" in source
    assert "public static void register()" in source
    assert "public static final " + EFFECT + " EFFECT" in source
    assert REGISTRY + ".register(" + BUILTIN + ".MOB_EFFECT" in source
    assert 'fromNamespaceAndPath("proof", "example")' in source
    assert "throw " not in source


def test_legacy_type_confusion_repaired_without_default_or_prompt_match():
    # This applies to any approved true flag + obsolete category vocabulary.
    for legacy in ("misc", "ambient", "monster"):
        assert render(legacy, "1a2b3c", beneficial="true") == render("beneficial", "#1a2b3c")
    with pytest.raises(ValueError, match="CATEGORY_CONFLICT"):
        render("harmful", "#112233", beneficial=True)


def test_missing_registry_and_inaccessible_constructor_are_not_producers():
    rows = inventory()
    del rows[BUILTIN + "#MOB_EFFECT" + _descriptor(REGISTRY)]
    with pytest.raises(ValueError, match="REGISTRY_FIELD_UNVERIFIED"):
        render("neutral", "#112233", symbols=rows)
    rows = inventory()
    rows[EFFECT + "#<init>(" + _descriptor(CATEGORY) + "I)V"]["access"] = 2
    with pytest.raises(ValueError, match="CONSTRUCTOR_ABI_UNVERIFIED"):
        render("neutral", "#112233", symbols=rows)


def test_missing_exact_category_cannot_change_approved_semantics():
    rows = inventory()
    del rows[CATEGORY + "#NEUTRAL" + _descriptor(CATEGORY)]
    with pytest.raises(ValueError, match="CATEGORY_ABI_UNVERIFIED"):
        render("neutral", "#112233", symbols=rows, beneficial=False)


def test_effect_retry_keeps_accepted_category_and_reopens_rejected_color(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "effect-publication")
    answers = iter(["unresolved", "neutral", "unresolved", "#b7A202"])

    class Backend:
        def generate_text(self, role, messages, **kwargs):
            return json.dumps(next(answers))

    def generate():
        router = JournaledConstructionRouter(
            Backend(), tmp_path, {"side": "COMMON"},
            {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}})
        return render(None, None, router=router)

    with pytest.raises(ValueError, match="CATEGORY_UNRESOLVED"):
        generate()
    with pytest.raises(ValueError, match="COLOR_UNRESOLVED"):
        generate()
    source = generate()
    assert CATEGORY + ".NEUTRAL, 0xB7A202" in source
    assert generate() == source


def test_registry_source_compiles_and_produces_distinct_values_via_loader(tmp_path):
    # A real javac/java execution against independent registry fixtures verifies
    # the producer and startup path, not Minecraft gameplay.
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK not installed")
    from minecraft_mod_ai.host_fabric_initializer_wiring import wire_completed_fabric_java
    root = tmp_path / "src/main/java"
    root.mkdir(parents=True)
    def write(owner, value):
        path = root / (owner.replace(".", "/") + ".java")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
    write(IDENTIFIER, """package net.minecraft.resources;
public record Identifier(String namespace, String path) {
 public static Identifier fromNamespaceAndPath(String n,String p) { return new Identifier(n,p); }
}""")
    write(REGISTRY, """package net.minecraft.core;
import java.util.*;
import net.minecraft.resources.Identifier;
public class Registry<T> {
 public final Map<Identifier,T> values = new HashMap<>();
 public static <T,V extends T> V register(Registry<T> registry,Identifier id,V value) {
   if(value == null || registry.values.putIfAbsent(id,value) != null) throw new IllegalStateException();
   return value;
 }
}""")
    write(CATEGORY, """package net.minecraft.world.effect;
public enum MobEffectCategory { BENEFICIAL,HARMFUL,NEUTRAL }""")
    write(EFFECT, """package net.minecraft.world.effect;
public class MobEffect {
 public final MobEffectCategory category; public final int color;
 protected MobEffect(MobEffectCategory c,int v) { category=c;color=v; }
}""")
    write(BUILTIN, """package net.minecraft.core.registries;
import net.minecraft.core.Registry; import net.minecraft.world.effect.MobEffect;
public class BuiltInRegistries { public static final Registry<MobEffect> MOB_EFFECT=new Registry<>(); }""")
    write("net.fabricmc.api.ModInitializer", """package net.fabricmc.api;
public interface ModInitializer { void onInitialize(); }""")
    approved = []
    for name, path, category, color in (
            ("FirstRegistry", "alpha", "harmful", "#ABCDEF"),
            ("SecondRegistry", "beta", "neutral", "#FEDCBA")):
        write("proof." + name, render(category, color, name=name, path=path))
        approved.append(("src/main/java/proof/" + name + ".java", "minecraft/effect/registry"))
    metadata = tmp_path / "src/main/resources/fabric.mod.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({"id": "proof", "entrypoints": {"main": []}}))
    wire_completed_fabric_java(tmp_path, approved)
    entrypoints = json.loads(metadata.read_text())["entrypoints"]["main"]
    assert len(entrypoints) == 2
    calls = "\n".join("new " + owner + "().onInitialize();" for owner in entrypoints)
    write("proof.Probe", """package proof;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.Identifier;
import net.minecraft.world.effect.MobEffectCategory;
public class Probe {
 public static void main(String[] args) {
""" + calls + calls + """
 var values=BuiltInRegistries.MOB_EFFECT.values;
 if(values.size()!=2) throw new AssertionError("registry cardinality");
 var a=values.get(new Identifier("proof","alpha"));
 var b=values.get(new Identifier("proof","beta"));
 if(a!=FirstRegistry.EFFECT || b!=SecondRegistry.EFFECT || a==b ||
    a.category!=MobEffectCategory.HARMFUL || b.category!=MobEffectCategory.NEUTRAL ||
    a.color!=0xABCDEF || b.color!=0xFEDCBA) throw new AssertionError("registry identity or type");
 }
}""")
    classes = tmp_path / "classes"
    classes.mkdir()
    compiled = subprocess.run([javac, "-proc:none", "-d", str(classes),
                               *map(str, root.rglob("*.java"))], capture_output=True, text=True, timeout=90)
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run([java, "-cp", str(classes), "proof.Probe"],
                              capture_output=True, text=True, timeout=30)
    assert executed.returncode == 0, executed.stderr
