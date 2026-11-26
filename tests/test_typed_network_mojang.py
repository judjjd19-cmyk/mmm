"""Regression for Mojang-named, object-payload typed host generation.

Changed 2026-10-08 to prevent Fabric 26.1 from regressing to the
pre-26.1 Yarn networking/persistence API.
"""
from __future__ import annotations

import pytest

from minecraft_mod_ai.typed_network_mojang import render_mojang_network_policy_files
from minecraft_mod_ai.system_templates_common import _persistent_store_java


def test_mojang_network_registers_object_payload_and_bounds_length():
    files = render_mojang_network_policy_files(
        package_name="demo.mod", mod_id="testmod",
        field_types={"score": "int", "level": "string"},
        interval=20, max_bytes=4096,
    )
    assert len(files) == 3
    server = files["src/main/java/demo/mod/AuthoredNetworkSync.java"]
    client = files["src/client/java/demo/mod/AuthoredNetworkClient.java"]
    assert "src/main/java/demo/mod/AuthoredNetworkClient.java" not in files
    payload = files["src/main/java/demo/mod/AuthoredStateSyncPayload.java"]
    assert "PayloadTypeRegistry.clientboundPlay().register(" in server
    assert "ServerPlayNetworking.send(player, new AuthoredStateSyncPayload(encoded))" in server
    assert "ClientPlayNetworking.registerGlobalReceiver(" in client
    assert "payload.json()" in client
    assert "StandardCharsets.UTF_8" in client
    assert "implements CustomPacketPayload" in payload
    assert "StreamCodec.composite" in payload
    assert 'testmod:typed_state_sync' in payload
    for source in (server, client, payload):
        assert "net.minecraft.server.network.ServerPlayerEntity" not in source
        assert "net.minecraft.util.Identifier" not in source
        assert "PacketByteBufs" not in source


def test_mojang_network_rejects_unknown_type_and_invalid_bounds():
    with pytest.raises(ValueError, match="TYPED_NETWORK_STATE_TYPE_INVALID"):
        render_mojang_network_policy_files(
            package_name="demo.mod", mod_id="demo",
            field_types={"x": "unknown"}, interval=20, max_bytes=4096,
        )
    with pytest.raises(ValueError, match="TYPED_MOJANG_NETWORK_CONFIG_INVALID"):
        render_mojang_network_policy_files(
            package_name="demo.mod", mod_id="demo",
            field_types={"x": "int"}, interval=0, max_bytes=4096,
        )


def test_persistent_store_keeps_old_target_and_new_target_separate():
    legacy = _persistent_store_java("demo.mod", "demo", minecraft_version="1.21.5")
    modern = _persistent_store_java("demo.mod", "demo", minecraft_version="26.1.2")
    assert "net.minecraft.util.WorldSavePath" in legacy
    assert "server.getSavePath(WorldSavePath.ROOT)" in legacy
    assert "net.minecraft.world.level.storage.LevelResource" in modern
    assert "server.getWorldPath(LevelResource.ROOT)" in modern
    assert "WorldSavePath" not in modern



def test_mojang_command_binding_does_not_use_yarn_literal_or_integer_permission():
    from minecraft_mod_ai.typed_plan_java import _Renderer

    event = {
        "event": "command",
        "function": "run",
        "config": {"literal": "debug", "permission_level": 2},
    }
    modern = "\n".join(
        _Renderer({}, {}, minecraft_version="26.1.2").event_registration(event)
    )
    legacy = "\n".join(
        _Renderer({}, {}, minecraft_version="1.21.5").event_registration(event)
    )
    assert "net.minecraft.commands.Commands.literal(" in modern
    assert "Commands.hasPermission(" in modern
    assert "Commands.LEVEL_MODERATORS" in modern
    assert "net.minecraft.server.command.CommandManager" not in modern
    assert "hasPermissionLevel(" not in modern
    assert "net.minecraft.server.command.CommandManager.literal(" in legacy
    assert "hasPermissionLevel(2)" in legacy


