"""Actual payload registration is a host-owned typed ABI, never a generic invoke."""
import json
import pytest

from minecraft_mod_ai import host_verified_network_payload as host


def symbols():
    result = {}
    def klass(owner):
        result[owner] = {"owner": owner, "name": owner.rsplit(".", 1)[-1],
                         "kind": "CLASS", "access": 1, "namespace": "OFFICIAL",
                         "source_hash": "hash", "source_path": "target.jar", "side": "COMMON"}
    def member(owner, name, parameters, returns, *, static=False, kind="METHOD", descriptor="()"):
        result[owner + "#" + name + descriptor] = {
            **result[owner], "name": name, "kind": kind, "parameters": list(parameters),
            "return_type": returns, "access": 9 if static else 1, "throws": []}
    for owner in (host._REGISTRY, host._PAYLOAD, host._TYPE, host._CODEC,
                  host._ENCODER, host._DECODER, host._CODECS, host._BUFFER,
                  host._IDENTIFIER):
        klass(owner)
    member(host._IDENTIFIER, "fromNamespaceAndPath", (host._STRING, host._STRING),
           host._IDENTIFIER, static=True)
    member(host._TYPE, "<init>", (host._IDENTIFIER,), "void", kind="CONSTRUCTOR")
    member(host._PAYLOAD, "type", (), host._TYPE)
    member(host._CODEC, "of", (host._ENCODER, host._DECODER), host._CODEC, static=True)
    member(host._ENCODER, "encode", (host._OBJECT, host._OBJECT), "void")
    member(host._DECODER, "decode", (host._OBJECT,), host._OBJECT)
    member(host._REGISTRY, "register", (host._TYPE, host._CODEC), host._PAYLOAD + ".TypeAndCodec")
    for method in ("clientboundPlay", "serverboundPlay"):
        member(host._REGISTRY, method, (), host._REGISTRY, static=True)
    for constant in ("STRING_UTF8", "VAR_INT"):
        member(host._CODECS, constant, (), host._CODEC, static=True, kind="FIELD",
               descriptor="Lnet/minecraft/network/codec/StreamCodec;")
    return result


def spec(direction, fields):
    bindings = {"minecraft_version": "26.2", "mod_id": "demo", "registry_path": "result",
                "fact_type": "NETWORK_PACKET"}
    contract = {"canonical_leaf": host._LEAF, "bindings": dict(bindings),
                "identifiers": {"network_payload_identity": "demo:result"}}
    bindings["module_config_json"] = json.dumps({"direction": direction, "payload_fields": fields})
    return {"bindings": bindings, "side": "COMMON"}, contract


@pytest.mark.parametrize("direction,method", [
    ("server_to_client", "clientboundPlay"), ("client_to_server", "serverboundPlay"),
    ("clientbound", "clientboundPlay"), ("serverbound", "serverboundPlay")])
def test_real_registration_and_codec(direction, method):
    config, contract = spec(direction, {"reason": "string", "count": "int"})
    source = host.verified_network_payload_source(None, config, contract, symbols(),
                                                  package="demo.generated", name="ResultRegistration")
    assert method + "().register(TYPE, CODEC)" in source
    assert "record Payload(String field_reason, int field_count)" in source
    assert "STRING_UTF8.encode(buffer, payload.field_reason())" in source
    assert "VAR_INT.encode(buffer, payload.field_count())" in source
    assert "new Payload(net.minecraft.network.codec.ByteBufCodecs.STRING_UTF8.decode(buffer), " in source
    assert 'fromNamespaceAndPath("demo", "result")' in source
    assert "AuthoredProgram.invoke" not in source
    assert "UnsupportedOperationException" not in source


def test_wrong_direction_and_missing_api_cannot_emit_bogus_registration():
    config, contract = spec("playback", {"reason": "string"})
    with pytest.raises(ValueError, match="HOST_NETWORK_DIRECTION_UNRESOLVED"):
        host.verified_network_payload_source(None, config, contract, symbols(),
                                             package="demo", name="Result")
    config, contract = spec("server_to_client", {"reason": "string"})
    missing = symbols()
    del missing[host._REGISTRY + "#clientboundPlay()"]
    with pytest.raises(ValueError, match="HOST_NETWORK_ABI_UNVERIFIED"):
        host.verified_network_payload_source(None, config, contract, missing,
                                             package="demo", name="Result")


