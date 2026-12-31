"""Actual payload registration is a host-owned typed ABI, never a generic invoke."""
import json
import pytest

from minecraft_mod_ai import host_verified_network_payload as host
from minecraft_mod_ai import network_payload_contract as protocol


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
    def author(router, messages, *, response_schema, **kwargs):
        calls.append(response_schema)
        from minecraft_mod_ai.token_budgeted_text import is_token_budgeted_array
        assert is_token_budgeted_array(response_schema["properties"]["fields"])
        assert "string" in response_schema["properties"]["fields"]["items"]["properties"]["type"]["enum"]
        return {"mode": "data", "fields": [{"name": "count", "type": "int"},
                                            {"name": "status", "type": "string"}]}
    monkeypatch.setattr("minecraft_mod_ai.fixed_template_generation.generate_fixed_planner_value", author)
    source = host.verified_network_payload_source(None, config, contract, symbols(),
                                                  package="demo", name="Result")
    assert len(calls) == 1
    assert "record Payload(int field_count, String field_status)" in source



class _ConstrainedPlannerBackend:
    def __init__(self, *values):
        self.values = iter(values)
        self.calls = []

    def generate_text(self, role, messages, **kwargs):
        assert role == "planner"
        assert kwargs["response_format"] == "json"
        assert kwargs["enable_tools"] is False
        assert kwargs["response_schema"]
        assert kwargs["output_token_ceiling"] > 0
        self.calls.append((messages, kwargs))
        return json.dumps(next(self.values))

    def generate_tool_decision(self, *args, **kwargs):
        pytest.fail("Planner data must not use native tools")


def _journal(backend, tmp_path, config, *, observation=None):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    context = {"target": {"minecraft": "26.2", "loader": "fabric"},
               "prerequisite_hashes": {}, "authoring_contract": {}}
    if observation is not None:
        context["runtime_repair_feedback"] = observation
    return JournaledConstructionRouter(backend, tmp_path, config, context)


def _legacy_packet(direction):
    config, contract = spec(direction, {})
    config["target_path"] = "src/main/java/demo/Result.java"
    config["bindings"]["module_config_json"] = json.dumps({
        "direction": direction, "packet_name": "result",
        "implementation_obligations": ["Send a result count and status text."]})
    return config, contract


def _payload(journal, config, contract):
    return host.verified_network_payload_source(
        journal, config, contract, symbols(), package="demo", name="Result")


@pytest.mark.parametrize("direction", ["server_to_client", "client_to_server"])
def test_legacy_packet_uses_actual_journaled_planner_transport(tmp_path, direction):
    config, contract = _legacy_packet(direction)
    backend = _ConstrainedPlannerBackend({
        "mode": "data", "fields": [{"name": "count", "type": "int"},
                                   {"name": "status", "type": "string"}]})
    journal = _journal(backend, tmp_path, config)
    assert not hasattr(journal, "generate_text")
    source = _payload(journal, config, contract)
    assert "record Payload(int field_count, String field_status)" in source
    assert len(backend.calls) == len(journal.rows) == 1
    replay = _ConstrainedPlannerBackend()
    assert _payload(_journal(replay, tmp_path, config), config, contract) == source
    assert not replay.calls


@pytest.mark.parametrize("value", [
    {"mode": "unresolved", "fields": []},
    {"mode": "data", "fields": []},
    {"mode": "signal", "fields": [{"name": "count", "type": "int"}]},
    {"mode": "data", "fields": [{"name": "count", "type": "int"},
                                {"name": "count", "type": "string"}]},
])
def test_rejected_packet_semantics_never_poison_construction_resume(tmp_path, value):
    config, contract = _legacy_packet("server_to_client")
    backend = _ConstrainedPlannerBackend(value, value)
    bad = _journal(backend, tmp_path, config)
    with pytest.raises(ValueError, match="HOST_NETWORK_PAYLOAD_FIELD"):
        _payload(bad, config, contract)
    assert len(backend.calls) == 2
    assert bad.rows == []
    backend = _ConstrainedPlannerBackend({
        "mode": "data", "fields": [{"name": "count", "type": "int"},
                                   {"name": "status", "type": "string"}]})
    good = _journal(backend, tmp_path, config)
    assert "record Payload(int field_count, String field_status)" in _payload(
        good, config, contract)
    assert len(good.rows) == 1


