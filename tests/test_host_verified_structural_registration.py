"""The registry owner must emit typed, persistent values and a Fabric entrypoint."""
import json
import os
import subprocess
import zipfile

import pytest

from minecraft_mod_ai import host_verified_data_component as data
from minecraft_mod_ai import host_verified_effect_registry as effects
from minecraft_mod_ai.construction_contract import construction_contract
from minecraft_mod_ai.construction_host_source import _structural_source

_FIELDS = [{"name": "mode", "type": "identifier"}, {"name": "count", "type": "int"}]
_COMPOUND = {"value_type": json.dumps({"type": "compound"}),
             "codec": json.dumps({"type": "compound", "elements": _FIELDS, "size": 2}),
             "implementation_obligations": "Store mode enum field (FAST, SLOW) and count"}
_EFFECT = {"beneficial": "true", "category": "ambient", "color": "0x7FFF7F"}


def _fixture(effect, config=None, version="26.2"):
    fact, leaf, symbol, port, name, default = (
        ("STATUS_EFFECT", effects.LEAF, "StatusEffect", "effect_identity", "Boost", _EFFECT)
        if effect else ("DATA_COMPONENT", data.LEAF, "ComponentType", "component_identity", "Mode", _COMPOUND))
    bindings = {"fact_type": fact, "mod_id": "demo", "registry_path": name.lower(),
                "minecraft_version": version, "class_name": name, "package_name": "example",
                "module_config_json": json.dumps(default if config is None else config)}
    spec = {"leaf_id": leaf, "side": "COMMON", "bindings": bindings,
            "target_path": f"src/main/java/example/{name}.java"}
    manifest = {"id": leaf, "inputs": [{"name": port, "type": "identifier"}],
                "task": "register", "host_requirements": {"symbols": [symbol]}}
    contract, _ = construction_contract(manifest, {port: "demo:" + name.lower()}, spec)
    return spec, contract


def _render(spec, contract, symbols, behaviors=()):
    return _structural_source(None, spec, spec, contract, symbols, package="example",
                              name=spec["bindings"]["class_name"], behaviors=behaviors)[1]


def test_effect_contract_respects_target():
    assert _fixture(True)[1]["host_requirements"]["symbols"] == [effects._EFFECT]
    assert _fixture(True, version="1.21.11")[1]["host_requirements"]["symbols"] == ["StatusEffect"]


@pytest.mark.parametrize("effect", [False, True])
def test_no_structural_takeover_of_behavior_or_other_target(effect):
    assert _render(*_fixture(effect), {}, behaviors=["tick"]) is None
    assert _render(*_fixture(effect, version="1.21.11"), {}) is None
    spec, contract = _fixture(effect)
    spec["bindings"]["request_feature_entrypoint"] = True
    assert _render(spec, contract, {}) is None


@pytest.mark.parametrize("override", [{"custom_codec": "Custom"}, {"value_constraints": "positive"},
                                      {"codec": {"type": "compound", "elements": _FIELDS, "size": 3}},
                                      {"codec": {"type": "compound", "elements": _FIELDS, "optional": True}},
                                      {"codec": {"type": "compound", "elements": [{"name": "x", "type": "list"}]}}])
def test_unsupported_schema_not_silently_weakened(override):
    assert _render(*_fixture(False, {**_COMPOUND, **override}), {}) is None


@pytest.mark.parametrize("key", ["count", "class", "getClass", 'x");bad()'])
def test_invalid_or_repeated_record_member(key):
    fields = [_FIELDS[1], {"name": key, "type": "int"}]
    config = {**_COMPOUND, "codec": {"type": "compound", "elements": fields}}
    with pytest.raises(ValueError, match="INVALID"):
        _render(*_fixture(False, config), {})


def test_effect_requires_explicit_category_rgb_and_matching_identity():
    assert _render(*_fixture(True, {"category": "ambient", "color": "123"}), {}) is None
    with pytest.raises(ValueError, match="CONFLICT"):
        _render(*_fixture(True, {**_EFFECT, "category": "harmful"}), {})
    with pytest.raises(ValueError, match="COLOR_INVALID"):
        _render(*_fixture(True, {**_EFFECT, "color": "16777216"}), {})
    spec, contract = _fixture(True)
    contract["identifiers"]["effect_identity"] = "other:boost"
    with pytest.raises(ValueError, match="IDENTITY_DRIFT"):
        _render(spec, contract, {})


def _sdk_index(tmp_path, cp):
    from minecraft_mod_ai.construction_context import build_target_symbols

    owners = (data._COMPONENT, data._COMPONENT + "$Builder", data._BUILTIN, data._IDENTIFIER,
              data._BYTE_CODECS, data._STREAM, data._REGISTRY, data._CODEC, data._MAP,
              data._RECORD, data._RESULT, effects._EFFECT, effects._CATEGORY, effects._HOLDER)
    names = {owner.replace(".", "/") + ".class" for owner in owners}
    for path in cp.split(os.pathsep):
        if not zipfile.is_zipfile(path):
            continue
        with zipfile.ZipFile(path) as jar:
            for name in names.intersection(jar.namelist()):
                jar.extract(name, tmp_path)
    return build_target_symbols([tmp_path], java_version=25, namespace="OFFICIAL", classpath_sides={})


@pytest.mark.skipif(not os.getenv("MMM_ACTION_COMPILE_CLASSPATH"), reason="requires target SDK")
def test_real_sdk_registration_and_fabric_startup_compile(tmp_path):
    from minecraft_mod_ai.host_fabric_initializer_wiring import (
        wire_completed_fabric_java,
    )

    cp = os.environ["MMM_ACTION_COMPILE_CLASSPATH"]
    symbols = _sdk_index(tmp_path / "index", cp)
    approved = []
    for effect in (False, True):
        spec, contract = _fixture(effect)
        source = _render(spec, contract, symbols)
        assert "public static void register()" in source
        if effect:
            assert "registerForHolder(" in source and "BENEFICIAL, 0x7FFF7F" in source
        else:
            assert "String mode, Integer count" in source and 'Set.of("FAST", "SLOW")' in source
            assert ".persistent(Value.CODEC)" in source and ".fromCodec(Value.CODEC)" in source
        path = tmp_path / spec["target_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        approved.append((spec["target_path"], spec["leaf_id"]))
    metadata = tmp_path / "src/main/resources/fabric.mod.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text('{"entrypoints":{"main":[]}}')
    assert len(wire_completed_fabric_java(tmp_path, approved)["wired"]) == 2
    files = [str(path) for path in (tmp_path / "src").rglob("*.java")]
    subprocess.run(["javac", "--release", "25", "-proc:none", "-cp", cp,
                    "-d", str(tmp_path / "out"), *files], check=True, timeout=60)
    ctor = next(key for key in symbols if key.startswith(effects._EFFECT + "#<init>(") and key.endswith(";I)V"))
    symbols[ctor]["access"] = 2
    with pytest.raises(ValueError, match="CONSTRUCTOR_UNVERIFIED"):
        _render(*_fixture(True), symbols)
    symbols[data._RECORD]["provenance"] = "construction_plan"
    with pytest.raises(ValueError, match="RECORD_ABI_UNVERIFIED"):
        _render(*_fixture(False), symbols)
