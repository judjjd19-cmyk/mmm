"""Particle registry regression: the host produces actual registration, not a stub."""
import copy
import json

import pytest

from minecraft_mod_ai.host_verified_particle_registry import verified_particle_registry_source
from minecraft_mod_ai.construction_host_source import compose_host_java_source

R = "net.minecraft.core.Registry"
B = "net.minecraft.core.registries.BuiltInRegistries"
IDENTIFIER = "net.minecraft.resources.Identifier"
F = "net.fabricmc.fabric.api.particle.v1.FabricParticleTypes"
S = "net.minecraft.core.particles.SimpleParticleType"
P = "net.minecraft.core.particles.ParticleType"
STR = "java.lang.String"
OBJ = "java.lang.Object"


def _desc(name):
    return "Z" if name == "boolean" else "L" + name.replace(".", "/") + ";"


def _class(owner, superclass=""):
    return {"owner": owner, "kind": "CLASS", "name": owner.rsplit(".", 1)[-1],
            "access": 1, "superclass": superclass, "namespace": "OFFICIAL",
            "side": "COMMON", "source_path": "/inspected.jar", "source_hash": "abc"}


def _method(owner, name, parameters, returns):
    key = owner + "#" + name + "(" + "".join(map(_desc, parameters)) + ")" + _desc(returns)
    return key, {**_class(owner), "kind": "METHOD", "name": name, "access": 9,
                 "parameters": list(parameters), "return_type": returns, "throws": []}


def _symbols():
    rows = {x: _class(x, P if x == S else "") for x in (R, B, IDENTIFIER, F, S, P)}
    rows.update(dict([
        _method(F, "simple", (), S),
        _method(F, "simple", ("boolean",), S),
        _method(IDENTIFIER, "fromNamespaceAndPath", (STR, STR), IDENTIFIER),
        _method(R, "register", (R, IDENTIFIER, OBJ), OBJ),
        _method(R, "register", (R, STR, OBJ), OBJ),
    ]))
    rows[B + "#PARTICLE_TYPE" + _desc(R)] = {
        **_class(B), "kind": "FIELD", "name": "PARTICLE_TYPE",
        "access": 9, "return_type": R}
    return rows


SPEC = {"language": "java", "target_path": "src/main/java/example/DustRegistry.java",
        "side": "COMMON", "requirement": "Register the declared dust identity",
        "bindings": {"package_name": "example", "class_name": "DustRegistry",
                     "minecraft_version": "26.2", "fact_type": "PARTICLE_TYPE",
                     "module_config_json": json.dumps({"override_limiter": "false"})}}
CONTRACT = {"canonical_leaf": "minecraft/particle/registry",
            "bindings": {"mod_id": "testmod", "registry_path": "dust",
                         "fact_type": "PARTICLE_TYPE"},
            "identifiers": {"particle_identity": "testmod:dust"}}


def _render(spec=SPEC, symbols=None):
    return verified_particle_registry_source(
        spec, CONTRACT, _symbols() if symbols is None else symbols,
        package="example", name="DustRegistry")


def test_registration_uses_real_common_registry_and_factory():
    source = _render()
    assert R + ".register(" + B + ".PARTICLE_TYPE" in source
    assert IDENTIFIER + '.fromNamespaceAndPath("testmod", "dust")' in source
    assert F + ".simple(false)" in source
    assert "public static final " + S + " PARTICLE_TYPE" in source
    assert "public static void register()" in source
    assert "throw " not in source
    assert "net.minecraft.client" not in source


def test_legacy_duration_is_not_a_boolean_or_a_gameplay_implementation():
    spec = copy.deepcopy(SPEC)
    spec["bindings"]["module_config_json"] = json.dumps({"override_limiter": "1.5"})
    source = _render(spec)
    assert F + ".simple()" in source
    assert "1.5" not in source


def test_explicit_true_is_preserved_and_unverified_factory_fails():
    spec = copy.deepcopy(SPEC)
    spec["bindings"]["module_config_json"] = json.dumps({"override_limiter": "true"})
    assert F + ".simple(true)" in _render(spec)
    symbols = _symbols()
    symbols.pop(_method(F, "simple", ("boolean",), S)[0])
    with pytest.raises(ValueError, match="FACTORY_ABI_UNVERIFIED"):
        _render(spec, symbols)


def test_missing_or_planned_registry_field_is_not_evidence():
    symbols = _symbols()
    field = B + "#PARTICLE_TYPE" + _desc(R)
    symbols[field]["provenance"] = "construction_plan"
    with pytest.raises(ValueError, match="REGISTRY_FIELD_UNVERIFIED"):
        _render(symbols=symbols)


def test_string_overload_is_selected_only_when_verified():
    symbols = _symbols()
    symbols.pop(_method(R, "register", (R, IDENTIFIER, OBJ), OBJ)[0])
    assert '"testmod:dust"' in _render(symbols=symbols)
    symbols.pop(_method(R, "register", (R, STR, OBJ), OBJ)[0])
    with pytest.raises(ValueError, match="REGISTER_ABI_UNVERIFIED"):
        _render(symbols=symbols)


def test_custom_options_are_not_downgraded():
    spec = copy.deepcopy(SPEC)
    spec["bindings"]["module_config_json"] = json.dumps({"particle_options": {"color": "int"}})
    assert _render(spec) is None


def test_particle_route_compiles_and_never_asks_model(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "particle-registry-test")
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._evidence",
                        lambda *args, **kwargs: {"source": [], "class_members": [], "target_api": []})
    monkeypatch.setattr("minecraft_mod_ai.construction_coverage.record_authored_source_calls",
                        lambda *args, **kwargs: None)
    checked = []
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._verify_full_source",
                        lambda source, *args, **kwargs: checked.append(source))

    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Particle type registration is owned by host")
        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("Particle type registration is owned by host")

    context = {"target": {"loader": "fabric", "minecraft_version": "26.2"},
               "project_root": str(tmp_path), "java_classpath": ["/inspected.jar"],
               "symbols": _symbols(), "prerequisite_hashes": {},
               "authoring_contract": CONTRACT, "binding_pages": {}}
    generated = compose_host_java_source(NoModel(), SPEC, context,
                                         package="example", name="DustRegistry",
                                         owner="example.DustRegistry")
    assert checked == [generated]
    assert generated == _render()
