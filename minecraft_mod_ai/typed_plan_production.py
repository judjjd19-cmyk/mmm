from __future__ import annotations

"""Model-free production backend for authored Typed PlanIR modules."""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .complete_spec import ProductionModule
from .production_state_compiler import (
    normalize_structured_state_section,
    render_production_state_java,
)
from .project_edit import (
    ensure_client_entrypoint,
    remove_client_entrypoint,
    ensure_main_initializer_call,
    inspect_fabric_project,
    write_text_files,
)
from .typed_host_capabilities import render_typed_host_capabilities_java
from .typed_plan_ir import typed_plan_capability_ids, typed_plan_uses_state
from .typed_host_generation_contract import (
    normalize_typed_network_sync_config,
    normalize_typed_resource_policy_config,
    normalize_typed_state_store_config,
)
from .typed_platform_ir import network_sync_requires_state
from .typed_plan_java import render_typed_plan_java
from .typed_state_context import bind_player_state_context, validate_scoped_state_identity


def _typed_program_path(package_name: str) -> str:
    return (
        "src/main/java/"
        + str(package_name).replace(".", "/")
        + "/AuthoredProgram.java"
    )


def _state_lifecycle_files(package_name: str, policies=None, sections=None) -> dict[str, str]:
    from .clock_owned_state import render_clock_lifecycle
    members, registration = render_clock_lifecycle(policies or {}, sections or {})
    path = f"src/main/java/{package_name.replace('.', '/')}/AuthoredStateLifecycle.java"
    return {path: f'''package {package_name};

// MMM:TYPED_STATE_LIFECYCLE_OWNER
public final class AuthoredStateLifecycle {{
    private static boolean registered;
    private AuthoredStateLifecycle() {{}}
{members}    public static synchronized void register() {{
        if (registered) return;
        registered = true;
        net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents.SERVER_STOPPED.register(
                server -> AuthoredStateModel.clearScopedState());{registration}
    }}
}}
'''}



def _typed_network_client_source_path(package_name: str, minecraft_version: str) -> str:
    source_set = "src/client/java" if str(minecraft_version).startswith("26.") else "src/main/java"
    return f"{source_set}/{package_name.replace('.', '/')}/AuthoredNetworkClient.java"


def _retire_host_owned_legacy_network_client(
    root: Path, package_name: str, minecraft_version: str,
) -> str | None:
    """Remove old main-source client initializer only after new client source exists.

    Retire solely the exact typed-host-owned generated source. Unknown or user
    supplied Java is never removed to make compilation pass.
    """
    if not str(minecraft_version).startswith("26."):
        return None
    package_path = package_name.replace(".", "/")
    legacy_relative = f"src/main/java/{package_path}/AuthoredNetworkClient.java"
    correct_relative = _typed_network_client_source_path(package_name, minecraft_version)
    legacy, correct = root / legacy_relative, root / correct_relative
    if not legacy.exists():
        return None
    _assert_host_owned_or_absent(root, legacy_relative, marker="// MMM:TYPED_NETWORK_CLIENT_OWNER")
    if not correct.is_file() or correct.is_symlink():
        raise ValueError("TYPED_NETWORK_CLIENT_NEW_SOURCE_REQUIRED")
    if "// MMM:TYPED_NETWORK_CLIENT_OWNER" not in correct.read_text(encoding="utf-8"):
        raise ValueError("TYPED_NETWORK_CLIENT_NEW_SOURCE_OWNERSHIP_MISMATCH")
    from .project_write_lock import project_path_write_locks
    with project_path_write_locks(root, (legacy_relative,)):
        _assert_host_owned_or_absent(root, legacy_relative, marker="// MMM:TYPED_NETWORK_CLIENT_OWNER")
        if legacy.exists():
            legacy.unlink()
    return legacy_relative



def _obsolete_network_artifacts(
    package_name: str,
    produced_files: Mapping[str, str],
) -> dict[str, str]:
    """Only host-owned network Java missing from the new render may be retired."""
    package_path = package_name.replace(".", "/")
    names = {
        f"src/main/java/{package_path}/AuthoredNetworkClient.java":
            "// MMM:TYPED_NETWORK_CLIENT_OWNER",
        f"src/client/java/{package_path}/AuthoredNetworkClient.java":
            "// MMM:TYPED_NETWORK_CLIENT_OWNER",
        f"src/main/java/{package_path}/AuthoredStateSyncPayload.java":
            "// MMM:TYPED_NETWORK_PAYLOAD_OWNER",
        f"src/client/java/{package_path}/AuthoredActionOpenClient.java":
            "// MMM:ACTION_OPEN_CLIENT_OWNER",
    }
    return {path: marker for path, marker in names.items()
            if path not in produced_files}


def _retire_obsolete_network_artifacts(
    root: Path,
    package_name: str,
    produced_files: Mapping[str, str],
) -> tuple[str, ...]:
    """Remove no-longer-rendered generated Java after strict ownership checks.

    Handles both legacy/modern source-set migration and clientbound-to-server-
    only transitions; stale Java must not survive as an active Fabric initializer.
    """
    from .project_write_lock import project_path_write_locks
    from .source_patch import TransactionalSourcePatcher, sha256_bytes

    obsolete = _obsolete_network_artifacts(package_name, produced_files)
    with project_path_write_locks(root, obsolete):
        operations: list[dict[str, str]] = []
        for relative, marker in obsolete.items():
            _assert_host_owned_or_absent(root, relative, marker=marker)
            file = root / relative
            if not file.exists():
                continue
            operations.append({
                "operation": "delete",
                "path": relative,
                "expected_sha256": sha256_bytes(file.read_bytes()),
            })
        if operations:
            TransactionalSourcePatcher(root).apply(operations)
    return tuple(operation["path"] for operation in operations)



def _assert_network_project_consistency(
    info,
    package_name: str,
    produced_files: Mapping[str, str],
) -> None:
    """Verify the materialized Java sources match Fabric's active entrypoints."""
    from .project_edit import _json_resource

    metadata = _json_resource(
        info.fabric_mod_json.read_text(encoding="utf-8"), "fabric.mod.json"
    ).value
    entries = metadata.get("entrypoints", {})
    if not isinstance(entries, Mapping) or not isinstance(entries.get("client", []), list):
        raise ValueError("TYPED_NETWORK_CLIENT_ENTRYPOINTS_INVALID")
    values = []
    for item in entries.get("client", []):
        if isinstance(item, str):
            values.append(item)
        elif isinstance(item, Mapping) and isinstance(item.get("value"), str):
            values.append(item["value"])
        else:
            raise ValueError("TYPED_NETWORK_CLIENT_ENTRYPOINTS_INVALID")
    entrypoint = f"{package_name}.AuthoredNetworkClient"
    expected = any(path.endswith("/AuthoredNetworkClient.java")
                   for path in produced_files)
    if (entrypoint in values) != expected or values.count(entrypoint) > 1:
        raise ValueError(
            "TYPED_NETWORK_CLIENT_ENTRYPOINT_DRIFT: network client registration "
            "does not match the generated source set"
        )
    for relative in _obsolete_network_artifacts(package_name, produced_files):
        if (info.root / relative).exists():
            raise ValueError(
                "TYPED_NETWORK_STALE_GENERATED_SOURCE: " + relative
            )