def test_unsupported_or_duplicate_field_cannot_be_silently_dropped():
    for fields in ({"data": "unverified"}, [{"name": "data", "type": "string"},
                                            {"name": "data", "type": "int"}]):
        config, contract = spec("server_to_client", fields)
        with pytest.raises(ValueError, match="HOST_NETWORK_PAYLOAD_FIELD_INVALID"):
            host.verified_network_payload_source(None, config, contract, symbols(),
                                                 package="demo", name="Result")


def test_legacy_semantic_contract_requires_one_closed_field_authoring(monkeypatch):
    config, contract = spec("server_to_client", {})
    data = {"direction": "server_to_client", "packet_name": "result",
            "implementation_obligations": ["Send a result count and status text."]}
    config["bindings"]["module_config_json"] = json.dumps(data)
    calls = []
    def author(router, role, messages, *, response_schema, **kwargs):
        calls.append(response_schema)
        from minecraft_mod_ai.token_budgeted_text import is_token_budgeted_array
        assert is_token_budgeted_array(response_schema["properties"]["fields"])
        assert "string" in response_schema["properties"]["fields"]["items"]["properties"]["type"]["enum"]
        return {"mode": "data", "fields": [{"name": "count", "type": "int"},
                                            {"name": "status", "type": "string"}]}
    monkeypatch.setattr("minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value", author)
    source = host.verified_network_payload_source(None, config, contract, symbols(),
                                                  package="demo", name="Result")
    assert len(calls) == 1
    assert "record Payload(int field_count, String field_status)" in source


def test_legacy_payload_uses_journaled_planner_without_raw_source_api(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "payload-transport-test")
    config, contract = spec("client_to_server", {})
    config["bindings"]["module_config_json"] = json.dumps({
        "direction": "client_to_server", "packet_name": "selection",
        "implementation_obligations": ["Transmit a selected index and label."],
    })
    source_spec = {"language": "java", "target_path": "src/main/java/demo/Selection.java"}
    context = {"target": {"loader": "fabric", "minecraft": "26.2"},
               "prerequisite_hashes": {}, "authoring_contract": {}}

    class Backend:
        calls = 0

        def generate_text(self, role, messages, **kwargs):
            self.calls += 1
            assert role == "planner"
            assert kwargs["enable_tools"] is False
            assert kwargs["response_format"] == "json"
            assert "fields" in kwargs["response_schema"]["properties"]
            return json.dumps({"mode": "data", "fields": [
                {"name": "index", "type": "int"},
                {"name": "label", "type": "string"},
            ]})

    backend = Backend()
    router = JournaledConstructionRouter(backend, tmp_path, source_spec, context)
    assert not hasattr(router, "generate_text")
    first = host.verified_network_payload_source(router, config, contract, symbols(),
                                                 package="demo", name="Selection")
    assert backend.calls == 1
    assert "serverboundPlay().register(TYPE, CODEC)" in first
    assert "record Payload(int field_index, String field_label)" in first
    replay = Backend()
    router = JournaledConstructionRouter(replay, tmp_path, source_spec, context)
    assert host.verified_network_payload_source(router, config, contract, symbols(),
                                                package="demo", name="Selection") == first
    assert replay.calls == 0


@pytest.mark.parametrize("rejected", [
    {"mode": "unresolved", "fields": []},
    {"mode": "data", "fields": []},
    {"mode": "signal", "fields": [{"name": "count", "type": "int"}]},
    {"mode": "data", "fields": [
        {"name": "count", "type": "int"}, {"name": "count", "type": "string"},
    ]},
])
def test_rejected_payload_decision_can_recover_after_restart(tmp_path, monkeypatch, rejected):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    monkeypatch.setattr(
        "minecraft_mod_ai.construction_implementation.construction_implementation_fingerprint",
        lambda: "payload-publication")
    config, contract = spec("server_to_client", {})
    config["bindings"]["module_config_json"] = json.dumps({
        "direction": "server_to_client", "packet_name": "result",
        "implementation_obligations": ["Send the result count."],
    })
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    answers = iter([rejected, {"mode": "data", "fields": [{"name": "count", "type": "int"}]}])

    class Backend:
        def generate_text(self, role, messages, **kwargs):
            return json.dumps(next(answers))

    def generate():
        router = JournaledConstructionRouter(Backend(), tmp_path, config, context)
        return host.verified_network_payload_source(
            router, config, contract, symbols(), package="demo", name="Result")

    with pytest.raises(ValueError, match="HOST_NETWORK_PAYLOAD_FIELD"):
        generate()
    accepted = generate()
    assert "record Payload(int field_count)" in accepted
    assert generate() == accepted