def test_fixed_planner_transport_preserves_observed_gameplay_feedback(tmp_path):
    config, contract = _legacy_packet("server_to_client")
    observation = {"observed": "client did not receive an updated count"}
    backend = _ConstrainedPlannerBackend({
        "mode": "data", "fields": [{"name": "count", "type": "int"},
                                   {"name": "status", "type": "string"}]})
    journal = _journal(backend, tmp_path, config, observation=observation)
    _payload(journal, config, contract)
    messages, _ = backend.calls[0]
    assert json.loads(messages[-1]["content"])["runtime_gameplay_observation"] == observation
    assert not hasattr(journal, "generate_text")
    with pytest.raises(AttributeError, match="CONSTRUCTION_RAW_JAVA_ROUTE_RETIRED"):
        journal.router.generate_text("coder", (), response_format="text")


@pytest.mark.parametrize("label,previous,expected", [
    ("server-to-client", "serverbound", "clientbound"),
    ("C2S:", "clientbound", "serverbound"),
    ("Client to server", "clientbound", "serverbound"),
    ("Synchronize", "clientbound", "clientbound"),
])
def test_internal_channels_use_a_native_document_without_a_second_planner(label, previous, expected):
    config, contract = spec(previous, {})
    channel = {"channel": "routes", "packet_name": "route_table", "direction": previous,
               "requirement_refs": ["navigation"],
               "implementation_obligations": [label + " route IDs mapped to lists of waypoints."]}
    # Restoring a precompiled graph and lowering a new design must agree.
    bound = protocol.bind_internal_channel(channel)
    assert bound["direction"] == expected
    assert protocol.bind_internal_channel(bound) == bound
    assert "payload_fields" not in channel
    target = symbols()
    tag = "net.minecraft.nbt.CompoundTag"
    target[tag] = {**target[host._CODECS], "owner": tag, "name": "CompoundTag"}
    key = host._CODECS + "#STRING_UTF8Lnet/minecraft/network/codec/StreamCodec;"
    target[key.replace("STRING_UTF8", "COMPOUND_TAG")] = {**target[key], "name": "COMPOUND_TAG"}
    results = []
    for data in (channel, bound):
        config["bindings"]["module_config_json"] = json.dumps(data)
        results.append(host.verified_network_payload_source(
            None, config, contract, target, package="demo", name="RouteTable"))
    assert results[0] == results[1]
    assert expected + "Play().register(TYPE, CODEC)" in results[0]
    assert "record Payload(net.minecraft.nbt.CompoundTag field_data)" in results[0]
    assert "COMPOUND_TAG.encode(" in results[0] and "COMPOUND_TAG.decode(" in results[0]
    assert "TRUSTED_" not in results[0]
    with pytest.raises(ValueError, match="HOST_NETWORK_PAYLOAD_FIELD_INVALID"):
        host.verified_network_payload_source(None, config, contract, symbols(),
                                            package="demo", name="RouteTable")


def test_explicit_protocol_and_signal_are_preserved_and_conflicts_are_not_guessed():
    config = dict(channel="protocol", packet_name="route", requirement_refs=["change"],
                  implementation_obligations=["S2C: response", "C2S: update"], direction="serverbound")
    for fields in ([], {"order": "int", "route": "string"}):
        fixed = dict(config, payload_fields=fields)
        assert protocol.bind_internal_channel(fixed) is fixed
    with pytest.raises(ValueError, match="DIRECTION_CONFLICT"):
        protocol.bind_internal_channel(config)
    assert protocol.declared_direction(["Reply to a server-to-client message"]) is None


def test_design_projects_only_missing_properties_and_preserves_unrelated_protocols():
    from types import SimpleNamespace

    from minecraft_mod_ai.content_design_contract import content_property_inputs
    from minecraft_mod_ai.prompt_fact_types import FactType

    obligations = ["Server-to-client shared navigation table"]
    keys = {"channel", "packet_name", "direction"}
    context = {"entity": {"implementation_obligations": obligations}}
    known, inputs = content_property_inputs(FactType.NETWORK_PACKET, context, keys, keys)
    assert known == {"direction": "clientbound"}
    assert inputs["required_properties"] == inputs["allowed_properties"] == ["channel", "packet_name"]
    item = {"kind": "networking", "config": dict(known, implementation_obligations=obligations,
            requirement_refs=["navigation"], channel="nav", packet_name="routes")}
    assert protocol.content_module_config(item, SimpleNamespace(minecraft_version="1.21.1")) == item["config"]
    new = protocol.content_module_config(item, SimpleNamespace(minecraft_version="26.2"))
    assert new["payload_fields"] == [{"name": "data", "type": "compound_tag"}]
    assert "payload_fields" not in item["config"]