def test_mojang_network_retirement_only_deletes_owned_stale_main_source(tmp_path):
    from minecraft_mod_ai.typed_plan_production import (
        _retire_host_owned_legacy_network_client,
    )

    package = "demo.mod"
    old = tmp_path / "src/main/java/demo/mod/AuthoredNetworkClient.java"
    new = tmp_path / "src/client/java/demo/mod/AuthoredNetworkClient.java"
    old.parent.mkdir(parents=True)
    new.parent.mkdir(parents=True)
    old.write_text(
        "package demo.mod;\\n// MMM:TYPED_NETWORK_CLIENT_OWNER\\n",
        encoding="utf-8",
    )
    new.write_text(
        "package demo.mod;\\n// MMM:TYPED_NETWORK_CLIENT_OWNER\\n",
        encoding="utf-8",
    )
    retired = _retire_host_owned_legacy_network_client(
        tmp_path, package, "26.2",
    )
    assert retired == "src/main/java/demo/mod/AuthoredNetworkClient.java"
    assert not old.exists()
    assert new.exists()
    assert _retire_host_owned_legacy_network_client(tmp_path, package, "26.2") is None


def test_mojang_network_retirement_refuses_to_delete_user_source(tmp_path):
    from minecraft_mod_ai.typed_plan_production import (
        _retire_host_owned_legacy_network_client,
    )

    old = tmp_path / "src/main/java/demo/mod/AuthoredNetworkClient.java"
    new = tmp_path / "src/client/java/demo/mod/AuthoredNetworkClient.java"
    old.parent.mkdir(parents=True)
    new.parent.mkdir(parents=True)
    old.write_text("package demo.mod; // user-owned", encoding="utf-8")
    new.write_text("// MMM:TYPED_NETWORK_CLIENT_OWNER", encoding="utf-8")
    with pytest.raises(ValueError, match="TYPED_PLAN_OWNERSHIP_CONFLICT"):
        _retire_host_owned_legacy_network_client(tmp_path, "demo.mod", "26.2")
    assert old.exists()



