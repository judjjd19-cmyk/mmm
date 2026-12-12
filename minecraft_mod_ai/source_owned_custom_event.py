"""Materialize a real Fabric custom event from an explicitly inspected source site.

A Java method's presence is evidence of a possible injection site, NOT proof
that it represents the requested gameplay occurrence. The caller must supply
an explicitly bound site symbol, and runtime acceptance must still exercise
the user's original trigger/effects. No default Minecraft event is substituted.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from collections.abc import Mapping

from .java_operation_ir import parameter_types


_CLASS = re.compile(r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$")
_PRIMITIVE = {
    "void": "V", "boolean": "Z", "byte": "B", "char": "C",
    "short": "S", "int": "I", "long": "J", "float": "F", "double": "D",
}


def _descriptor(type_name: str) -> str:
    kind = str(type_name)
    if kind.endswith("[]"):
        return "[" + _descriptor(kind[:-2])
    if kind in _PRIMITIVE:
        return _PRIMITIVE[kind]
    if not _CLASS.fullmatch(kind):
        raise ValueError("SOURCE_SITE_JVM_TYPE_INVALID: " + kind)
    return "L" + kind.replace(".", "/") + ";"


def _atomic_write(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".mmm-source-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(contents)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _real_source_symbol(row, kind):
    return (isinstance(row, Mapping) and row.get("kind") == kind
            and row.get("provenance") != "construction_plan")


def _verified_method(symbols: Mapping, site_ref: str) -> dict:
    row = symbols.get(site_ref)
    if not _real_source_symbol(row, "METHOD"):
        raise ValueError("SOURCE_SITE_METHOD_NOT_INSPECTED: " + site_ref)
    owner, name = row.get("owner"), row.get("name")
    if (not isinstance(owner, str) or not _CLASS.fullmatch(owner)
            or not isinstance(name, str)
            or re.fullmatch(r"[A-Za-z_$][\w$]*", name) is None
            or name in {"<init>", "<clinit>"}):
        raise ValueError("SOURCE_SITE_OWNER_OR_METHOD_INVALID")
    access = int(row.get("access") or 0)
    # No static method, native/abstract bytecode or synthetic bridge can be
    # injected by the receiver-bound host adapter.
    if (access & (8 | 256 | 1024 | 4096)) or row.get("static"):
        raise ValueError("SOURCE_SITE_NOT_INJECTABLE")
    parent = symbols.get(owner)
    if not _real_source_symbol(parent, "CLASS"):
        # Bytecode symbol tables may key classes by an opaque symbol ID.
        # Require their actual inspected CLASS entry, not a string guess.
        parent = next((value for value in symbols.values()
                       if _real_source_symbol(value, "CLASS")
                       and value.get("owner") == owner), None)
    if parent is None:
        raise ValueError("SOURCE_SITE_OWNER_NOT_INSPECTED")
    args = list(parameter_types(row))
    ret = str(row.get("return_type") or "")
    descriptor = "(" + "".join(_descriptor(value) for value in args) + ")" + _descriptor(ret)
    checked = dict(row)
    checked.update(owner=owner, name=name, arguments=args, result=ret, descriptor=descriptor)
    return checked


def _site_parameters(site):
    return [site["owner"], *site["arguments"]]


def inspected_site_callback_contract(symbols, site_ref):
    """Exact future listener ABI, before any Mixin or event is generated.

    No event ID is asserted here. Only the receiver and the actual method
    parameters are available. An eventual registration must still be proven.
    """
    site = _verified_method(symbols, site_ref)
    return {"source_site_ref": site_ref, "parameters": _site_parameters(site),
            "return_type": "void", "throws": [], "type_parameters": [],
            "provenance": "verified_source_site_mixin"}


def site_satisfies_callback_contract(symbols, site_ref, contract_check):
    if contract_check is None:
        return True
    try:
        abi = inspected_site_callback_contract(symbols, site_ref)
    except ValueError:
        return False
    return bool(contract_check(abi))


def plan_verified_custom_event(
    *, symbols: Mapping, source_site_ref: str, behavior_id: str,
    package: str, mod_id: str, at: str = "HEAD", side: str = "COMMON",
    java_version: int = 25,
) -> dict:
    """Return exact source files and an ABI; this function does not write."""
    if not behavior_id or not isinstance(behavior_id, str):
        raise ValueError("SOURCE_SITE_BEHAVIOR_REQUIRED")
    if not _CLASS.fullmatch(package + ".Generated"):
        raise ValueError("SOURCE_SITE_PACKAGE_INVALID")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", mod_id):
        raise ValueError("SOURCE_SITE_MOD_ID_INVALID")
    if at not in {"HEAD", "RETURN"}:
        raise ValueError("SOURCE_SITE_INJECTION_POINT_INVALID")
    if side not in {"COMMON", "CLIENT"}:
        raise ValueError("SOURCE_SITE_SIDE_INVALID")
    if type(java_version) is not int or java_version not in {17, 21, 25}:
        raise ValueError("SOURCE_SITE_JAVA_COMPATIBILITY_INVALID")
    site = _verified_method(symbols, source_site_ref)
    # The origin/timing type is derived from the inspected method and survives
    # checkpoint replay. Never rely on a transient callback dictionary marker.
    sampled_state_tick = (
        at == "RETURN"
        and (site["owner"], site["name"]) in {
            ("net.minecraft.server.level.ServerLevel", "tick"),
            ("net.minecraft.server.MinecraftServer", "tickServer"),
        }
    )
    if (str(site.get("side") or "COMMON").upper() == "CLIENT"
            and side != "CLIENT"):
        raise ValueError(
            "SOURCE_SITE_SIDE_MISMATCH: client-only method cannot be "
            "injected from a common server Mixin"
        )
    digest = hashlib.sha256(
        (behavior_id + "\0" + source_site_ref + "\0" + at).encode()
    ).hexdigest()[:16]
    event_name, mixin_name = "MmmEvent" + digest, "MmmMixin" + digest
    event_owner = package + "." + event_name
    mixin_file = mod_id + ".mmm_" + digest + ".mixins.json"
    args = _site_parameters(site)
    declarations = ", ".join(
        type_name + " v" + str(i) for i, type_name in enumerate(args)
    )
    names = ", ".join("v" + str(i) for i in range(len(args)))
    call_args = ", ".join(
        type_name + " arg" + str(i) for i, type_name in enumerate(site["arguments"])
    )
    invoke_args = ", ".join(
        ["(" + site["owner"] + ")(Object)this"]
        + ["arg" + str(i) for i in range(len(site["arguments"]))]
    )
    callback_kind = ("org.spongepowered.asm.mixin.injection.callback.CallbackInfo"
                     if site["result"] == "void" else
                     "org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable<?>")
    callback_signature = ", ".join(filter(None, [call_args, callback_kind + " callback"]))
    source = f"""package {package};

