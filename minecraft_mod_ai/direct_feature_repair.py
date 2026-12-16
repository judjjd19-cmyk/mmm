"""Repair authored feature members from compiler errors, without proof routing."""
from __future__ import annotations

import hashlib
import json
import re

from .host_java_imports import host_add_verified_imports
from .java_member_diagnostics import (
    _failing_member,
    _first_compiler_error,
    _host_declared_neighbor_signatures,
    member_compiler_errors,
)
from .java_region_parser import _parse


def _field_initializer(source, diagnostic, filename):
    # Select the same target as method repair before looking for a field.
    # A companion such as OtherDemo.java must never select a line in Demo.java.
    diagnostic = _first_compiler_error(diagnostic, filename=filename)
    line = re.search(r"(?<![\w$])" + re.escape(filename) + r":(\d+):", diagnostic)
    if line is None:
        raise ValueError("JAVA_HOST_REPAIR_NO_SOURCE_LINE")
    number = int(line[1])
    raw, root = _parse(source)
    pending = [root]
    while pending:
        node = pending.pop()
        if not node.start_point.row + 1 <= number <= node.end_point.row + 1:
            continue
        if node.type == "field_declaration":
            variables = [n for n in node.named_children if n.type == "variable_declarator"]
            value = variables[0].child_by_field_name("value") if len(variables) == 1 else None
            if value is None:
                break
            frame = {"kind": "field",
                     "prefix": raw[node.start_byte:value.start_byte].decode(),
                     "suffix": raw[value.end_byte:node.end_byte].decode()}
            return raw, node, raw[node.start_byte:node.end_byte].decode(), frame
        pending.extend(reversed(node.named_children))
    raise ValueError("JAVA_HOST_REPAIR_NOT_A_MEMBER_DIAGNOSTIC: " + diagnostic.splitlines()[0])


def _repair_payload(context, source, original, frame, diagnostic):
    implementation = context.get("implementation_context") or {}
    return {
        "host_java_authoring": True,
        **{key: implementation.get(key) for key in (
            "original_feature_goal", "implementation_requirements",
            "retained_typed_behavior", "owned_runtime_records")},
        "assigned_behaviors": list(context.get("behaviors") or ()),
        "runtime_state_bindings": dict(context.get("runtime_state_bindings") or {}),
        "target_path": context["target_path"], "javac_diagnostic": diagnostic,
        "current_member": original, "response_source_frame": frame,
        "host_declared_neighbor_signatures": _host_declared_neighbor_signatures(
            source, selected_name=original.split("{", 1)[0].strip()),
        "inspected_api": context.get("api_evidence") or {},
        "materialized_prerequisite_api": list(context.get("prerequisite_api") or ()),
        "host_state_access": list(context.get("state_access") or ()),
        "available_fabric_callbacks": implementation.get("available_fabric_callbacks", []),
    }


def _scoped_repair_identity_fields(payload, frame):
    # This context describes the existing member and its constraints. It
    # cannot add a callable API; executable evidence still comes from the
    # verified symbol and prerequisite inventories below.
    from .java_authoring_prompt import java_body_messages

    repair_messages = java_body_messages(
        [{"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}],
        frame,
    )
    model_view = json.loads(repair_messages[-1]["content"])
    return {key: model_view.get(key) for key in (
        "original_feature_goal", "implementation_requirements", "retained_typed_behavior",
        "owned_runtime_records", "assigned_behaviors", "runtime_state_bindings",
        "target_path", "javac_diagnostic", "current_member",
    )}

def _include_host_state_access(frame, context):
    if context.get("state_access"):
        frame["host_state_access"] = list(context["state_access"])


def repair_direct_feature_member(router, source, diagnostic, *, context):
    """Use the actual failed member and original feature context for source repair."""
    filename = context["filename"]
    focused = _first_compiler_error(diagnostic, filename=filename)
    try:
        raw, node, original, frame = _failing_member(source, focused, filename=filename)
    except ValueError as exc:
        if "NOT_A_MEMBER_DIAGNOSTIC" not in str(exc):
            raise
        raw, node, original, frame = _field_initializer(source, focused, filename)
    _include_host_state_access(frame, context)
    focused = member_compiler_errors(diagnostic, filename, node)
    payload = _repair_payload(context, source, original, frame, focused)
    repair_contract = _scoped_repair_identity_fields(payload, frame)
    repair_identity = hashlib.sha256(json.dumps(
        repair_contract, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    from .host_typed_member_author import (
        HostTypedMemberCompiler,
        parsed_member_inventory,
    )
    from .java_region_parser import _name
    declarations, headers = parsed_member_inventory(source)
    compiler = HostTypedMemberCompiler(context["symbols"], outer_owner=context["owner"],
        target_path=context["target_path"], prerequisites=context.get("prerequisite_api", ()),
        state_contracts=context.get("state_access", ()),
        authoring_contract={
            **(context.get("source_api_context") or {}).get("authoring_contract", {}),
            "compiler_repair": repair_contract,
        })
    fingerprint = hashlib.sha256((original + focused).encode()).hexdigest()[:16]
    revised = compiler.author(router, [{"role": "user", "content": json.dumps(
            payload, ensure_ascii=False, default=str)}],
        data_name=f"typed_direct_member_repair_{context['attempt']}_{fingerprint}",
        frame=frame, owner=_name(node.parent.parent, raw),
        purpose=context.get("original_requirement") or "Preserve the original member behavior and resolve the actual compiler diagnostic.",
        declarations=declarations, class_headers=headers, rejected_source=original,
        validation_identity=repair_identity,
        require_effect=frame["kind"] == "method" and bool(re.search(r"\bvoid\s+\w+\s*\(", frame["prefix"])))
    updated = (raw[:node.start_byte] + revised.encode() + raw[node.end_byte:]).decode()
    updated = re.sub(r"(?m)^import\s+(?:static\s+)?[\w.$*]+\s*;\s*\n", "", updated)
    return host_add_verified_imports(
        updated, symbols=context["symbols"], owner=context["owner"],
        target_path=context["target_path"])