@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_network_sync_only_reads_the_recipient_player_state(version):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [
                {"name": "credits", "owner": "player", "type": "long",
                 "default": "9007199254740993", "unit": "credits", "domain": "nonnegative"},
                {"name": "hull", "owner": "ship", "type": "int",
                 "default": "100", "unit": "health", "domain": "0..100"},
                {"name": "team_points", "owner": "team", "type": "int",
                 "default": "0", "unit": "points", "domain": "nonnegative"},
                {"name": "server_secret", "owner": "server", "type": "string",
                 "default": "hidden", "unit": "flag", "domain": "internal"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    produced = _network_policy_files(
        package_name="proof", mod_id="proofmod",
        state_section=section,
        config={
            "__covers": ["authority_and_network.synchronization"],
            "sync_interval_ticks": 20, "max_payload_bytes": 4096,
        },
        minecraft_version=version,
    )
    server = produced["src/main/java/proof/AuthoredNetworkSync.java"]
    client_path = (
        "src/client/java/proof/AuthoredNetworkClient.java"
        if version.startswith("26.") else
        "src/main/java/proof/AuthoredNetworkClient.java"
    )
    client = produced[client_path]
    assert 'getState("credits", context)' in server
    for name in ("hull", "team_points", "server_secret"):
        assert f'getState("{name}", context)' not in server
    assert ".setObjectToNumberStrategy(ToNumberPolicy.BIG_DECIMAL)" in client
    assert "GSON.fromJson(snapshot.get(key), Object.class)" in client


def test_network_with_only_ship_or_team_state_fails_before_source_generation():
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [{
                "name": "hull", "owner": "ship", "type": "int",
                "default": "100", "unit": "health", "domain": "0..100",
            }],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    with pytest.raises(ValueError, match="TYPED_NETWORK_PLAYER_STATE_REQUIRED"):
        _network_policy_files(
            package_name="proof", mod_id="proofmod",
            state_section=section,
            config={
                "__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096,
            },
        )



@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_authored_network_sync_does_not_disclose_unrequested_player_state(version):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [
                {"name": "credits", "owner": "player", "type": "long",
                 "default": "9007199254740993", "unit": "credits", "domain": "nonnegative"},
                {"name": "private_token", "owner": "player", "type": "string",
                 "default": "hidden", "unit": "token", "domain": "secret"},
                {"name": "hull", "owner": "ship", "type": "int",
                 "default": "100", "unit": "health", "domain": "0..100"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    kwargs = dict(
        package_name="proof", mod_id="proofmod", state_section=section,
        config={"__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        minecraft_version=version,
    )
    files = _network_policy_files(
        **kwargs,
        synchronization_records=[{
            "state": "credits", "recipients": ["owner"], "trigger": "change",
        }],
    )
    server = files["src/main/java/proof/AuthoredNetworkSync.java"]
    assert 'getState("credits", context)' in server
    assert 'getState("private_token", context)' not in server
    assert 'getState("hull", context)' not in server

    for bad, error in [
        ([{"state": "hull", "recipients": ["owner"]}],
         "TYPED_NETWORK_SYNC_OWNER_UNSUPPORTED"),
        ([{"state": "credits", "recipients": ["all"]}],
         "TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED"),
        ([{"state": "no_such_key", "recipients": ["owner"]}],
         "TYPED_NETWORK_SYNC_UNDECLARED_STATE"),
        ([], "TYPED_NETWORK_SYNC_AUTHORITY_REQUIRED"),
    ]:
        with pytest.raises(ValueError, match=error):
            _network_policy_files(**kwargs, synchronization_records=bad)


@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_descriptive_server_synchronization_does_not_fabricate_player_packets(version):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [{
                "name": "farm_season", "owner": "world", "type": "string",
                "default": "spring", "unit": "season", "domain": "four_seasons",
            }],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    files = _network_policy_files(
        package_name="proof", mod_id="proofmod",
        state_section=section,
        config={
            "__covers": ["authority_and_network.synchronization"],
            "sync_interval_ticks": 20, "max_payload_bytes": 4096,
        },
        minecraft_version=version,
        synchronization_records=[{
            "state": "server-authoritative",
            "recipients": ["CookingScreen", "SeasonCalendarService"],
            "trigger": "season_change",
        }],
    )
    assert list(files) == ["src/main/java/proof/AuthoredNetworkSync.java"]
    server = next(iter(files.values()))
    assert "clientboundStateTransportEnabled()" in server
    assert "return false;" in server
    assert 'getState("farm_season"' not in server
    assert "ServerPlayNetworking.send" not in server


@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_global_public_state_requires_exact_all_recipient_authorization(version):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [
                {"name": "season", "owner": "global", "type": "string",
                 "default": "spring", "unit": "season", "domain": "four_seasons"},
                {"name": "secret", "owner": "server", "type": "string",
                 "default": "hidden", "unit": "flag", "domain": "internal"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    kwargs = dict(
        package_name="proof", mod_id="proofmod",
        state_section=section,
        config={"__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        minecraft_version=version,
    )
    files = _network_policy_files(
        **kwargs, synchronization_records=[
            {"state": "season", "recipients": ["all"], "trigger": "change"},
        ],
    )
    server = files["src/main/java/proof/AuthoredNetworkSync.java"]
    assert 'getState("season", context)' in server
    assert 'getState("secret", context)' not in server
    with pytest.raises(ValueError, match="TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED"):
        _network_policy_files(
            **kwargs, synchronization_records=[
                {"state": "season", "recipients": ["owner"]},
            ],
        )


@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_scoped_state_still_refuses_unauthorized_client_transport(version):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [{"name": "hull", "owner": "ship", "type": "int",
                           "default": "100", "unit": "health", "domain": "0..100"}],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    with pytest.raises(ValueError, match="TYPED_NETWORK_SYNC_OWNER_UNSUPPORTED"):
        _network_policy_files(
            package_name="proof", mod_id="proofmod",
            state_section=section,
            config={"__covers": ["authority_and_network.synchronization"],
                    "sync_interval_ticks": 20, "max_payload_bytes": 4096},
            minecraft_version=version,
            synchronization_records=[
                {"state": "hull", "recipients": ["owner"]},
            ],
        )


def test_malformed_recipients_fail_closed_without_typeerror():
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [{"name": "points", "owner": "player", "type": "int",
                           "default": "0", "unit": "points", "domain": "nonnegative"}],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    with pytest.raises(ValueError, match="TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED"):
        _network_policy_files(
            package_name="proof", mod_id="proofmod",
            state_section=section,
            config={"__covers": ["authority_and_network.synchronization"],
                    "sync_interval_ticks": 20, "max_payload_bytes": 4096},
            minecraft_version="26.2",
            synchronization_records=[{
                "state": "points", "recipients": [{"unexpected": "object"}],
            }],
        )

@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
@pytest.mark.parametrize("recipient", ["owner", ["owner"]])
def test_network_sync_accepts_exact_scalar_or_array_recipient_authority(
    version, recipient,
):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    state = {
        "specification": {
            "variables": [
                {"name": "energy", "owner": "player", "type": "int",
                 "default": "0", "unit": "points", "domain": "nonnegative"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    files = _network_policy_files(
        package_name="example.mod", mod_id="example",
        state_section=state,
        config={"__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        minecraft_version=version,
        synchronization_records=[
            {"state": "energy", "recipients": recipient, "trigger": "change"},
        ],
    )
    source = files["src/main/java/example/mod/AuthoredNetworkSync.java"]
    assert 'getState("energy", context)' in source
    assert "clientboundStateTransportEnabled" not in source


@pytest.mark.parametrize("recipient", ["all players", ["all", "owner"], {}, None])
def test_network_sync_rejects_unverified_recipient_authority(recipient):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    state = {
        "specification": {
            "variables": [
                {"name": "token", "owner": "player", "type": "string",
                 "default": "private", "unit": "token", "domain": "internal"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    with pytest.raises(ValueError, match="TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED"):
        _network_policy_files(
            package_name="example.mod", mod_id="example",
            state_section=state,
            config={"__covers": ["authority_and_network.synchronization"],
                    "sync_interval_ticks": 20, "max_payload_bytes": 4096},
            synchronization_records=[
                {"state": "token", "recipients": recipient, "trigger": "change"},
            ],
        )


def test_stale_network_artifacts_are_reconciled_without_touching_user_files(tmp_path):
    from minecraft_mod_ai.typed_plan_production import (
        _retire_obsolete_network_artifacts,
    )
    base = tmp_path / "src/main/java/example/mod"
    client = tmp_path / "src/client/java/example/mod"
    base.mkdir(parents=True)
    client.mkdir(parents=True)
    obsolete = [
        base / "AuthoredNetworkClient.java",
        client / "AuthoredNetworkClient.java",
        base / "AuthoredStateSyncPayload.java",
    ]
    for index, file in enumerate(obsolete):
        marker = ("// MMM:TYPED_NETWORK_PAYLOAD_OWNER" if index == 2
                  else "// MMM:TYPED_NETWORK_CLIENT_OWNER")
        file.write_text(marker + "\\nclass Dummy {}\\n", encoding="utf-8")
    surviving = base / "AuthoredNetworkSync.java"
    surviving.write_text("// MMM:TYPED_NETWORK_SYNC_OWNER\\n", encoding="utf-8")
    deleted = _retire_obsolete_network_artifacts(
        tmp_path, "example.mod",
        {"src/main/java/example/mod/AuthoredNetworkSync.java": ""},
    )
    assert len(deleted) == 3
    assert all(not file.exists() for file in obsolete)
    assert surviving.exists()
    assert _retire_obsolete_network_artifacts(
        tmp_path, "example.mod",
        {"src/main/java/example/mod/AuthoredNetworkSync.java": ""},
    ) == ()


def test_stale_network_retirement_refuses_user_owned_source(tmp_path):
    from minecraft_mod_ai.typed_plan_production import (
        _retire_obsolete_network_artifacts,
    )
    path = tmp_path / "src/client/java/example/mod/AuthoredNetworkClient.java"
    path.parent.mkdir(parents=True)
    path.write_text("package example.mod; // user-authored", encoding="utf-8")
    with pytest.raises(ValueError, match="TYPED_PLAN_OWNERSHIP_CONFLICT"):
        _retire_obsolete_network_artifacts(tmp_path, "example.mod", {})
    assert path.exists()


def test_retire_exact_client_entrypoint_only(tmp_path):
    import json
    from minecraft_mod_ai.project_edit import (
        FabricProjectInfo, remove_client_entrypoint,
    )
    metadata = tmp_path / "src/main/resources/fabric.mod.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({
        "schemaVersion": 1,
        "id": "example", "version": "1.0.0",
        "entrypoints": {
            "main": ["example.mod.Mod"],
            "client": [
                "example.mod.AuthoredNetworkClient",
                "example.mod.OtherClient",
            ],
        },
    }), encoding="utf-8")
    info = FabricProjectInfo(
        root=tmp_path, mod_id="example",
        main_entrypoint="example.mod.Mod",
        package_name="example.mod", main_class="Mod",
        main_java=tmp_path / "Mod.java", fabric_mod_json=metadata,
    )
    remove_client_entrypoint(
        info, entrypoint="example.mod.AuthoredNetworkClient",
    )
    data = json.loads(metadata.read_text(encoding="utf-8"))
    assert data["entrypoints"]["client"] == ["example.mod.OtherClient"]
    remove_client_entrypoint(info, entrypoint="example.mod.AuthoredNetworkClient")
    assert json.loads(metadata.read_text(encoding="utf-8")) == data


def test_removed_network_module_uses_server_only_stub_for_stale_initializer(tmp_path):
    # The stale server entrypoint cannot be allowed to continue publishing
    # packets when a new plan does not authorize network synchronization.
    from minecraft_mod_ai.typed_plan_production import (
        _server_only_network_policy_files,
        _obsolete_network_artifacts,
    )
    package = "example.mod"
    stub = _server_only_network_policy_files(package)
    server = stub["src/main/java/example/mod/AuthoredNetworkSync.java"]
    assert "public static void register()" in server
    assert "ServerPlayNetworking.send" not in server
    assert "clientboundStateTransportEnabled()" in server
    obsolete = _obsolete_network_artifacts(package, stub)
    assert "src/client/java/example/mod/AuthoredNetworkClient.java" in obsolete
    assert "src/main/java/example/mod/AuthoredStateSyncPayload.java" in obsolete


def test_scoped_state_access_fails_before_java_when_identity_missing():
    from minecraft_mod_ai.typed_state_context import validate_scoped_state_identity

    plan = {
        "functions": [{
            "id": "place",
            "body": [{
                "op": "state_set",
                "key": {"op": "literal", "type": "string", "value": "hull"},
                "value": {"op": "literal", "type": "int", "value": 1},
                "context": {"op": "map", "entries": []},
            }],
        }],
        "initialize": [],
    }
    state = {
        "specification": {
            "variables": [{"name": "hull", "owner": "ship", "type": "int"}],
        },
    }
    with pytest.raises(ValueError, match="TYPED_SCOPED_STATE_IDENTITY_REQUIRED"):
        validate_scoped_state_identity(plan, state)
    plan["functions"][0]["body"][0]["context"]["entries"].append({
        "key": {"op": "literal", "type": "string", "value": "ship"},
        "value": {"op": "ref", "name": "ship_id"},
    })
    validate_scoped_state_identity(plan, state)


def test_global_state_access_does_not_require_scoped_identity():
    from minecraft_mod_ai.typed_state_context import validate_scoped_state_identity

    plan = {
        "functions": [{
            "id": "tick",
            "body": [{
                "op": "state_get",
                "key": {"op": "literal", "type": "string", "value": "world_day"},
                "context": {"op": "map", "entries": []},
            }],
        }],
    }
    state = {"specification": {"variables": [
        {"name": "world_day", "owner": "server", "type": "int"},
    ]}}
    validate_scoped_state_identity(plan, state)


def test_network_project_consistency_catches_orphan_source_and_entrypoint(tmp_path):
    import json
    from minecraft_mod_ai.project_edit import FabricProjectInfo
    from minecraft_mod_ai.typed_plan_production import (
        _assert_network_project_consistency,
        _server_only_network_policy_files,
    )
    metadata = tmp_path / "src/main/resources/fabric.mod.json"
    metadata.parent.mkdir(parents=True)
    data = {
        "schemaVersion": 1, "id": "example", "version": "1.0.0",
        "entrypoints": {
            "main": ["example.mod.Mod"],
            "client": ["example.mod.AuthoredNetworkClient"],
        },
    }
    metadata.write_text(json.dumps(data), encoding="utf-8")
    info = FabricProjectInfo(
        root=tmp_path, mod_id="example",
        main_entrypoint="example.mod.Mod",
        package_name="example.mod", main_class="Mod",
        main_java=tmp_path / "Mod.java", fabric_mod_json=metadata,
    )
    files = _server_only_network_policy_files("example.mod")
    with pytest.raises(ValueError, match="TYPED_NETWORK_CLIENT_ENTRYPOINT_DRIFT"):
        _assert_network_project_consistency(info, "example.mod", files)
    data["entrypoints"]["client"] = []
    metadata.write_text(json.dumps(data), encoding="utf-8")
    orphan = tmp_path / "src/client/java/example/mod/AuthoredNetworkClient.java"
    orphan.parent.mkdir(parents=True)
    orphan.write_text("// MMM:TYPED_NETWORK_CLIENT_OWNER", encoding="utf-8")
    with pytest.raises(ValueError, match="TYPED_NETWORK_STALE_GENERATED_SOURCE"):
        _assert_network_project_consistency(info, "example.mod", files)
    orphan.unlink()
    _assert_network_project_consistency(info, "example.mod", files)


@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_network_client_clears_old_session_data_and_rejects_bad_snapshot(version):
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    state = {
        "specification": {
            "variables": [
                {"name": "energy", "owner": "player", "type": "int",
                 "default": "0", "unit": "points", "domain": "nonnegative"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        }, "constraint_evidence_refs": [],
    }
    files = _network_policy_files(
        package_name="proof", mod_id="proof", state_section=state,
        config={"__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        synchronization_records=[
            {"state": "energy", "recipients": ["owner"], "trigger": "change"},
        ],
        minecraft_version=version,
    )
    client_path = ("src/client/java/proof/AuthoredNetworkClient.java"
                   if version.startswith("26.") else
                   "src/main/java/proof/AuthoredNetworkClient.java")
    source = files[client_path]
    assert "ClientPlayConnectionEvents.DISCONNECT.register(" in source
    assert "update(new JsonObject())" in source
    assert "catch (RuntimeException invalidPayload)" in source



@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_player_recipient_is_narrowed_to_canonical_owning_player(version):
    """A design's 'player' recipient is never a broadcast authorization."""
    from minecraft_mod_ai.typed_plan_production import _network_policy_files

    section = {
        "specification": {
            "variables": [
                {"name": "batch_status", "owner": "player", "type": "string",
                 "default": "idle", "unit": "status", "domain": "idle|ready"},
                {"name": "private_tag", "owner": "player", "type": "string",
                 "default": "hidden", "unit": "token", "domain": "internal"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    files = _network_policy_files(
        package_name="proof", mod_id="proofmod", state_section=section,
        config={"__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        minecraft_version=version,
        synchronization_records=[
            {"state": "batch_status", "recipients": ["player"],
             "trigger": "changed"},
            {"state": "player.inventory.unknown_count",
             "recipients": ["player"], "trigger": "changed"},
            {"state": "Server coordination result",
             "recipients": ["RenderScreen", "ServerService"],
             "trigger": "changed"},
        ],
    )
    server = files["src/main/java/proof/AuthoredNetworkSync.java"]
    assert 'getState("batch_status", context)' in server
    assert 'getState("private_tag", context)' not in server
    assert 'getState("player.inventory.unknown_count"' not in server
    assert "ServerPlayNetworking.send" in server


def test_description_without_packet_receipt_uses_server_only_policy():
    from minecraft_mod_ai.typed_plan_production import _network_policy_files
    state = {
        "specification": {
            "variables": [
                {"name": "state_a", "owner": "player", "type": "int",
                 "default": "0", "unit": "count", "domain": ">=0"},
            ],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    files = _network_policy_files(
        package_name="example", mod_id="example", state_section=state,
        config={"__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        minecraft_version="26.2",
        synchronization_records=[
            {"state": "state_a", "recipients": ["PresentationService"],
             "trigger": "change"},
            {"state": "external.item_state", "recipients": ["player"],
             "trigger": "change"},
        ],
    )
    server, = files.values()
    assert "clientboundStateTransportEnabled()" in server
    assert "return false;" in server
    assert "ServerPlayNetworking.send" not in server


def test_unverified_broadcast_or_malformed_receiver_cannot_leak_state():
    from minecraft_mod_ai.typed_plan_production import _typed_sync_recipient_scope
    rows = {"private": {"owner": "player"}, "remote": {"owner": "ship"}}
    for bad in (["all"], ["owner", "player"], ["all players"], [],
                [{"impossible": True}]):
        with pytest.raises(ValueError):
            _typed_sync_recipient_scope({"state": "private", "recipients": bad}, rows)
    with pytest.raises(ValueError, match="OWNER_UNSUPPORTED"):
        _typed_sync_recipient_scope(
            {"state": "remote", "recipients": ["owner"]}, rows)
    with pytest.raises(ValueError, match="UNDECLARED_STATE"):
        _typed_sync_recipient_scope(
            {"state": "missing", "recipients": ["all"]}, rows)


@pytest.mark.parametrize("version", ["1.21.1", "26.2"])
def test_descriptive_multiword_sync_is_source_work_not_typed_packet(version):
    from minecraft_mod_ai.typed_plan_production import (
        _network_policy_files, _typed_sync_recipient_scope,
    )
    state = {
        "specification": {
            "variables": [{"name": "secret", "owner": "player",
                           "type": "string", "default": "hidden",
                           "unit": "token", "domain": "internal"}],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    record = {
        "state": "server validation before UI refresh",
        "recipients": ["player client", "world map client", "inventory client"],
        "trigger": "the player requests an action",
    }
    assert _typed_sync_recipient_scope(record, {"secret": {"owner": "player"}}) is None
    config = {
        "__covers": ["authority_and_network.synchronization"],
        "sync_interval_ticks": 20, "max_payload_bytes": 4096,
    }
    files = _network_policy_files(
        package_name="proof", mod_id="proofmod", state_section=state,
        config=config, minecraft_version=version,
        synchronization_records=[record],
    )
    assert list(files) == ["src/main/java/proof/AuthoredNetworkSync.java"]
    source = next(iter(files.values()))
    assert "clientboundStateTransportEnabled()" in source
    assert "return false;" in source
    assert "ServerPlayNetworking.send" not in source
    assert 'getState("secret"' not in source
    for recipients in (["owner"], ["all", "player client"]):
        with pytest.raises(ValueError, match="UNDECLARED_STATE"):
            _typed_sync_recipient_scope({**record, "recipients": recipients}, {})


def test_source_only_sync_does_not_invent_state_variable():
    from minecraft_mod_ai.typed_plan_production import _network_policy_files
    state = {
        "specification": {
            "variables": [], "invariants": [], "transitions": [],
            "updates": [], "initialization": [], "cleanup": [],
            "concurrency": [], "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    config = {
        "__covers": ["authority_and_network.synchronization"],
        "sync_interval_ticks": 20, "max_payload_bytes": 4096,
    }
    args = dict(package_name="proof", mod_id="proofmod",
                state_section=state, config=config, minecraft_version="26.2")
    files = _network_policy_files(
        **args, synchronization_records=[
            {"state": "semantic service event",
             "recipients": ["client presentation service"],
             "trigger": "request"}
        ],
    )
    assert list(files) == ["src/main/java/proof/AuthoredNetworkSync.java"]
    assert "clientboundStateTransportEnabled()" in next(iter(files.values()))
    with pytest.raises(ValueError, match="STATE_REQUIRED"):
        _network_policy_files(**args, synchronization_records=None)


def test_mojang_scoped_transport_reads_only_authenticated_recipient_membership():
    from minecraft_mod_ai.typed_plan_production import _network_policy_files
    variables = [
        {"name": name, "owner": owner, "type": kind, "default": value,
         "unit": "value", "domain": "value"}
        for name, owner, kind, value in [
            ("world_points", "world", "int", "0"),
            ("team_points", "team", "int", "0"),
            ("custom_points", "custom_team", "int", "0"),
            ("custom_team_id", "player", "string", ""),
            ("private_value", "player", "string", "private"),
        ]
    ]
    section = {"specification": {"variables": variables, "invariants": [],
        "transitions": [], "updates": [], "initialization": [], "cleanup": [],
        "concurrency": [], "inapplicable_concerns": []}, "constraint_evidence_refs": []}
    files = _network_policy_files(package_name="proof", mod_id="proofmod",
        state_section=section, minecraft_version="26.2",
        config={"__covers": ["authority_and_network.synchronization"],
                "sync_interval_ticks": 20, "max_payload_bytes": 4096},
        synchronization_records=[{"state": name, "recipients": ["owner"], "trigger": "change"}
            for name in ("world_points", "team_points", "custom_points")])
    source = files["src/main/java/proof/AuthoredNetworkSync.java"]
    assert 'player.level().dimension().identifier().toString()' in source
    assert 'player.getTeam()' in source
    assert 'getState("custom_team_id", context)' in source
    for scope, name in [("world", "world_points"), ("team", "team_points"), ("custom_team", "custom_points")]:
        assert source.index('if (context.containsKey("' + scope + '"))') < source.index('getState("' + name + '", context)')
    assert 'payload.add("custom_team_id"' not in source
    assert 'getState("private_value"' not in source
    assert "ServerPlayNetworking.send(player," in source