// MMM:INSPECTED_SOURCE_EVENT:{digest}
public final class {event_name} {{
    private {event_name}() {{}}
    @FunctionalInterface public interface Listener {{
        void onEvent({declarations});
    }}
    public static final net.fabricmc.fabric.api.event.Event<Listener> EVENT =
        net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
            Listener.class, listeners -> ({names}) -> {{
                for (Listener listener : listeners) listener.onEvent({names});
            }}
        );
}}
"""
    injection = f"""package {package}.mixin;

@org.spongepowered.asm.mixin.Mixin({site['owner']}.class)
public abstract class {mixin_name} {{
    @org.spongepowered.asm.mixin.injection.Inject(
        method = "{site['name']}{site['descriptor']}",
        at = @org.spongepowered.asm.mixin.injection.At("{at}"),
        require = 1
    )
    private void mmmObserved({callback_signature}) {{
        {event_owner}.EVENT.invoker().onEvent({invoke_args});
    }}
}}
"""
    config = {
        "required": True, "package": package + ".mixin",
        "compatibilityLevel": "JAVA_" + str(java_version),
        ("client" if side == "CLIENT" else "mixins"): [mixin_name],
        "injectors": {"defaultRequire": 1},
    }
    package_path = package.replace(".", "/")
    source_root = "src/client/java" if side == "CLIENT" else "src/main/java"
    files = {
        f"{source_root}/{package_path}/{event_name}.java": source,
        f"{source_root}/{package_path}/mixin/{mixin_name}.java": injection,
        f"src/main/resources/{mixin_file}":
            json.dumps(config, indent=2, ensure_ascii=False) + "\n",
    }
    return {
        "schema": "mmm/inspected-custom-source-v1",
        "behavior_id": behavior_id,
        "source_site_ref": source_site_ref,
        "source_descriptor": site["descriptor"],
        "mixin_config": mixin_file,
        "files": files,
        "callback": {
            "behavior_id": behavior_id,
            "event_id": event_owner + "#EVENT", "event_owner": event_owner,
            "event_field": "EVENT", "event_interface": event_owner + ".Listener",
            "method": "onEvent", "parameters": args, "return_type": "void",
            "type_parameters": [], "throws": [],
            "provenance": "verified_source_site_mixin",
            **({"sampled_state_tick": True, "source_site_ref": source_site_ref}
               if sampled_state_tick else {}),
        },
        "runtime_verified": False,
    }


def materialize_verified_custom_event(
    *, project_root: str | Path, symbols: Mapping, source_site_ref: str,
    behavior_id: str, package: str, at: str = "HEAD", side: str = "COMMON",
    java_version: int = 25,
) -> dict:
    """Install event, Mixin and manifest atomically per process, idempotently.

    Call only for an explicitly assigned, inspected source method. Runtime
    injection verification and behavioral playtesting remain mandatory.
    """
    root = Path(project_root).resolve()
    manifest = root / "src/main/resources/fabric.mod.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_REQUIRED")
    import fcntl
    from .project_write_lock import project_write_lock
    lock = root / ".mmm/source-producer.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with project_write_lock(root), lock.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or not isinstance(metadata.get("id"), str):
            raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_INVALID")
        mixins = metadata.get("mixins", [])
        if not isinstance(mixins, list) or any(not (
                isinstance(x, str) or
                (isinstance(x, dict) and isinstance(x.get("config"), str)
                 and x.get("environment") in {"client", "server", "*"})
        ) for x in mixins):
            raise ValueError("SOURCE_SITE_FABRIC_MIXINS_INVALID")
        result = plan_verified_custom_event(
            symbols=symbols, source_site_ref=source_site_ref,
            behavior_id=behavior_id, package=package, mod_id=metadata["id"],
            at=at, side=side, java_version=java_version,
        )
        manifest_entry = ({"config": result["mixin_config"], "environment": "client"}
                          if side == "CLIENT" else result["mixin_config"])
        existing_entries = [
            row for row in mixins
            if (row if isinstance(row, str) else row.get("config")) == result["mixin_config"]
        ]
        if existing_entries and (
                len(existing_entries) != 1 or existing_entries[0] != manifest_entry):
            # A client Mixin registered as a bare string loads on a dedicated
            # server. Reject scope drift *before* creating any source files.
            raise ValueError("SOURCE_SITE_MIXIN_ENVIRONMENT_MISMATCH")
        # Preflight ALL output paths, the registration scope and the receipt
        # before writing any part of a multi-file event. Previously a stale
        # receipt was checked only after the Mixin had already been registered.
        for relative, contents in result["files"].items():
            candidate = root / relative
            path = candidate.resolve()
            if path != candidate.absolute() or not path.is_relative_to(root):
                raise ValueError("SOURCE_SITE_PATH_UNSAFE")
            if path.exists() and path.read_text(encoding="utf-8") != contents:
                raise ValueError("SOURCE_SITE_EXISTING_FILE_CONFLICT: " + relative)
        digest = hashlib.sha256(
            (behavior_id + "\0" + source_site_ref + "\0" + at).encode()
        ).hexdigest()[:16]
        receipt = {
            "schema": "mmm/inspected-custom-source-receipt-v1",
            "behavior_id": behavior_id, "source_site_ref": source_site_ref,
            "package": package, "side": side, "java_version": java_version,
            "at": at,
        }
        receipt_path = root / ".mmm/source-producers" / (digest + ".json")
        expected_receipt = json.dumps(receipt, sort_keys=True, ensure_ascii=False) + "\n"
        if receipt_path.is_symlink():
            raise ValueError("SOURCE_SITE_RECEIPT_SYMLINK")
        if receipt_path.exists() and receipt_path.read_text(encoding="utf-8") != expected_receipt:
            raise ValueError("SOURCE_SITE_RECEIPT_CONFLICT")

        # Each replace is atomic, but several replaces are not one
        # transaction. Roll back only THIS invocation's writes on an ordinary
        # write failure. Existing identical artifacts are never overwritten.
        changes = [
            (root / relative, contents)
            for relative, contents in result["files"].items()
            if not (root / relative).exists()
        ]
        if not existing_entries:
            updated_metadata = {**metadata, "mixins": [*mixins, manifest_entry]}
            changes.append((
                manifest, json.dumps(updated_metadata, ensure_ascii=False, indent=2) + "\n"
            ))
        # The proof receipt is the last write after all source and manifest files.
        if not receipt_path.exists():
            changes.append((receipt_path, expected_receipt))
        original_manifest = manifest.read_text(encoding="utf-8")
        try:
            for path, contents in changes:
                _atomic_write(path, contents)
        except BaseException as write_error:
            # The atomic rename may succeed and THEN raise (e.g. when the
            # caller observes a post-write I/O failure). The path will never
            # appear in a "completed" list in that case; inspect ALL intended
            # writes instead of rolling back only returned calls.
            rollback_errors = []
            for path, contents in reversed(changes):
                try:
                    if path == manifest:
                        actual = path.read_text(encoding="utf-8")
                        if actual == original_manifest:
                            continue
                        if actual != contents:
                            raise ValueError("manifest changed to unknown bytes")
                        _atomic_write(path, original_manifest)
                    elif path.exists() or path.is_symlink():
                        if path.is_symlink() or path.read_text(encoding="utf-8") != contents:
                            raise ValueError("new source changed to unknown bytes")
                        path.unlink()
                except BaseException as rollback_error:
                    rollback_errors.append((str(path), str(rollback_error)))
            # Never report a successful rollback without checking the bytes.
            for path, _contents in changes:
                try:
                    restored = (
                        path.read_text(encoding="utf-8") == original_manifest
                        if path == manifest else
                        not path.exists() and not path.is_symlink()
                    )
                    if not restored:
                        raise ValueError("rollback did not restore original state")
                except BaseException as rollback_error:
                    rollback_errors.append((str(path), str(rollback_error)))
            if rollback_errors:
                raise ValueError(
                    "SOURCE_SITE_WRITE_ROLLBACK_UNCERTAIN: " + repr(rollback_errors)
                ) from write_error
            raise
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return result



def read_verified_custom_event_receipts(
    *, project_root: str | Path, symbols: Mapping, behavior_ids,
    package: str, side: str = "COMMON",
) -> list[dict]:
    """Reproduce each generated producer from its inspected origin and bytes.

    A receipt by itself is never valid source evidence. Stale or tampered Java,
    missing Mixin configuration, uninspected sites and mismatched mod metadata
    are rejected before an event may satisfy registration proof.
    """
    root = Path(project_root).resolve()
    manifest = root / "src/main/resources/fabric.mod.json"
    if manifest.is_symlink():
        raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_SYMLINK")
    if not manifest.is_file():
        return []
    config = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("id"), str):
        raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_INVALID")
    present = config.get("mixins", [])
    if not isinstance(present, list):
        raise ValueError("SOURCE_SITE_FABRIC_MIXINS_INVALID")
    if any(not (isinstance(row, str) or (
            isinstance(row, dict) and isinstance(row.get("config"), str)
            and row.get("environment") in {"client", "server", "*"}
    )) for row in present):
        raise ValueError("SOURCE_SITE_FABRIC_MIXINS_INVALID")
    allowed = set(behavior_ids)
    folder = root / ".mmm/source-producers"
    if not folder.is_dir():
        return []
    checked = {}
    for receipt_path in folder.glob("*.json"):
        if receipt_path.is_symlink():
            raise ValueError("SOURCE_SITE_RECEIPT_SYMLINK")
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != "mmm/inspected-custom-source-receipt-v1":
            raise ValueError("SOURCE_SITE_RECEIPT_SCHEMA_INVALID")
        behavior_id = data.get("behavior_id")
        if behavior_id not in allowed or data.get("package") != package or data.get("side") != side:
            continue
        if behavior_id in checked:
            raise ValueError("SOURCE_SITE_RECEIPT_DUPLICATE_BEHAVIOR")
        if (not isinstance(behavior_id, str)
                or not isinstance(data.get("source_site_ref"), str)
                or not isinstance(data.get("at"), str)):
            raise ValueError("SOURCE_SITE_RECEIPT_IDENTITY_INVALID")
        expected_receipt_name = hashlib.sha256(
            (behavior_id + "\0" + data["source_site_ref"] + "\0" + data["at"]).encode()
        ).hexdigest()[:16] + ".json"
        if receipt_path.name != expected_receipt_name:
            raise ValueError("SOURCE_SITE_RECEIPT_FILENAME_MISMATCH")
        expected_bytes = json.dumps({
            "schema": "mmm/inspected-custom-source-receipt-v1",
            "behavior_id": behavior_id,
            "source_site_ref": data["source_site_ref"],
            "package": package,
            "side": side,
            "java_version": data["java_version"],
            "at": data["at"],
        }, sort_keys=True, ensure_ascii=False) + "\n"
        if receipt_path.read_text(encoding="utf-8") != expected_bytes:
            raise ValueError("SOURCE_SITE_RECEIPT_CONTENT_MISMATCH")
        expected = plan_verified_custom_event(
            symbols=symbols, source_site_ref=data["source_site_ref"],
            behavior_id=behavior_id, package=package,
            mod_id=config["id"], at=data["at"], side=side,
            java_version=data["java_version"],
        )
        manifest_entry = ({"config": expected["mixin_config"], "environment": "client"}
                          if side == "CLIENT" else expected["mixin_config"])
        entries = [
            row for row in present
            if (row if isinstance(row, str) else row.get("config")) == expected["mixin_config"]
        ]
        if not entries:
            raise ValueError("SOURCE_SITE_MIXIN_NOT_REGISTERED")
        if len(entries) != 1 or entries[0] != manifest_entry:
            raise ValueError("SOURCE_SITE_MIXIN_ENVIRONMENT_MISMATCH")
        for name, contents in expected["files"].items():
            expected_path = root / name
            path = expected_path.resolve()
            if (path != expected_path.absolute()
                    or not path.is_relative_to(root)
                    or not path.is_file()):
                raise ValueError("SOURCE_SITE_MATERIALIZED_FILE_MISSING")
            if path.read_text(encoding="utf-8") != contents:
                raise ValueError("SOURCE_SITE_MATERIALIZED_FILE_MISMATCH")
        checked[behavior_id] = expected["callback"]
    return list(checked.values())
