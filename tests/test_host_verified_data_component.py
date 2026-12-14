"""A scalar component is a registered typed object, never its string ID."""
import copy
import json
import pytest

from minecraft_mod_ai import host_verified_data_component as host


def _symbols():
    classes = (host._COMPONENT, host._BUILDER, host._REGISTRY, host._BUILTIN,
               host._IDENTIFIER, host._CODEC, host._STREAM, host._BYTE_CODECS)
    def base(owner):
        return {"owner": owner, "kind": "CLASS", "name": owner.rsplit(".", 1)[-1],
                "access": 1, "namespace": "OFFICIAL", "side": "COMMON",
                "source_path": "/fixture/inspected.jar", "source_hash": "fixture"}
    rows = {name: base(name) for name in classes}
    def desc(name):
        return "L" + name.replace(".", "/") + ";"
    def method(owner, name, params, returns, static):
        rows[owner + "#" + name + "(" + "".join(map(desc, params)) + ")" + desc(returns)] = {
            **base(owner), "kind": "METHOD", "name": name, "access": 9 if static else 1,
            "parameters": list(params), "return_type": returns, "throws": []}
    def field(owner, name, returns):
        rows[owner + "#" + name + desc(returns)] = {
            **base(owner), "kind": "FIELD", "name": name, "access": 25, "return_type": returns}
    method(host._COMPONENT, "builder", (), host._BUILDER, True)
    method(host._BUILDER, "persistent", (host._CODEC,), host._BUILDER, False)
    method(host._BUILDER, "networkSynchronized", (host._STREAM,), host._BUILDER, False)
    method(host._BUILDER, "build", (), host._COMPONENT, False)
    method(host._IDENTIFIER, "fromNamespaceAndPath", (host._STRING, host._STRING), host._IDENTIFIER, True)
    method(host._REGISTRY, "register", (host._REGISTRY, host._IDENTIFIER, host._OBJECT), host._OBJECT, True)
    field(host._BUILTIN, "DATA_COMPONENT_TYPE", host._REGISTRY)
    for _, persistent, network, _ in host._SCALARS.values():
        field(host._CODEC, persistent, host._CODEC)
        for name in network:
            field(host._BYTE_CODECS, name, host._STREAM)
    return rows


def _fixture(kind="string", codec="StringCodec.UTF8"):
    bindings = {"minecraft_version": "26.2", "fact_type": "DATA_COMPONENT",
                "mod_id": "example", "registry_path": "machine_mode",
                "package_name": "demo", "class_name": "ModeType",
                "module_config_json": json.dumps({"value_type": kind, "codec": codec,
                                                   "component_name": "old_namespace:old_id"})}
    spec = {"language": "java", "target_path": "src/main/java/demo/ModeType.java",
            "side": "COMMON", "requirement": "Persist a machine mode", "bindings": bindings}
    contract = {"canonical_leaf": host.LEAF, "bindings": bindings,
                "identifiers": {"component_identity": "example:machine_mode"}}
    return spec, contract


def _render(kind="string", codec="StringCodec.UTF8", symbols=None):
    spec, contract = _fixture(kind, codec)
    return host.verified_data_component_source(spec, contract,
        _symbols() if symbols is None else symbols, package="demo", name="ModeType")


@pytest.mark.parametrize("kind,codec", [(kind, "Codec." + data[1])
                                         for kind, data in host._SCALARS.items()])
def test_scalar_codec_registration(kind, codec):
    text = _render(kind, codec)
    box, persistent, network, _ = host._SCALARS[kind]
    assert f"DataComponentType<{box}> DATA_COMPONENT_TYPE" in text
    assert f".persistent({host._CODEC}.{persistent})" in text
    assert f".networkSynchronized({host._BYTE_CODECS}.{network[0]})" in text
    assert 'fromNamespaceAndPath("example", "machine_mode")' in text
    assert "old_namespace" not in text
    assert "public static void register()" in text


def test_legacy_scalar_codec_and_custom_constraint():
    assert _render() == _render("string", "Codec.STRING")
    assert _render("string", "custom.ValidatedStringCodec") is None
    assert _render("map", "Codec.STRING") is None


def test_wrong_or_unverified_native_abi_is_not_guessed():
    for key in ("builder", "networkSynchronized", "persistent", "DATA_COMPONENT_TYPE", "STRING_UTF8"):
        rows = _symbols()
        for ref, row in rows.items():
            if row.get("name") == key:
                row["provenance"] = "construction_plan"
        with pytest.raises(ValueError, match="UNVERIFIED"):
            _render(symbols=rows)


def test_component_identity_drift_rejected():
    spec, contract = _fixture()
    contract["identifiers"]["component_identity"] = "other:machine_mode"
    with pytest.raises(ValueError, match="IDENTITY_DRIFT"):
        host.verified_data_component_source(spec, contract, _symbols(),
                                            package="demo", name="ModeType")


def test_component_route_and_startup_use_native_owner(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_host_source import compose_host_java_source
    from minecraft_mod_ai.host_fabric_initializer_wiring import wire_completed_fabric_java
    monkeypatch.setattr("minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
                        lambda: "native-component-regression")
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._evidence",
                        lambda *a, **k: {"source": [], "class_members": [], "target_api": []})
    monkeypatch.setattr("minecraft_mod_ai.construction_coverage.record_authored_source_calls",
                        lambda *a, **k: None)
    checked = []
    monkeypatch.setattr("minecraft_mod_ai.construction_file_author._verify_full_source",
                        lambda source, *a, **k: checked.append(source))

    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Scalar component registration is host-owned")

    spec, contract = _fixture()
    context = {"target": {"loader": "fabric", "minecraft_version": "26.2"},
               "project_root": str(tmp_path), "java_classpath": ["/fixture.jar"],
               "symbols": _symbols(), "prerequisite_hashes": {},
               "authoring_contract": contract, "binding_pages": {}}
    text = compose_host_java_source(NoModel(), spec, context,
                                     package="demo", name="ModeType", owner="demo.ModeType")
    assert checked == [text]
    assert text == _render()
    path = tmp_path / spec["target_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    metadata = tmp_path / "src/main/resources/fabric.mod.json"
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_text(json.dumps({"entrypoints": {"main": ["demo.Main"]}}))
    result = wire_completed_fabric_java(tmp_path, [(spec["target_path"], host.LEAF)])
    assert len(result["wired"]) == 1
    bootstrap = next(tmp_path.rglob("MmmRegistryBootstrap*.java"))
    assert "demo.ModeType.register();" in bootstrap.read_text()
    before = metadata.read_bytes()
    wire_completed_fabric_java(tmp_path, [(spec["target_path"], host.LEAF)])
    assert metadata.read_bytes() == before


def test_mapping_projection_is_target_specific_and_does_not_mutate_manifest():
    from minecraft_mod_ai.construction_contract import construction_contract
    manifest = {"id": host.LEAF, "task": "register component", "inputs": [
        {"name": "component_identity", "type": "identifier"}],
        "host_requirements": {"capabilities": ["DATA_COMPONENT"], "symbols": ["ComponentType"]}}
    spec, _ = _fixture()
    contract, _ = construction_contract(manifest, {"component_identity": "example:machine_mode"}, spec)
    assert contract["host_requirements"]["symbols"] == [host._COMPONENT]
    assert manifest["host_requirements"]["symbols"] == ["ComponentType"]
    spec["bindings"]["minecraft_version"] = "1.21.11"
    contract, _ = construction_contract(manifest, {"component_identity": "example:machine_mode"}, spec)
    assert contract["host_requirements"]["symbols"] == ["ComponentType"]