def _normalized_typed_host_configs(
    config: Mapping[str, Any],
) -> tuple[
    Mapping[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    raw_state = config.get("typed_plan_state_section")
    state_section = raw_state if isinstance(raw_state, Mapping) else None
    structured_raw = config.get("typed_plan_structured_sections")
    structured = (
        structured_raw
        if isinstance(structured_raw, Mapping)
        else None
    )

    raw_state_store = config.get("typed_state_store")
    state_store = None
    if raw_state_store is not None:
        if not isinstance(raw_state_store, Mapping):
            raise ValueError("TYPED_STATE_STORE_CONFIG_INVALID")
        state_store = normalize_typed_state_store_config(
            raw_state_store,
            structured_sections=structured,
            state_section=state_section,
        )

    raw_network_sync = config.get("typed_network_sync")
    network_sync = None
    if raw_network_sync is not None:
        if not isinstance(raw_network_sync, Mapping):
            raise ValueError("TYPED_NETWORK_SYNC_CONFIG_INVALID")
        network_sync = normalize_typed_network_sync_config(raw_network_sync)

    raw_resource_policy = config.get("typed_resource_policy")
    resource_policy = None
    if raw_resource_policy is not None:
        if not isinstance(raw_resource_policy, Mapping):
            raise ValueError("TYPED_RESOURCE_POLICY_CONFIG_INVALID")
        resource_policy = normalize_typed_resource_policy_config(
            raw_resource_policy
        )

    return state_section, state_store, network_sync, resource_policy


def _assert_host_owned_or_absent(
    root: Path,
    relative: str,
    *,
    marker: str,
) -> None:
    target = root / relative
    if not target.exists():
        return
    if not target.is_file() or target.is_symlink():
        raise ValueError(f"TYPED_PLAN_TARGET_INVALID: {relative}")
    current = target.read_text(encoding="utf-8")
    if marker not in current:
        raise ValueError(f"TYPED_PLAN_OWNERSHIP_CONFLICT: {relative}")




def _state_variable_contracts(
    section: Mapping[str, Any],
) -> tuple[tuple[str, str], ...]:
    """Return canonical network-visible state keys and their declared value types.

    Network policy worksheet rows describe semantic synchronization policy. They are
    not an identifier namespace. Concrete payload keys come only from the canonical
    state_model.variables authority.
    """

    normalized = normalize_structured_state_section(section)
    rows = normalized["specification"]["variables"]
    if not isinstance(rows, Sequence) or isinstance(
        rows, (str, bytes, bytearray)
    ):
        raise ValueError("TYPED_STATE_VARIABLES_ARRAY_REQUIRED")

    contracts: list[tuple[str, str]] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"TYPED_STATE_VARIABLE_ROW_INVALID: variables[{index}]"
            )
        name = str(row["name"]).strip()
        type_name = str(row["type"]).strip()
        if not name:
            raise ValueError(
                f"TYPED_STATE_VARIABLE_NAME_REQUIRED: variables[{index}]"
            )
        if name in seen:
            raise ValueError(
                f"TYPED_STATE_VARIABLE_DUPLICATE: {name!r}"
            )
        if type_name not in {"boolean", "int", "long", "double", "string", "list", "map"}:
            raise ValueError(
                f"TYPED_STATE_VARIABLE_TYPE_INVALID: {name!r} -> {type_name!r}"
            )
        seen.add(name)
        contracts.append((name, type_name))
    return tuple(contracts)


def _state_variable_names(section: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(name for name, _type_name in _state_variable_contracts(section))


def _java_object_literal(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "Boolean.TRUE"
    if value is False:
        return "Boolean.FALSE"
    if isinstance(value, int):
        if -(2**31) <= value <= 2**31 - 1:
            return f"Integer.valueOf({value})"
        return f"Long.valueOf({value}L)"
    if isinstance(value, float):
        return f"Double.valueOf({repr(float(value))}d)"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=True)
    raise ValueError(
        f"TYPED_STATE_STORE_MIGRATION_VALUE_INVALID: {type(value).__name__}"
    )


def _state_persistence_java(
    package_name: str,
    namespace: str,
    state_names: tuple[str, ...],
    config: Mapping[str, Any],
    minecraft_version: str = "",
    *,
    transfer_state_names: tuple[str, ...] | None = None,
) -> str:
    namespace_literal = json.dumps(namespace, ensure_ascii=True)
    schema_version = str(config["schema_version"])
    schema_literal = json.dumps(schema_version, ensure_ascii=True)

    restore_lines: list[str] = []
    persist_lines: list[str] = []
    transfer_lines: list[str] = []
    for name in state_names:
        literal = json.dumps(name, ensure_ascii=True)
        restore_lines.extend([
            f"            if (data.containsKey({literal})) {{",
            f"                AuthoredStateModel.importState({literal}, data.get({literal}));",
            "            }",
        ])
        persist_lines.extend([
            f"            value = AuthoredStateModel.exportState({literal});",
            f"            if (value != null) data.put({literal}, value);",
        ])
    # A respawn event only provides player UUIDs. Do not read or overwrite
    # ship/team/world/global state through that unrelated owner context.
    transferable = state_names if transfer_state_names is None else transfer_state_names
    if config.get("transfer_on_respawn") is True and not transferable:
        raise ValueError(
            "TYPED_STATE_RESPAWN_PLAYER_STATE_REQUIRED: no player-owned state "
            "is available for transfer"
        )
    for name in transferable:
        if name not in state_names:
            raise ValueError(
                f"TYPED_STATE_RESPAWN_UNKNOWN_STATE: {name!r}"
            )
        literal = json.dumps(name, ensure_ascii=True)
        transfer_lines.extend([
            f"            value = AuthoredStateModel.getState({literal}, oldContext);",
            f"            if (value != null) AuthoredStateModel.setState({literal}, value, newContext);",
        ])

    grouped: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    destinations_by_source: dict[str, str] = {}
    for index, raw in enumerate(config["migrations"]):
        if not isinstance(raw, Mapping):
            raise ValueError(
                f"TYPED_STATE_STORE_MIGRATION_ROW_INVALID: {index}"
            )
        source = str(raw.get("from_version") or "")
        destination = str(raw.get("to_version") or "")
        prior = destinations_by_source.get(source)
        if prior is not None and prior != destination:
            raise ValueError(
                "TYPED_STATE_STORE_MIGRATION_BRANCHING_FORBIDDEN: "
                f"{source!r} -> {prior!r}/{destination!r}"
            )
        destinations_by_source[source] = destination
        grouped.setdefault((source, destination), []).append(raw)

    migration_branches: list[str] = []
    for source, destination in grouped:
        operations: list[str] = []
        for migration in grouped[(source, destination)]:
            operation = str(migration.get("operation") or "")
            source_key = json.dumps(
                str(migration.get("source_key") or ""),
                ensure_ascii=True,
            )
            destination_key = json.dumps(
                str(migration.get("destination_key") or ""),
                ensure_ascii=True,
            )
            if operation == "preserve":
                operations.append("                // preserve existing values")
            elif operation == "rename_key":
                operations.extend([
                    f"                if (data.containsKey({source_key})) {{",
                    f"                    Object migratedValue = data.remove({source_key});",
                    f"                    data.put({destination_key}, migratedValue);",
                    "                }",
                ])
            elif operation == "delete_key":
                operations.append(f"                data.remove({source_key});")
            elif operation == "set_default":
                operations.append(
                    f"                data.putIfAbsent({destination_key}, "
                    + f"AuthoredStateModel.defaultStateSnapshot({destination_key}, "
                    + _java_object_literal(migration.get("value"))
                    + "));"
                )
            else:
                raise ValueError(
                    f"TYPED_STATE_STORE_MIGRATION_OPERATION_INVALID: {operation!r}"
                )
        operations.extend([
            f"                current = {json.dumps(destination, ensure_ascii=True)};",
            "                progressed = true;",
        ])
        prefix = "if" if not migration_branches else "else if"
        migration_branches.append(
            f'            {prefix} ({json.dumps(source, ensure_ascii=True)}.equals(current)) {{\n'
            + "\n".join(operations)
            + "\n            }"
        )

    migration_body = "\n".join(migration_branches)
    if not migration_body:
        migration_body = "            // No migration edges are required."

    transfer_registration = ""
    if config.get("transfer_on_respawn") is True:
        transfer_registration = """
        net.fabricmc.fabric.api.entity.event.v1.ServerPlayerEvents.COPY_FROM.register(
            (oldPlayer, newPlayer, alive) -> transferState(oldPlayer, newPlayer)
        );"""

    transfer_method = ""
    if config.get("transfer_on_respawn") is True:
        transfer_method = f"""
    private static void transferState(
            net.minecraft.server.network.ServerPlayerEntity oldPlayer,
            net.minecraft.server.network.ServerPlayerEntity newPlayer
    ) {{
        java.util.Map<String, Object> oldContext = java.util.Map.of(
                "player",
                oldPlayer.getUuidAsString()
        );
        java.util.Map<String, Object> newContext = java.util.Map.of(
                "player",
                newPlayer.getUuidAsString()
        );
        Object value;
{chr(10).join(transfer_lines)}
    }}
"""

    restore = "\n".join(restore_lines)
    persist = "\n".join(persist_lines)
    source = f"""package {package_name};

import {package_name}.system.MmmPersistentStore;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents;

// MMM:TYPED_STATE_PERSISTENCE_OWNER
public final class AuthoredStatePersistence {{
    private static final String CURRENT_SCHEMA_VERSION = {schema_literal};
    private static boolean registered;

    private AuthoredStatePersistence() {{}}

    public static synchronized void register() {{
        if (registered) return;
        registered = true;
        ServerLifecycleEvents.SERVER_STARTED.register(server -> {{
            MmmPersistentStore.load(server);
            java.util.Map<String, Object> data =
                    MmmPersistentStore.namespace({namespace_literal});
            Object rawVersion = data.get("__mmm_schema_version");
            String storedVersion = rawVersion == null
                    ? CURRENT_SCHEMA_VERSION
                    : String.valueOf(rawVersion);
            String migratedVersion = migrate(data, storedVersion);
            if (!CURRENT_SCHEMA_VERSION.equals(migratedVersion)) {{
                throw new IllegalStateException(
                        "No typed migration path from " + storedVersion
                        + " to " + CURRENT_SCHEMA_VERSION
                );
            }}
            data.put("__mmm_schema_version", CURRENT_SCHEMA_VERSION);
{restore}
            if (!CURRENT_SCHEMA_VERSION.equals(storedVersion)) {{
                MmmPersistentStore.save(server);
            }}
        }});
        ServerLifecycleEvents.SERVER_STOPPING.register(server -> {{
            java.util.Map<String, Object> data =
                    MmmPersistentStore.namespace({namespace_literal});
            data.clear();
            data.put("__mmm_schema_version", CURRENT_SCHEMA_VERSION);
            Object value;
{persist}
            MmmPersistentStore.save(server);
        }});{transfer_registration}
    }}

    private static String migrate(
            java.util.Map<String, Object> data,
            String version
    ) {{
        String current = version;
        int guard = 0;
        while (!CURRENT_SCHEMA_VERSION.equals(current) && guard++ < 64) {{
            boolean progressed = false;
{migration_body}
            if (!progressed) break;
        }}
        return current;
    }}
{transfer_method}
}}
"""
    if str(minecraft_version).strip().startswith("26."):
        # Changed 2026-10-08: keep respawn transfer bound to Mojang 26.1 symbols.
        return source.replace(
            "net.minecraft.server.network.ServerPlayerEntity",
            "net.minecraft.server.level.ServerPlayer",
        ).replace("getUuidAsString()", "getUUID().toString()")
    return source


def _assert_exact_or_absent(
    root: Path,
    relative: str,
    *,
    expected: str,
) -> None:
    target = root / relative
    if not target.exists():
        return
    if not target.is_file() or target.is_symlink():
        raise ValueError(f"TYPED_PLAN_TARGET_INVALID: {relative}")
    if target.read_text(encoding="utf-8") != expected:
        raise ValueError(f"TYPED_PLAN_OWNERSHIP_CONFLICT: {relative}")


def _persistence_files(
    *,
    package_name: str,
    mod_id: str,
    section: Mapping[str, Any],
    config: Mapping[str, Any],
    minecraft_version: str = "",
    structured_sections: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    normalized_state = normalize_structured_state_section(section)
    state_variables = normalized_state["specification"]["variables"]
    placed = set(normalized_state.get("placed_instance_fields", ()))
    state_names = tuple(name for name in _state_variable_names(section) if name not in placed)
    if placed and any(row.get(key) in placed for row in config.get("migrations", ())
                      for key in ("source_key", "destination_key")):
        raise ValueError("PLACED_STATE_EXPLICIT_SAVE_MIGRATION_REQUIRED")
    player_state_names = tuple(
        str(row["name"]).strip()
        for row in state_variables
        if str(row.get("owner") or "").strip() == "player"
    )
    transfer_state_names = ()
    if config.get("transfer_on_respawn") is True:
        if not isinstance(structured_sections, Mapping):
            raise ValueError(
                "TYPED_STATE_TRANSFER_SOURCE_AUTHORITY_REQUIRED: "
                "a native respawn copy requires the original canonical "
                "persistence transfer records; never copy all player state "
                "without a verified source binding"
            )
        # Production always receives canonical authored worksheet records.
        # A transfer must specify EXACT host-verified state keys; copying all
        # player variables merely because any respawn rule exists is not safe.
        persistence = structured_sections.get("persistence", {})
        specification = (
            persistence.get("specification", {})
            if isinstance(persistence, Mapping) else {}
        )
        rows = (
            specification.get("transfers", ())
            if isinstance(specification, Mapping) else ()
        )
        if not isinstance(rows, (list, tuple)) or not rows:
            raise ValueError(
                "TYPED_STATE_TRANSFER_COVERAGE_WITHOUT_OBLIGATION"
            )
        selected: list[str] = []
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                raise ValueError(f"TYPED_STATE_TRANSFER_ROW_INVALID: {index}")
            if str(row.get("event") or "").strip().casefold() not in {
                "respawn", "player_respawn",
            }:
                raise ValueError(
                    f"TYPED_STATE_TRANSFER_HOOK_UNSUPPORTED: {index}"
                )
            state_ids = row.get("transfer_state_names")
            if (
                not isinstance(state_ids, list)
                or not state_ids
                or any(
                    not isinstance(value, str)
                    or value not in player_state_names
                    for value in state_ids
                )
                or len(state_ids) != len(set(state_ids))
            ):
                raise ValueError(
                    "TYPED_STATE_TRANSFER_VARIABLE_BINDING_INVALID: "
                    f"persistence.transfers[{index}] must reference exact "
                    "canonical player-owned state names"
                )
            for name in state_ids:
                if name not in selected:
                    selected.append(name)
        transfer_state_names = tuple(selected)
    if not state_names and not placed:
        raise ValueError(
            "TYPED_STATE_STORE_VARIABLES_REQUIRED: persistent state requires "
            "canonical state_model.variables."
        )
    namespace = str(config["namespace"]).strip()
    package_path = package_name.replace(".", "/")
    from .system_templates_common import _persistent_store_java

    return {
        f"src/main/java/{package_path}/system/MmmPersistentStore.java":
            _persistent_store_java(
                package_name, mod_id, minecraft_version=minecraft_version
            ),
        f"src/main/java/{package_path}/AuthoredStatePersistence.java":
            _state_persistence_java(
                package_name,
                namespace,
                state_names,
                config,
                minecraft_version=minecraft_version,
                transfer_state_names=transfer_state_names,
            ),
    }



def _structured_rows(
    structured: Mapping[str, Any],
    section: str,
    concern: str,
) -> tuple[Mapping[str, Any], ...]:
    raw_section = structured.get(section)
    if raw_section is None:
        return ()
    if not isinstance(raw_section, Mapping):
        raise ValueError(
            f"TYPED_STRUCTURED_SECTION_INVALID: {section}"
        )
    specification = raw_section.get("specification")
    if not isinstance(specification, Mapping):
        raise ValueError(
            f"TYPED_STRUCTURED_SPECIFICATION_REQUIRED: {section}"
        )
    rows = specification.get(concern, ())
    if not isinstance(rows, Sequence) or isinstance(
        rows, (str, bytes, bytearray)
    ):
        raise ValueError(
            f"TYPED_STRUCTURED_CONCERN_INVALID: {section}.{concern}"
        )
    result: list[Mapping[str, Any]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"TYPED_STRUCTURED_ROW_INVALID: {section}.{concern}[{index}]"
            )
        result.append(row)
    return tuple(result)


def _typed_sync_recipient_scope(
    row: Mapping[str, Any],
    declared: Mapping[str, Mapping[str, Any]],
    *, state_bindings=None,
) -> str | None:
    """Distinguish authorized state packets from source-owned sync work.

    The worksheet's `recipients` field is free-form design metadata, not a
    verified network packet. Only exact canonical owner/all recipients can
    authorize transport. A player-owned variable addressed to the canonical
    recipient type "player" is safely restricted to the receiving player's
    *own* state; it never broadcasts. Other named service/UI recipients
    remain source implementation work, not fabricated network packets.
    """
    import re

    state_key = row.get("state")
    if not isinstance(state_key, str) or not state_key.strip():
        raise ValueError("TYPED_NETWORK_SYNC_STATE_REQUIRED")
    from .source_sync_change import canonical_sync_state_key
    state_key = canonical_sync_state_key(row, declared, state_bindings)
    raw = row.get("recipients")
    recipients = (
        (raw.strip(),)
        if isinstance(raw, str) and raw.strip()
        else tuple(raw)
        if isinstance(raw, (list, tuple))
        else ()
    )
    if not recipients or any(not isinstance(x, str) or not x.strip()
                             for x in recipients):
        raise ValueError(
            f"TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED: {state_key!r}"
        )
    recipients = tuple(x.strip() for x in recipients)
    if state_key not in declared:
        # No canonical state identity: this is source-owned semantic work,
        # not a typed packet. Recipients here can be natural-language names.
        # An explicit owner/all request must never become a packet without
        # a declared state and verified transport ownership.
        if any(item in {"owner", "all"} for item in recipients):
            raise ValueError(
                f"TYPED_NETWORK_SYNC_UNDECLARED_STATE: {state_key!r}"
            )
        return None

    # Only actual canonical state packets have identifier-shaped recipient
    # scopes. Fail closed on malformed scopes and duplicates.
    valid_names = all(
        re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", item)
        for item in recipients
    )
    if not valid_names or len(set(recipients)) != len(recipients):
        raise ValueError(
            f"TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED: {state_key!r}"
        )

    owner = str(declared[state_key].get("owner") or "").strip()
    if recipients == ("player",) and owner == "player":
        # Narrow the recipient to this state's owning player, not arbitrary
        # players. This is derived from *canonical state ownership*, not a
        # model-selected Java API or an inferred game rule.
        recipients = ("owner",)

    if recipients == ("owner",):
        if owner in {"world", "dimension", "team", "custom_team"}:
            # An owner-only snapshot is addressed to the authenticated
            # recipient's actual membership, never an arbitrary team/world.
            # The renderer must establish that scope before any read.
            return "owner"
        if owner != "player":
            if owner in {"server", "system", "global"}:
                raise ValueError(
                    f"TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED: {state_key!r}"
                )
            raise ValueError(
                "TYPED_NETWORK_SYNC_OWNER_UNSUPPORTED: "
                + state_key + " (" + owner + ") needs a verified scoped "
                "owner-identity/membership transport"
            )
        return "owner"
    if recipients == ("all",):
        if owner not in {"server", "system", "global"}:
            if owner == "player":
                raise ValueError(
                    f"TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED: {state_key!r}"
                )
            raise ValueError(
                "TYPED_NETWORK_SYNC_OWNER_UNSUPPORTED: "
                + state_key + " (" + owner + ") needs a verified scoped "
                "owner-identity/membership transport"
            )
        return "all"

    if any(item in {"owner", "all"} for item in recipients):
        raise ValueError(
            f"TYPED_NETWORK_SYNC_RECIPIENT_UNSUPPORTED: {state_key!r}"
        )
    # Specific service or UI identities have no exact packet/ownership ABI.
    # They remain source work; treating them as 'all' leaks player state.
    return None


def _network_payload_guard(field: str, type_name: str) -> str:
    literal = json.dumps(field, ensure_ascii=True)
    if type_name in {"int", "long", "double"}:
        condition = "value instanceof Number"
    elif type_name == "boolean":
        condition = "value instanceof Boolean"
    elif type_name == "string":
        condition = "value instanceof String"
    elif type_name == "list":
        condition = "value instanceof java.util.List<?>"
    elif type_name == "map":
        condition = "value instanceof java.util.Map<?, ?>"
    else:
        raise ValueError(
            f"TYPED_NETWORK_STATE_TYPE_INVALID: {field!r} -> {type_name!r}"
        )
    return f"            case {literal} -> {condition};"


def _server_only_network_policy_files(package_name: str) -> dict[str, str]:
    """No clientbound state transport was authorized by the canonical design.

    Descriptive synchronization between server-side systems is not a packet
    contract. In particular, never substitute the recipient player's UUID for
    the owner identity of arbitrary ship/team/dimension state.
    """
    package_path = package_name.replace(".", "/")
    source = f"""package {package_name};

// MMM:TYPED_NETWORK_SYNC_OWNER
public final class AuthoredNetworkSync {{
    private AuthoredNetworkSync() {{}}

    public static void register() {{
        // No state payload is emitted without an exact authorized binding.
    }}

    public static boolean clientMutationAllowed() {{
        return false;
    }}

    public static boolean clientboundStateTransportEnabled() {{
        return false;
    }}
}}
"""
    return {
        f"src/main/java/{package_path}/AuthoredNetworkSync.java": source,
    }


def _network_policy_files(
    *,
    package_name: str,
    mod_id: str,
    state_section: Mapping[str, Any],
    config: Mapping[str, Any],
    minecraft_version: str = "",
    synchronization_records: Sequence[Mapping[str, Any]] | None = None,
    ui_deliveries: Mapping[str, Any] | None = None,
    state_bindings=None,
) -> dict[str, str]:
    ui_deliveries = ui_deliveries or {}
    stateful = network_sync_requires_state(
        tuple(config.get("__covers", ()))
    )
    if not stateful and not ui_deliveries:
        return _server_only_network_policy_files(package_name)

    from .source_ui_delivery import ui_delivery_requires_state
    dynamic_only = bool(ui_deliveries) and not ui_delivery_requires_state(ui_deliveries) and not stateful
    state_contracts = () if dynamic_only and not state_section else _state_variable_contracts(state_section)
    if not state_contracts and synchronization_records is None and not dynamic_only:
        raise ValueError(
            "TYPED_NETWORK_STATE_REQUIRED: implicit packet synchronization "
            "requires at least one canonical state variable."
        )
    # Explicit semantic/source-owned records can be serviced without typed
    # state. The per-record gate below must authorize each concrete packet.

    # A worksheet's synchronization rows may describe internal server-side
    # service/GUI coordination rather than a clientbound state packet. Only
    # exact canonical state + recipient tuples authorize network serialization.
    # A scoped owner other than the recipient player requires an independently
    # verified owner identity and membership policy, which this transport does
    # not have. Do not silently globalize or leak that state.
    canonical_variables = ([] if dynamic_only and not state_section else
        normalize_structured_state_section(state_section)["specification"]["variables"])
    declared = {
        str(row["name"]).strip(): row
        for row in canonical_variables
    }
    if ui_deliveries:
        from .source_ui_delivery import validate_delivery_fields
        validate_delivery_fields(ui_deliveries, declared)
    if not stateful:
        field_types = {}
    elif synchronization_records is None:
        # Historical direct renderer use: without authored policy, restrict the
        # implicit snapshot to the receiving player's own state.
        field_types = {
            name: str(row["type"]).strip()
            for name, row in declared.items()
            if str(row.get("owner") or "").strip() == "player"
        }
        if not field_types:
            raise ValueError(
                "TYPED_NETWORK_PLAYER_STATE_REQUIRED: implicit clientbound "
                "snapshot requires player-owned state; scoped owners need "
                "an explicit authorized recipient and owner-identity transport."
            )
    else:
        if not synchronization_records:
            raise ValueError(
                "TYPED_NETWORK_SYNC_AUTHORITY_REQUIRED: an empty synchronization "
                "policy cannot authorize clientbound state transport."
            )
        requested: set[str] = set()
        for index, row in enumerate(synchronization_records):
            if not isinstance(row, Mapping):
                raise ValueError(
                    f"TYPED_NETWORK_SYNC_RECORD_INVALID: synchronization[{index}]"
                )
            from .source_sync_change import canonical_sync_state_key
            state_key = canonical_sync_state_key(row, declared, state_bindings)
            # Classify worksheet descriptions against actual typed ownership.
            # A non-packet row must be implemented by a separate source job.
            scope = _typed_sync_recipient_scope(row, declared, state_bindings=state_bindings)
            if scope is None:
                continue
            requested.add(state_key)
        if not requested and not ui_deliveries:
            # All rows describe semantic synchronization rather than packet
            # transport. Avoid fabricating player-owned state solely to satisfy
            # a broad platform concern label.
            return _server_only_network_policy_files(package_name)
        field_types = {
            name: str(row["type"]).strip()
            for name, row in declared.items()
            if name in requested
        }
    fields = list(field_types)
    field_scopes = {name: str(declared[name]["owner"]).strip() for name in fields}

    interval = int(config["sync_interval_ticks"])
    max_bytes = int(config["max_payload_bytes"])
    channel_path = "typed_state_sync"
    if str(minecraft_version).strip().startswith("26."):
        from .typed_network_mojang import render_mojang_network_policy_files

        return render_mojang_network_policy_files(
            package_name=package_name,
            mod_id=mod_id,
            field_types=field_types,
            field_scopes=field_scopes,
            interval=interval,
            max_bytes=max_bytes,
            ui_deliveries=ui_deliveries,
        )

    if set(field_scopes.values()) & {"world", "dimension", "team", "custom_team"}:
        raise ValueError("TYPED_NETWORK_SYNC_OWNER_UNSUPPORTED: scoped transport requires Minecraft 26.x")
    if ui_deliveries:
        raise ValueError("SOURCE_UI_DELIVERY_TARGET_UNSUPPORTED")
    write_lines: list[str] = []
    guard_lines: list[str] = []
    for name in fields:
        literal = json.dumps(name, ensure_ascii=True)
        write_lines.extend([
            f"        value = AuthoredStateModel.getState({literal}, context);",
            f"        if (value != null && accepted({literal}, value)) {{",
            f"            payload.add({literal}, GSON.toJsonTree(value));",
            "        }",
        ])
        guard_lines.append(
            _network_payload_guard(name, field_types[name])
        )

    server_source = f"""package {package_name};

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.fabricmc.fabric.api.networking.v1.PacketByteBufs;
import net.fabricmc.fabric.api.networking.v1.ServerPlayConnectionEvents;
import net.fabricmc.fabric.api.networking.v1.ServerPlayNetworking;
import net.minecraft.network.PacketByteBuf;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.util.Identifier;

import java.nio.charset.StandardCharsets;
import java.util.Map;

// MMM:TYPED_NETWORK_SYNC_OWNER
public final class AuthoredNetworkSync {{
    public static final Identifier CHANNEL =
            new Identifier({json.dumps(mod_id)}, {json.dumps(channel_path)});
    private static final Gson GSON = new GsonBuilder().create();
    private static final int SYNC_INTERVAL_TICKS = {interval};
    private static final int MAX_PAYLOAD_BYTES = {max_bytes};
    private static boolean registered;
    private static int ticks;

    private AuthoredNetworkSync() {{}}

    public static synchronized void register() {{
        if (registered) return;
        registered = true;
        ServerPlayConnectionEvents.JOIN.register(
                (handler, sender, server) -> sync(handler.player)
        );
        ServerTickEvents.END_SERVER_TICK.register(server -> {{
            ticks++;
            if (ticks < SYNC_INTERVAL_TICKS) return;
            ticks = 0;
            for (ServerPlayerEntity player :
                    server.getPlayerManager().getPlayerList()) {{
                sync(player);
            }}
        }});
    }}

    private static void sync(ServerPlayerEntity player) {{
        JsonObject payload = new JsonObject();
        Map<String, Object> context = Map.of(
                "player",
                player.getUuidAsString()
        );
        Object value;
{chr(10).join(write_lines)}
        String encoded = GSON.toJson(payload);
        if (encoded.getBytes(StandardCharsets.UTF_8).length
                > MAX_PAYLOAD_BYTES) {{
            throw new IllegalStateException(
                    "Typed synchronization payload exceeds configured bound"
            );
        }}
        PacketByteBuf buffer = PacketByteBufs.create();
        buffer.writeString(encoded, MAX_PAYLOAD_BYTES);
        ServerPlayNetworking.send(player, CHANNEL, buffer);
    }}

    private static boolean accepted(String field, Object value) {{
        return switch (field) {{
{chr(10).join(guard_lines)}
            default -> false;
        }};
    }}
}}
"""

    client_source = f"""package {package_name};

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.ToNumberPolicy;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.networking.v1.ClientPlayNetworking;
import net.fabricmc.fabric.api.client.networking.v1.ClientPlayConnectionEvents;
import net.minecraft.util.Identifier;

// MMM:TYPED_NETWORK_CLIENT_OWNER
public final class AuthoredNetworkClient implements ClientModInitializer {{
    private static final Identifier CHANNEL =
            new Identifier({json.dumps(mod_id)}, {json.dumps(channel_path)});
    private static final Gson GSON = new GsonBuilder()
            .setObjectToNumberStrategy(ToNumberPolicy.BIG_DECIMAL).create();
    private static final int MAX_PAYLOAD_BYTES = {max_bytes};
    private static JsonObject snapshot = new JsonObject();

    @Override
    public void onInitializeClient() {{
        ClientPlayNetworking.registerGlobalReceiver(
                CHANNEL,
                (client, handler, buffer, responseSender) -> {{
                    String encoded = buffer.readString(MAX_PAYLOAD_BYTES);
                    JsonObject parsed;
                    try {{
                        parsed = JsonParser.parseString(encoded).getAsJsonObject();
                    }} catch (RuntimeException invalidPayload) {{
                        return;
                    }}
                    client.execute(() -> update(parsed));
                }}
        );
        ClientPlayConnectionEvents.DISCONNECT.register(
                (handler, client) -> client.execute(() -> update(new JsonObject())));
    }}

    private static synchronized void update(JsonObject value) {{
        snapshot = value.deepCopy();
    }}

    public static synchronized JsonObject snapshot() {{
        return snapshot.deepCopy();
    }}

    public static synchronized Object value(String key) {{
        if (!snapshot.has(key)) return null;
        return GSON.fromJson(snapshot.get(key), Object.class);
    }}
}}
"""

    package_path = package_name.replace(".", "/")
    return {
        f"src/main/java/{package_path}/AuthoredNetworkSync.java":
            server_source,
        f"src/main/java/{package_path}/AuthoredNetworkClient.java":
            client_source,
    }


def _merged_lang_text(
    root: Path,
    relative: str,
    additions: Mapping[str, str],
) -> str | None:
    target = root / relative
    existing: dict[str, Any] = {}
    if target.is_file() and not target.is_symlink():
        try:
            parsed = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"TYPED_RESOURCE_LANGUAGE_INVALID: {relative}"
            ) from exc
        if not isinstance(parsed, dict):
            raise ValueError(
                f"TYPED_RESOURCE_LANGUAGE_INVALID: {relative}"
            )
        if all(parsed.get(str(key)) == str(value) for key, value in additions.items()):
            # Other artifact owners may already have contributed entries to
            # this file. A host replay with identical feedback keys must keep
            # the shared artifact's accepted bytes and checkpoint hash.
            return None
        existing = {
            str(key): value
            for key, value in parsed.items()
        }
    for key, value in additions.items():
        existing[str(key)] = str(value)
    return json.dumps(
        existing,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ) + "\n"


def _resource_policy_files(
    *,
    root: Path,
    package_name: str,
    mod_id: str,
    structured: Mapping[str, Any],
    minecraft_version: str = "",
) -> dict[str, str]:
    missing_rows = _structured_rows(
        structured,
        "resources_and_ui",
        "missing_resources",
    )
    accessibility_rows = _structured_rows(
        structured,
        "resources_and_ui",
        "accessibility",
    )
    package_path = package_name.replace(".", "/")
    files: dict[str, str] = {}

    if missing_rows:
        files[
            f"src/main/resources/assets/{mod_id}/models/item/"
            "mmm_missing_resource.json"
        ] = json.dumps(
            {
                "parent": "minecraft:item/generated",
                "textures": {
                    "layer0": "minecraft:item/barrier"
                },
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ) + "\n"
        files[
            f"src/main/resources/data/{mod_id}/mmm_policies/"
            "missing_resources.json"
        ] = json.dumps(
            {
                "schema_version": "mmm/missing-resource-policy-v1",
                "fallback_model": (
                    f"{mod_id}:item/mmm_missing_resource"
                ),
                "rules": [dict(row) for row in missing_rows],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ) + "\n"

    if accessibility_rows:
        en: dict[str, str] = {}
        ko: dict[str, str] = {}
        message_keys: list[str] = []
        for index, row in enumerate(accessibility_rows, 1):
            key = f"text.{mod_id}.accessibility_{index}"
            feedback = str(row.get("feedback") or "").strip()
            localization = str(
                row.get("localization") or ""
            ).strip()
            observation = str(
                row.get("observation") or ""
            ).strip()
            en[key] = feedback or observation or localization
            ko[key] = localization or feedback or observation
            message_keys.append(key)

        en_path = (
            f"src/main/resources/assets/{mod_id}/lang/en_us.json"
        )
        ko_path = (
            f"src/main/resources/assets/{mod_id}/lang/ko_kr.json"
        )
        for relative, additions in ((en_path, en), (ko_path, ko)):
            changed = _merged_lang_text(root, relative, additions)
            if changed is not None:
                files[relative] = changed

        if str(minecraft_version).strip().startswith("26."):
            # Changed 2026-10-08: Mojang Component replaces Yarn Text.
            send_lines = "\n".join(
                "            handler.player.sendSystemMessage("
                f"net.minecraft.network.chat.Component.translatable({json.dumps(key)}));"
                for key in message_keys
            )
        else:
            send_lines = "\n".join(
                "            handler.player.sendMessage("
                f"net.minecraft.text.Text.translatable({json.dumps(key)}), false);"
                for key in message_keys
            )
        files[
            f"src/main/java/{package_path}/"
            "AuthoredAccessibility.java"
        ] = f"""package {package_name};

import net.fabricmc.fabric.api.networking.v1.ServerPlayConnectionEvents;

// MMM:TYPED_ACCESSIBILITY_OWNER
public final class AuthoredAccessibility {{
    private static boolean registered;

    private AuthoredAccessibility() {{}}

    public static synchronized void register() {{
        if (registered) return;
        registered = true;
        ServerPlayConnectionEvents.JOIN.register(
                (handler, sender, server) -> {{
{send_lines}
                }}
        );
    }}
}}
"""
    return files

def validate_typed_plan_generation_contract(
    module: ProductionModule,
    *,
    package_name: str,
    mod_id: str,
) -> dict[str, Any]:
    """Dry-compile every model-free typed-host source contract before dispatch.
    Filesystem ownership/merge checks remain generation-time concerns. Semantic
    source rendering does not: the exact PlanIR/state/persistence/network
    renderers are exercised here so proposal lowering cannot defer contract
    mismatches into a generation worker.
    """
    module.validate()
    config = module.config
    raw_plan = config.get("typed_plan_ir")
    if not isinstance(raw_plan, Mapping) or not raw_plan:
        raise ValueError("TYPED_PLAN_IR_REQUIRED")
    configured_package = str(
        config.get("typed_plan_package") or package_name
    ).strip()
    if configured_package != package_name:
        raise ValueError(
            "TYPED_PLAN_PACKAGE_MISMATCH: "
            f"{configured_package!r} != {package_name!r}"
        )
    expected_path = _typed_program_path(package_name)
    configured_path = str(
        config.get("typed_plan_path") or expected_path
    ).replace("\\", "/").strip()
    if configured_path != expected_path:
        raise ValueError(
            "TYPED_PLAN_PATH_MISMATCH: "
            f"{configured_path!r} != {expected_path!r}"
        )

    raw_capabilities = config.get("typed_plan_capabilities")
    capabilities = (
        dict(raw_capabilities)
        if isinstance(raw_capabilities, Mapping)
        else {}
    )
    raw_plan, capabilities = bind_player_state_context(raw_plan, config.get("typed_plan_state_section"), capabilities)
    validate_scoped_state_identity(raw_plan, config.get("typed_plan_state_section"))
    files: dict[str, str] = {
        expected_path: render_typed_plan_java(
            raw_plan,
            package=package_name,
            capabilities=capabilities,
            minecraft_version=str(config.get("minecraft_version") or ""),
        )
    }
    from .source_ui_actions_java import render_source_ui_action_files
    files.update(render_source_ui_action_files(
        raw_plan, package=package_name, minecraft_version=config.get("minecraft_version", ""),
        sections=config.get("typed_plan_structured_sections", {}),
        server_transport=str(config.get("minecraft_version") or "") == "26.2"))
    from .typed_action_contract import action_bindings
    if action_bindings(raw_plan):
        from .typed_action_java import render_action_dispatch_java
        from .source_action_open_transport import partitioned_action_bindings
        physical = [row["action_id"] for row in partitioned_action_bindings(
            raw_plan, config.get("typed_plan_structured_sections", {})) if row["physical_target"]]
        files[f"src/main/java/{package_name.replace('.', '/')}/AuthoredActions.java"] = (
            render_action_dispatch_java(raw_plan, package=package_name, physical_open_actions=physical,
                                        server_transport=True))
        from .typed_action_transport import render_action_transport_java
        files[f"src/main/java/{package_name.replace('.', '/')}/AuthoredActionTransport.java"] = (
            render_action_transport_java(raw_plan, package=package_name, mod_id=mod_id,
                                         views=config.get("typed_conversion_action_views", {}),
                                         physical_actions=physical))
        from .typed_action_client import render_action_client_java
        files[f"src/client/java/{package_name.replace('.', '/')}/AuthoredActionsClient.java"] = render_action_client_java(
            raw_plan, package=package_name, mod_id=mod_id,
            minecraft_version=str(config.get("minecraft_version") or ""), packet_transport=True,
            views=config.get("typed_conversion_action_views", {}))
    from .source_action_open_transport import render_action_open_files
    files.update(render_action_open_files(
        raw_plan, config.get("typed_plan_structured_sections", {}),
        package=package_name, mod_id=mod_id,
        minecraft_version=str(config.get("minecraft_version") or "")))

    capability_ids = typed_plan_capability_ids(raw_plan)
    missing_capabilities = [
        capability_id
        for capability_id in capability_ids
        if capability_id not in capabilities
    ]
    if missing_capabilities:
        raise ValueError(
            "TYPED_PLAN_CAPABILITY_BINDING_REQUIRED: "
            + ", ".join(missing_capabilities)
        )
    if capability_ids:
        files[
            "src/main/java/"
            + package_name.replace(".", "/")
            + "/AuthoredHostCapabilities.java"
        ] = render_typed_host_capabilities_java(
            package_name,
            minecraft_version=str(config.get("minecraft_version") or ""),
        )

    (
        raw_state,
        raw_state_store,
        raw_network_sync,
        raw_resource_policy,
    ) = _normalized_typed_host_configs(config)
    raw_structured = config.get("typed_plan_structured_sections")
    structured = (
        dict(raw_structured)
        if isinstance(raw_structured, Mapping)
        else {}
    )
    state_authority_present = isinstance(raw_state, Mapping) and bool(raw_state)

    if raw_state_store is not None:
        if not isinstance(raw_state_store, Mapping):
            raise ValueError("TYPED_STATE_STORE_CONFIG_INVALID")
        if not state_authority_present:
            raise ValueError("TYPED_STATE_STORE_STATE_AUTHORITY_REQUIRED")
        files.update(
            _persistence_files(
                package_name=package_name,
                mod_id=mod_id,
                section=raw_state,
                config=raw_state_store,
                minecraft_version=str(config.get("minecraft_version") or ""),
                structured_sections=structured,
            )
        )

    from .source_ui_delivery import ui_delivery_contracts, ui_delivery_requires_state
    named_ui = ui_delivery_contracts(structured, minecraft_version=str(config.get("minecraft_version") or ""),
        recipient_bindings=config.get("typed_ui_recipient_bindings", {}),
        asset_partitions=config.get("typed_ui_asset_partitions", {}),
        state_bindings=config.get("typed_sync_state_bindings", {}),
        behavior_records=config.get("typed_behavior_presentation_records", ()))
    if named_ui and raw_network_sync is None:
        raw_network_sync = normalize_typed_network_sync_config({})
    network_sync_needs_state = False
    if raw_network_sync is not None:
        if not isinstance(raw_network_sync, Mapping):
            raise ValueError("TYPED_NETWORK_SYNC_CONFIG_INVALID")
        network_sync_needs_state = ui_delivery_requires_state(named_ui) or network_sync_requires_state(
            tuple(raw_network_sync.get("__covers", ()))
        )
        if network_sync_needs_state and not state_authority_present:
            raise ValueError("TYPED_NETWORK_STATE_AUTHORITY_REQUIRED")
        files.update(
            _network_policy_files(
                package_name=package_name,
                mod_id=mod_id,
                state_section=(
                    raw_state
                    if isinstance(raw_state, Mapping)
                    else {}
                ),
                config=raw_network_sync,
                minecraft_version=str(config.get("minecraft_version") or ""),
                synchronization_records=_structured_rows(
                    structured, "authority_and_network", "synchronization"
                ),
                ui_deliveries=named_ui,
                state_bindings=config.get("typed_sync_state_bindings", {}),
            )
        )

    if raw_resource_policy is not None and not isinstance(
        raw_resource_policy, Mapping
    ):
        raise ValueError("TYPED_RESOURCE_POLICY_CONFIG_INVALID")

    state_required = (
        typed_plan_uses_state(raw_plan)
        or raw_state_store is not None
        or network_sync_needs_state
        or state_authority_present
    )
    if state_required:
        if not state_authority_present:
            raise ValueError("TYPED_PLAN_STATE_AUTHORITY_REQUIRED")
        files[
            "src/main/java/"
            + package_name.replace(".", "/")
            + "/AuthoredStateModel.java"
        ] = render_production_state_java(
            raw_state,
            package_name=package_name,
            ui_deliveries=named_ui,
        )
        files.update(_state_lifecycle_files(package_name,
            config.get("typed_clock_state_policies", {}), structured))

    # Fail before Gradle's expensive compile/bootstrap if a typed HOST
    # renderer leaks Minecraft client-only classes into the common source set.
    # This applies to *all* typed-host files, not just AuthoredNetworkClient.
    if str(config.get("minecraft_version") or "").startswith("26."):
        for relative, java_source in files.items():
            if not relative.endswith(".java"):
                continue
            client_symbols = (
                "net.fabricmc.api.ClientModInitializer",
                "net.fabricmc.fabric.api.client.",
                "net.minecraft.client.",
            )
            if any(symbol in java_source for symbol in client_symbols):
                if not relative.startswith("src/client/java/"):
                    raise ValueError(
                        f"TYPED_CLIENT_SOURCE_SET_VIOLATION: {relative}"
                    )

    return {
        "source_count": len(files),
        "paths": tuple(sorted(files)),
        "state_required": state_required,
        "network_sync_needs_state": network_sync_needs_state,
    }


def generate_typed_plan_module(
    project_root: str | Path,
    *,
    module: ProductionModule,
) -> dict[str, Any]:
    """Compile a persisted Typed PlanIR directly into Java with no model access."""
    module.validate()
    config = module.config
    raw_plan = config.get("typed_plan_ir")
    if not isinstance(raw_plan, Mapping) or not raw_plan:
        raise ValueError("TYPED_PLAN_IR_REQUIRED")
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir() or root.is_symlink():
        raise ValueError("TYPED_PLAN_PROJECT_REQUIRED")
    info = inspect_fabric_project(root)
    package_name = str(
        config.get("typed_plan_package") or info.package_name
    ).strip()
    if package_name != info.package_name:
        raise ValueError(
            "TYPED_PLAN_PACKAGE_MISMATCH: "
            f"{package_name!r} != {info.package_name!r}"
        )
    expected_path = _typed_program_path(package_name)
    configured_path = str(
        config.get("typed_plan_path") or expected_path
    ).replace("\\", "/").strip()
    if configured_path != expected_path:
        raise ValueError(
            "TYPED_PLAN_PATH_MISMATCH: "
            f"{configured_path!r} != {expected_path!r}"
        )
    target = root / expected_path
    if target.exists():
        if not target.is_file() or target.is_symlink():
            raise ValueError("TYPED_PLAN_TARGET_INVALID")
        current = target.read_text(encoding="utf-8")
        if "// MMM:TYPED_PLAN_OWNER" not in current:
            raise ValueError("TYPED_PLAN_OWNERSHIP_CONFLICT")

    raw_capabilities = config.get("typed_plan_capabilities")
    capabilities = (
        dict(raw_capabilities)
        if isinstance(raw_capabilities, Mapping)
        else {}
    )
    raw_plan, capabilities = bind_player_state_context(raw_plan, config.get("typed_plan_state_section"), capabilities)
    validate_scoped_state_identity(raw_plan, config.get("typed_plan_state_section"))
    source = render_typed_plan_java(
        raw_plan,
        package=package_name,
        capabilities=capabilities,
        minecraft_version=str(config.get("minecraft_version") or ""),
    )
    files = {expected_path: source}
    from .source_ui_actions_java import materialize_source_ui_action_files
    files.update(materialize_source_ui_action_files(
        raw_plan, root=root, package=package_name,
        minecraft_version=config.get("minecraft_version", ""), assert_owned=_assert_host_owned_or_absent,
        sections=config.get("typed_plan_structured_sections", {}),
        server_transport=str(config.get("minecraft_version") or "") == "26.2"))
    from .typed_action_contract import action_bindings
    if action_bindings(raw_plan):
        from .typed_action_java import render_action_dispatch_java
        action_path = f"src/main/java/{package_name.replace('.', '/')}/AuthoredActions.java"
        _assert_host_owned_or_absent(root, action_path, marker="// MMM:TYPED_ACTION_DISPATCH_OWNER")
        from .source_action_open_transport import partitioned_action_bindings
        physical = [row["action_id"] for row in partitioned_action_bindings(
            raw_plan, config.get("typed_plan_structured_sections", {})) if row["physical_target"]]
        files[action_path] = render_action_dispatch_java(
            raw_plan, package=package_name, physical_open_actions=physical, server_transport=True)
        from .typed_action_transport import render_action_transport_java
        transport_path = f"src/main/java/{package_name.replace('.', '/')}/AuthoredActionTransport.java"
        _assert_host_owned_or_absent(root, transport_path, marker="// MMM:TYPED_ACTION_TRANSPORT_OWNER")
        files[transport_path] = render_action_transport_java(
            raw_plan, package=package_name, mod_id=info.mod_id,
            views=config.get("typed_conversion_action_views", {}), physical_actions=physical)
        from .typed_action_client import render_action_client_java
        action_client_path = f"src/client/java/{package_name.replace('.', '/')}/AuthoredActionsClient.java"
        _assert_host_owned_or_absent(root, action_client_path, marker="// MMM:TYPED_ACTION_CLIENT_OWNER")
        files[action_client_path] = render_action_client_java(
            raw_plan, package=package_name, mod_id=info.mod_id,
            minecraft_version=str(config.get("minecraft_version") or ""), packet_transport=True,
            views=config.get("typed_conversion_action_views", {}))
    else:
        # Retire all three owners together. Retained callers must compile
        # but cannot dispatch any removed action through an obsolete codec.
        action_path = f"src/main/java/{package_name.replace('.', '/')}/AuthoredActions.java"
        transport_path = f"src/main/java/{package_name.replace('.', '/')}/AuthoredActionTransport.java"
        action_client_path = f"src/client/java/{package_name.replace('.', '/')}/AuthoredActionsClient.java"
        if any((root / path).exists() for path in (action_path, transport_path, action_client_path)):
            from .typed_action_java import render_action_dispatch_java
            _assert_host_owned_or_absent(root, action_path, marker="// MMM:TYPED_ACTION_DISPATCH_OWNER")
            files[action_path] = render_action_dispatch_java(raw_plan, package=package_name)
            if (root / transport_path).exists():
                _assert_host_owned_or_absent(root, transport_path, marker="// MMM:TYPED_ACTION_TRANSPORT_OWNER")
                files[transport_path] = (f"package {package_name};\n// MMM:TYPED_ACTION_TRANSPORT_OWNER\n"
                                         "public final class AuthoredActionTransport { public static void register() {} "
                                         "public static boolean authorizedInputs(String action, Object actor, java.util.Map<String,Object> inputs) { return false; } }\n")
            if (root / action_client_path).exists():
                _assert_host_owned_or_absent(root, action_client_path, marker="// MMM:TYPED_ACTION_CLIENT_OWNER")
                files[action_client_path] = (
                    f"package {package_name};\n// MMM:TYPED_ACTION_CLIENT_OWNER\n"
                    "public final class AuthoredActionsClient implements net.fabricmc.api.ClientModInitializer {\n"
                    "    public void onInitializeClient() {}\n"
                    "    public static void open(String action) {}\n"
                    "    public static void openMenu() {}\n}\n")
    from .source_action_open_transport import render_action_open_files, retired_action_open_source
    open_files = render_action_open_files(
        raw_plan, config.get("typed_plan_structured_sections", {}),
        package=package_name, mod_id=info.mod_id,
        minecraft_version=str(config.get("minecraft_version") or ""))
    open_path = f"src/main/java/{package_name.replace('.', '/')}/AuthoredActionOpen.java"
    if not open_files and (root / open_path).exists():
        # A retained main initializer call still needs its generated owner,
        # but the retired server transport must no longer register a packet.
        open_files[open_path] = retired_action_open_source(package_name)
    for path in open_files:
        marker = ("// MMM:ACTION_OPEN_CLIENT_OWNER" if path.endswith("OpenClient.java")
                  else "// MMM:ACTION_OPEN_SERVER_OWNER")
        _assert_host_owned_or_absent(root, path, marker=marker)
    files.update(open_files)

    capability_ids = typed_plan_capability_ids(raw_plan)
    if capability_ids:
        missing = [
            capability_id
            for capability_id in capability_ids
            if capability_id not in capabilities
        ]
        if missing:
            raise ValueError(
                "TYPED_PLAN_CAPABILITY_BINDING_REQUIRED: "
                + ", ".join(missing)
            )
        capability_path = (
            "src/main/java/"
            + package_name.replace(".", "/")
            + "/AuthoredHostCapabilities.java"
        )
        _assert_host_owned_or_absent(
            root,
            capability_path,
            marker="// MMM:TYPED_HOST_CAPABILITIES_OWNER",
        )
        files[capability_path] = render_typed_host_capabilities_java(
            package_name,
            minecraft_version=str(config.get("minecraft_version") or ""),
        )

    raw_structured = config.get("typed_plan_structured_sections")
    structured = (
        dict(raw_structured)
        if isinstance(raw_structured, Mapping)
        else {}
    )
    (
        raw_state,
        raw_state_store,
        raw_network_sync,
        raw_resource_policy,
    ) = _normalized_typed_host_configs(config)
    state_authority_present = isinstance(raw_state, Mapping) and bool(raw_state)

    if raw_state_store is not None:
        if not isinstance(raw_state_store, Mapping):
            raise ValueError("TYPED_STATE_STORE_CONFIG_INVALID")
        if not state_authority_present:
            raise ValueError("TYPED_STATE_STORE_STATE_AUTHORITY_REQUIRED")
        files.update(
            _persistence_files(
                package_name=package_name,
                mod_id=info.mod_id,
                section=raw_state,
                config=raw_state_store,
                minecraft_version=str(config.get("minecraft_version") or ""),
                structured_sections=structured,
            )
        )

    from .source_ui_delivery import ui_delivery_contracts, ui_delivery_requires_state
    named_ui = ui_delivery_contracts(structured, minecraft_version=str(config.get("minecraft_version") or ""),
        recipient_bindings=config.get("typed_ui_recipient_bindings", {}),
        asset_partitions=config.get("typed_ui_asset_partitions", {}),
        state_bindings=config.get("typed_sync_state_bindings", {}),
        behavior_records=config.get("typed_behavior_presentation_records", ()))
    if named_ui and raw_network_sync is None:
        raw_network_sync = normalize_typed_network_sync_config({})
    network_sync_needs_state = False
    if raw_network_sync is not None:
        if not isinstance(raw_network_sync, Mapping):
            raise ValueError("TYPED_NETWORK_SYNC_CONFIG_INVALID")
        network_sync_needs_state = ui_delivery_requires_state(named_ui) or network_sync_requires_state(
            tuple(raw_network_sync.get("__covers", ()))
        )
        if network_sync_needs_state and not state_authority_present:
            raise ValueError("TYPED_NETWORK_STATE_AUTHORITY_REQUIRED")
        files.update(
            _network_policy_files(
                package_name=package_name,
                mod_id=info.mod_id,
                state_section=(
                    raw_state
                    if isinstance(raw_state, Mapping)
                    else {}
                ),
                config=raw_network_sync,
                minecraft_version=str(config.get("minecraft_version") or ""),
                synchronization_records=_structured_rows(
                    structured, "authority_and_network", "synchronization"
                ),
                ui_deliveries=named_ui,
                state_bindings=config.get("typed_sync_state_bindings", {}),
            )
        )

    if raw_resource_policy is not None:
        if not isinstance(raw_resource_policy, Mapping):
            raise ValueError("TYPED_RESOURCE_POLICY_CONFIG_INVALID")
        files.update(
            _resource_policy_files(
                root=root,
                package_name=package_name,
                mod_id=info.mod_id,
                structured=structured,
                minecraft_version=str(config.get("minecraft_version") or ""),
            )
        )

    _assert_host_owned_or_absent(
        root,
        expected_path,
        marker="// MMM:TYPED_PLAN_OWNER",
    )

    if raw_state_store is not None:
        package_path = package_name.replace(".", "/")
        store_path = (
            f"src/main/java/{package_path}/system/MmmPersistentStore.java"
        )
        bridge_path = (
            f"src/main/java/{package_path}/AuthoredStatePersistence.java"
        )
        _assert_exact_or_absent(
            root,
            store_path,
            expected=files[store_path],
        )
        _assert_host_owned_or_absent(
            root,
            bridge_path,
            marker="// MMM:TYPED_STATE_PERSISTENCE_OWNER",
        )

    if raw_network_sync is not None:
        package_path = package_name.replace(".", "/")
        _assert_host_owned_or_absent(
            root,
            f"src/main/java/{package_path}/AuthoredNetworkSync.java",
            marker="// MMM:TYPED_NETWORK_SYNC_OWNER",
        )
        _assert_host_owned_or_absent(
            root,
            _typed_network_client_source_path(
                package_name, str(config.get("minecraft_version") or ""),
            ),
            marker="// MMM:TYPED_NETWORK_CLIENT_OWNER",
        )
        # Resume may contain the pre-split 26.x version of this host file.
        if str(config.get("minecraft_version") or "").startswith("26."):
            _assert_host_owned_or_absent(
                root,
                f"src/main/java/{package_path}/AuthoredNetworkClient.java",
                marker="// MMM:TYPED_NETWORK_CLIENT_OWNER",
            )

    if raw_resource_policy is not None:
        package_path = package_name.replace(".", "/")
        accessibility_path = (
            f"src/main/java/{package_path}/AuthoredAccessibility.java"
        )
        if accessibility_path in files:
            _assert_host_owned_or_absent(
                root,
                accessibility_path,
                marker="// MMM:TYPED_ACCESSIBILITY_OWNER",
            )

    if (
        typed_plan_uses_state(raw_plan)
        or raw_state_store is not None
        or network_sync_needs_state
        or state_authority_present
    ):
        if not state_authority_present:
            raise ValueError("TYPED_PLAN_STATE_AUTHORITY_REQUIRED")
        state_path = (
            "src/main/java/"
            + package_name.replace(".", "/")
            + "/AuthoredStateModel.java"
        )
        _assert_host_owned_or_absent(
            root,
            state_path,
            marker="// MMM:TYPED_PLAN_STATE_OWNER",
        )
        files[state_path] = render_production_state_java(
            raw_state,
            package_name=package_name,
            ui_deliveries=named_ui,
        )
        lifecycle = _state_lifecycle_files(package_name,
            config.get("typed_clock_state_policies", {}), structured)
        for path in lifecycle:
            _assert_host_owned_or_absent(root, path, marker="// MMM:TYPED_STATE_LIFECYCLE_OWNER")
        files.update(lifecycle)

    # A resumed project can retain a previous state transport while the new
    # authored design no longer asks for one. Replace that old server transport
    # with a server-only stub before pruning its client and codec files; an old
    # generated initializer may still invoke AuthoredNetworkSync.register().
    if raw_network_sync is None:
        stale_sync_path = (
            f"src/main/java/{package_name.replace('.', '/')}/AuthoredNetworkSync.java"
        )
        if (root / stale_sync_path).exists():
            _assert_host_owned_or_absent(
                root, stale_sync_path, marker="// MMM:TYPED_NETWORK_SYNC_OWNER"
            )
            files.update(_server_only_network_policy_files(package_name))

    # Validate stale host artifacts before modifying any generated files.
    # A user-owned Java source with the same path must never be deleted.
    for relative, marker in _obsolete_network_artifacts(package_name, files).items():
        _assert_host_owned_or_absent(root, relative, marker=marker)

    patch_receipt = write_text_files(
        info,
        files,
        replace_existing=True,
    )
    retired_network_paths = _retire_obsolete_network_artifacts(root, package_name, files)
    if action_bindings(raw_plan):
        ensure_main_initializer_call(
            info, import_line=f"import {package_name}.AuthoredActionTransport",
            call_line="AuthoredActionTransport.register()", marker="typed-action-packet-transport",
        )
        ensure_client_entrypoint(info, entrypoint=f"{package_name}.AuthoredActionsClient")
    else:
        remove_client_entrypoint(info, entrypoint=f"{package_name}.AuthoredActionsClient")
    open_client_path = f"src/client/java/{package_name.replace('.', '/')}/AuthoredActionOpenClient.java"
    if open_client_path in files:
        ensure_main_initializer_call(
            info, import_line=f"import {package_name}.AuthoredActionOpen",
            call_line="AuthoredActionOpen.register()", marker="source-action-screen-open",
        )
        ensure_client_entrypoint(info, entrypoint=f"{package_name}.AuthoredActionOpenClient")
    else:
        remove_client_entrypoint(info, entrypoint=f"{package_name}.AuthoredActionOpenClient")
    if _state_lifecycle_files(package_name).keys() <= files.keys():
        ensure_main_initializer_call(
            info, import_line=f"import {package_name}.AuthoredStateLifecycle",
            call_line="AuthoredStateLifecycle.register()", marker="typed-state-lifecycle",
        )
    if raw_state_store is not None:
        ensure_main_initializer_call(
            info,
            import_line=f"import {package_name}.AuthoredStatePersistence",
            call_line="AuthoredStatePersistence.register()",
            marker="typed-state-persistence",
        )
    if raw_network_sync is not None:
        ensure_main_initializer_call(
            info,
            import_line=f"import {package_name}.AuthoredNetworkSync",
            call_line="AuthoredNetworkSync.register()",
            marker="typed-network-sync",
        )
        client_path = _typed_network_client_source_path(
            package_name, str(config.get("minecraft_version") or ""),
        )
        if client_path in files:
            ensure_client_entrypoint(
                info,
                entrypoint=f"{package_name}.AuthoredNetworkClient",
            )
        else:
            remove_client_entrypoint(
                info,
                entrypoint=f"{package_name}.AuthoredNetworkClient",
            )
    else:
        # Even a fully removed network platform module must not leave an
        # earlier client entrypoint in Fabric metadata after Java retirement.
        remove_client_entrypoint(
            info,
            entrypoint=f"{package_name}.AuthoredNetworkClient",
        )
    if raw_resource_policy is not None:
        package_path = package_name.replace(".", "/")
        accessibility_path = (
            f"src/main/java/{package_path}/AuthoredAccessibility.java"
        )
        if accessibility_path in files:
            ensure_main_initializer_call(
                info,
                import_line=f"import {package_name}.AuthoredAccessibility",
                call_line="AuthoredAccessibility.register()",
                marker="typed-accessibility",
            )
    _assert_network_project_consistency(info, package_name, files)
    touched_paths = sorted(set(files) | set(retired_network_paths))
    return {
        "schema_version": "mmm/custom-module-result-v3",
        "module_id": module.module_id,
        "kind": module.kind,
        "status": "SOURCE_GENERATED",
        "touched_paths": touched_paths,
        "retired_network_paths": list(retired_network_paths),
        "patch_receipt": patch_receipt,
        "operation_count": (
            len(patch_receipt.get("operations") or ()) + len(retired_network_paths)
        ),
        "required_gates": list(module.required_gates),
        "generation_verification": {
            "status": "PASS",
            "mode": "host_typed_plan_ir_deferred_to_pipeline",
            "compile_deferred": True,
            "model_calls": 0,
        },
        "runtime_tests": [
            "Execute the requested GameTest/runtime gates."
        ],
    }


__all__ = [
    "generate_typed_plan_module",
    "validate_typed_plan_generation_contract",
]
