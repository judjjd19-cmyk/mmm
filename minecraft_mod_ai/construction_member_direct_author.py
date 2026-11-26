"""Checked typed replacement for the historical independent member API."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .first_pass_java_declarations import declaration_frame



def _verify_direct_member(source: str, member: dict, context: dict) -> bool:
    """Prove a complete direct member against the selected target classpath.

    A syntactically valid Java method can reference nonexistent classes, the
    wrong Minecraft mappings, or client-only types. Do not commit its checkpoint
    before javac has resolved the generated owner compilation unit.
    """
    classpath = context.get("java_classpath")
    if not classpath:
        # A syntactically valid member with unknown imports or API owners is
        # NOT an accepted artifact. Do not persist unverifiable source from
        # an alternate caller that bypassed construction preflight.
        raise ValueError("CONSTRUCTION_DIRECT_TARGET_CLASSPATH_REQUIRED")
    from .javac_bridge import analyze_java
    owner = str(member["owner"])
    package, sep, class_name = owner.rpartition(".")
    if not sep or not package:
        raise ValueError("CONSTRUCTION_DIRECT_OWNER_INVALID")
    superclass = str(member.get("class_superclass") or "").strip()
    interfaces = tuple(member.get("class_interfaces") or ())
    header = "public class " + class_name
    if superclass:
        header += " extends " + superclass
    if interfaces:
        header += " implements " + ", ".join(interfaces)
    unit = "package " + package + ";\n" + header + " {\n" + source + "\n}\n"
    try:
        analyze_java(
            unit, classpath=classpath,
            java_version=str(context["target"]["java_version"]),
            filename=class_name + ".java",
        )
    except (ValueError, OSError, RuntimeError) as exc:
        # The complete diagnostic is passed to the *same* method correction
        # request; it is not converted into an alleged valid API match.
        raise ValueError("CONSTRUCTION_DIRECT_TARGET_SYMBOL_INVALID: " + str(exc)[:2400]) from exc
    return True


def eligible_method(member_task, symbols, context, *, owned_records=()) -> bool:
    """There is no independently selectable raw-source member engine."""
    return False


def compose_method(router, member_task, context, *, owner_name: str) -> str:
    from .construction_journal import JournaledConstructionRouter
    from .host_typed_member_author import HostTypedMemberCompiler
    from .java_operation_ir import parameter_records
    if not context.get("java_classpath") or not context.get("project_root"):
        raise ValueError("CONSTRUCTION_DIRECT_TARGET_CLASSPATH_REQUIRED")
    member = context["symbols"][member_task.owner_symbol]
    owner = str(member["owner"])
    if owner.rsplit(".", 1)[-1] != owner_name:
        raise ValueError("CONSTRUCTION_DIRECT_OWNER_INVALID")

    def frame_of(row):
        kind = {"FIELD": "field", "METHOD": "method", "CONSTRUCTOR": "constructor"}[row["kind"]]
        metadata = {
            "visibility": row.get("visibility", "private"),
            "static": bool(row.get("static", False)),
            "final": bool(row.get("final", False)),
            "return_type": row.get("generic_return_type", row.get("return_type", "void")),
            "parameters": parameter_records(row),
            "throws": list(row.get("throws", ())),
            "annotations": list(row.get("annotations", ())),
            "type_parameters": row.get("type_parameters", ""),
        }
        if kind == "field":
            metadata["type"] = metadata["return_type"]
        name = owner_name if kind == "constructor" else row["name"]
        return declaration_frame(kind, name, metadata, allow_uninitialized=False)

    frame = frame_of(member)
    declarations = []
    for row in context["symbols"].values():
        if row.get("owner") != owner or row.get("kind") not in {"FIELD", "METHOD", "CONSTRUCTOR"}:
            continue
        sibling = frame_of(row)
        if sibling["kind"] == "field":
            signature = sibling["prefix"].rstrip().removesuffix("=").rstrip() + ";"
        else:
            signature = sibling["prefix"].rstrip().removesuffix("{").rstrip() + " { ... }"
        declarations.append({"kind": sibling["kind"], "owner": owner_name,
            "name": row["name"], "signature": signature})
    header = "public class " + owner_name
    if member.get("class_superclass"):
        header += " extends " + member["class_superclass"]
    if member.get("class_interfaces"):
        header += " implements " + ", ".join(member["class_interfaces"])
    spec = {"target_path": member_task.target_path, "task": member_task.to_dict(),
            "bindings": {"package_name": owner.rpartition(".")[0], "class_name": owner_name}}
    journal = router if isinstance(router, JournaledConstructionRouter) else JournaledConstructionRouter(
        router, context["project_root"], spec, context)
    compiler = HostTypedMemberCompiler(context["symbols"], outer_owner=owner,
        target_path=member_task.target_path, prerequisites=context.get("host_verified_prerequisite_api", ()),
        state_contracts=context.get("host_state_access", ()),
        source_pages=context.get("source_pages", {}),
        authoring_contract=context.get("authoring_contract", {}))
    frame["host_state_access"] = list(context.get("host_state_access", ()))
    messages = [{"role": "user", "content": json.dumps({
        "assigned_task": member_task.to_dict(),
        "target": context["target"], "declared_member_api": declarations,
        "materialized_prerequisite_api": list(context.get("host_verified_prerequisite_api", ())),
    }, ensure_ascii=False, default=str)}]
    return compiler.author(journal, messages, data_name="typed_independent_member",
        frame=frame, owner=owner_name, purpose=member_task.intent,
        declarations=declarations, class_headers={owner_name: {"declaration": header}},
        require_effect=member.get("return_type") == "void" and member["kind"] == "METHOD",
        source_validator=lambda source: _verify_direct_member(source, member, context),
        validation_identity="typed-independent-member-v1")
