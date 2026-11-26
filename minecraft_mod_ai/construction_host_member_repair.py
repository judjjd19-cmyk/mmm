"""Repair one Java member selected by an actual javac source diagnostic.

Tree-sitter supplies the source byte range. The model receives a fixed member
signature and compiler evidence; other checked members remain byte-identical.
"""
from __future__ import annotations

import hashlib
import json
import re

from .java_member_diagnostics import (
    _failing_member, _first_compiler_error, _host_declared_neighbor_signatures,
)





def _comma_separated_java_types(text: str) -> list[str]:
    """Split javac parameter lists without splitting generic type arguments."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
            if depth < 0:
                return []
        elif char == "," and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
    if depth:
        return []
    return [*parts, text[start:].strip()] if text.strip() else []


def _javac_constructor_repair(source: str, diagnostic: str, *, filename: str) -> str | None:
    """Apply a javac-proven parent constructor call; never guess an overload.

    The verified source compiler runs again before the candidate is accepted.
    """
    match = re.search(
        r"constructor\s+([\w$]+)\s+in class\s+[\w$]+\s+cannot be applied"
        r"[\s\S]*?required:\s*([^\r\n]+)\s*"
        r"found:\s*no arguments",
        diagnostic,
    )
    if match is None:
        return None
    superclass = re.search(r"\bextends\s+([\w.$]+)", source)
    if superclass is None or superclass.group(1).split(".")[-1] != match.group(1):
        return None
    try:
        raw, node, _original, _frame = _failing_member(
            source, diagnostic, filename=filename)
    except ValueError:
        return None
    if node.type != "constructor_declaration":
        return None
    parameters_node = node.child_by_field_name("parameters")
    body = node.child_by_field_name("body")
    if parameters_node is None or body is None:
        return None
    declared = []
    for parameter in parameters_node.named_children:
        if parameter.type != "formal_parameter":
            return None
        declared_type = parameter.child_by_field_name("type")
        declared_name = parameter.child_by_field_name("name")
        if declared_type is None or declared_name is None:
            return None
        declared.append((
            raw[declared_type.start_byte:declared_type.end_byte].decode("utf-8"),
            raw[declared_name.start_byte:declared_name.end_byte].decode("utf-8"),
        ))
    required = _comma_separated_java_types(match.group(2))
    if len(required) != len(declared) or not required:
        return None
    def base_type(type_name: str) -> str:
        return re.sub(r"<.*", "", type_name).strip().split(".")[-1]
    if any(base_type(want) != base_type(have) for want, (have, _name) in zip(required, declared)):
        return None

    old_body = raw[body.start_byte:body.end_byte].decode("utf-8")
    if re.search(r"^\s*(?:super|this)\s*\(", old_body[1:-1]):
        return None
    remaining = old_body[1:-1]
    # Javac has proved these inherited fields inaccessible. Remove only
    # trivial assignments from constructor arguments or from that same field.
    invalid_fields = set(re.findall(
        r"\b([A-Za-z_$][\w$]*)\s+has private access in\s+[\w.$]+", diagnostic))
    parameter_names = {name for _type, name in declared}
    for field_name in invalid_fields:
        allowed_rhs = parameter_names | {"this." + field_name}
        assignment = re.compile(
            r"(?m)^[ \t]*this\." + re.escape(field_name)
            + r"\s*=\s*(?:" + "|".join(re.escape(name) for name in sorted(allowed_rhs))
            + r")\s*;[ \t]*(?:\r?\n)?"
        )
        remaining = assignment.sub("", remaining)
    new_body = ("{\n    super(" + ", ".join(name for _type, name in declared)
                + ");" + remaining + "}")
    if new_body == old_body:
        return None
    return (raw[:body.start_byte] + new_body.encode("utf-8")
            + raw[body.end_byte:]).decode("utf-8")









def repair_compiler_member(router, source: str, diagnostic: str, *,
                           filename: str, target_path: str, symbols: dict,
                           owner: str, api_evidence: dict, attempt: int,
                           prerequisite_api=(), state_access=(), behaviors=(),
                           runtime_state_bindings=(), source_platform_records="[]",
                           source_platform_side="COMMON",
                           owned_runtime_records="[]",
                           runtime_value_producer_plans=None,
                           source_data_receipts=(), source_storage_plans=None,
                           source_api_context=None, source_recovery=None,
                           source_sync_plans=None, typed_source_members=False,
                           original_requirement="") -> str:
    from .host_java_imports import host_add_verified_imports

    checked_constructor = _javac_constructor_repair(
        source, diagnostic, filename=filename)
    if checked_constructor is not None:
        return host_add_verified_imports(
            checked_constructor, symbols=symbols, owner=owner, target_path=target_path)

    raw, node, original, frame = _failing_member(
        source, diagnostic, filename=filename)
    if state_access:
        frame["host_state_access"] = list(state_access)
    focused_diagnostic = _first_compiler_error(
        diagnostic, filename=filename)
    def reauthor(member_messages, *, data_name, frame, purpose, require_effect=False, legacy_statement=False):
        if typed_source_members:
            from .host_typed_member_author import HostTypedMemberCompiler, parsed_member_inventory
            from .java_region_parser import _name
            declarations, headers = parsed_member_inventory(source)
            compiler = HostTypedMemberCompiler(
                symbols, outer_owner=owner, target_path=target_path,
                prerequisites=prerequisite_api, state_contracts=state_access,
                source_pages=(source_api_context or {}).get("source_pages", {}),
                authoring_contract=(source_api_context or {}).get("authoring_contract", {}))
            return compiler.author(router, member_messages, data_name=data_name,
                frame=frame, owner=_name(node.parent.parent, raw), purpose=purpose,
                declarations=declarations, class_headers=headers,
                require_effect=require_effect, rejected_source=original)
        if legacy_statement:
            from .host_java_statement_author import author_java_callback_statements
            return author_java_callback_statements(router, member_messages, data_name=data_name,
                frame=frame, require_effect=require_effect)
        return router.generate_java_source("coder", member_messages, data_name=data_name, source_frame=frame)

    from .host_callback_repair import repair_callback_body
    callback_repair = repair_callback_body(
        router, raw=raw, node=node, original=original, frame=frame,
        diagnostic=focused_diagnostic, target_path=target_path, symbols=symbols,
        behaviors=behaviors, api_evidence=api_evidence,
        prerequisite_api=prerequisite_api, attempt=attempt,
        neighbor_signatures=_host_declared_neighbor_signatures(
            source, selected_name=original.split("{", 1)[0].strip()),
        runtime_state_bindings=runtime_state_bindings,
        source_platform_records=source_platform_records,
        owned_runtime_records=owned_runtime_records,
        runtime_value_producer_plans=runtime_value_producer_plans,
        typed_source_members=typed_source_members, outer_owner=owner,
        source_api_context=source_api_context,
    )
    if callback_repair is not None:
        updated = (raw[:node.start_byte] + callback_repair.encode("utf-8")
                   + raw[node.end_byte:]).decode("utf-8")
        return host_add_verified_imports(
            updated, symbols=symbols, owner=owner, target_path=target_path)
    # The source-platform worksheet's linkSourceRecord methods have immutable
    # identities and a specific source-owner record. Never regenerate one as
    # an unscoped Java body: that can remove the registry/data connection while
    # compiling successfully.
    from .java_region_parser import _text
    member_name = _text(raw, node.child_by_field_name("name"))
    for entry in (source_storage_plans or {}).values():
        plan = entry["plan"]
        if member_name not in {plan["method"], plan["reader"]}:
            continue
        from .source_storage_evidence import storage_plan_writes
        from .source_producer_abi import reader_expression
        from .java_region_parser import class_body_token_identity, _name
        if node.parent is None or node.parent.parent is None or (
                _name(node.parent.parent, raw) != entry["owner"]):
            raise ValueError("SOURCE_STORAGE_REPAIR_OWNER_DRIFT")
        writes = (["return " + reader_expression(plan) + ";"] if member_name == plan["reader"]
                  else storage_plan_writes(plan))
        if writes is None:
            break  # Native source body retains its independently checked repair route.
        restored = frame["prefix"] + "\n".join(writes) + frame["suffix"]
        if class_body_token_identity(restored) == class_body_token_identity(original):
            raise ValueError("SOURCE_STORAGE_BACKEND_COMPILER_ERROR: " + member_name)
        updated = (raw[:node.start_byte] + restored.encode("utf-8")
                   + raw[node.end_byte:]).decode("utf-8")
        return host_add_verified_imports(
            updated, symbols=symbols, owner=owner, target_path=target_path)
    if member_name.startswith("produceSourcePart"):
        from .source_platform_member_units import source_platform_units, inspected_source_record_apis
        from .source_owned_producers import source_producer_method, source_producer_owner
        from .java_region_parser import _name
        from .host_java_statement_author import author_java_callback_statements
        from .source_producer_abi import verify_required_source_reads
        units = source_platform_units(source_platform_records, side=source_platform_side)
        matched = [unit for unit in units
                   if source_producer_method(unit["source_platform_atomic"]) == member_name]
        if len(matched) != 1:
            raise ValueError("SOURCE_PLATFORM_REPAIR_RECORD_REQUIRED: " + member_name)
        selected = matched[0]
        atom = selected["source_platform_atomic"]
        expected_owner = source_producer_owner(
            selected["source_platform_record_ref"], selected["source_platform_record"])
        if node.parent is None or node.parent.parent is None or (
                _name(node.parent.parent, raw) != expected_owner):
            raise ValueError("SOURCE_STORAGE_REPAIR_OWNER_DRIFT")
        frame["host_single_source_record"] = atom["atomic_ref"]
        frame["host_source_producer_owner"] = expected_owner
        frame["host_verified_prerequisite_api"] = list(prerequisite_api)
        frame["host_source_record_payload"] = dict(selected["source_platform_record"])
        from .source_platform_member_units import source_sync_read_contracts, structured_source_sync
        if structured_source_sync(selected["source_platform_record"], selected["source_platform_record_ref"]) is not None:
            # This registration is rendered from a verified event ABI, not
            # an editable body. A compiler failure requires rebinding the
            # upstream event contract instead of inventing a new operation.
            raise ValueError("SOURCE_SYNC_REGISTRATION_BACKEND_COMPILER_ERROR: " + member_name)
        scoped_reads = source_sync_read_contracts(
            selected["source_platform_record"], selected["source_platform_record_ref"],
            frame.get("host_state_access") or ())
        if scoped_reads is not None:
            frame["host_state_access"] = scoped_reads
        frame["host_source_atomic_contract"] = dict(atom)
        from .generation_source_recovery import source_recovery_for_atom, SourceDependencyFailure
        previous_failure = source_recovery_for_atom(source_recovery, atom["atomic_ref"])
        if previous_failure is not None:
            frame["host_previous_source_failure"] = previous_failure
        # Rebuild the original atom-specific API evidence against the current
        # classpath, not the broad feature search or a family-only subset.
        from .construction_file_author import source_atom_api_catalogue
        scoped_atom = {**atom, "record": selected["source_platform_record"],
                       "method": member_name}
        atom_evidence = source_atom_api_catalogue(
            source_api_context or {"symbols": symbols, "source_pages": {}},
            router, [scoped_atom], target_path=target_path, owner=owner,
        ).get(atom["atomic_ref"])
        if atom_evidence is None:
            native = inspected_source_record_apis(selected["source_platform_record"], symbols,
                                                 record_ref=selected["source_platform_record_ref"])
            atom_evidence = {**api_evidence,
                             "target_api": [*native, *api_evidence.get("target_api", ())]}
        frame["host_inspected_source_api"] = atom_evidence.get(
            "native_validation_api", atom_evidence.get("target_api", ()))
        from .source_owned_producers import source_owner_member_api, source_owner_auxiliary_sources
        frame["host_completed_owner_auxiliaries"] = source_owner_auxiliary_sources(raw, node.parent.parent)
        members = source_owner_member_api(raw, node.parent.parent)
        required = []
        atoms_by_ref = {unit["source_platform_atomic"]["atomic_ref"]: unit for unit in units}
        for entry in (source_storage_plans or {}).values():
            plan = entry["plan"]
            if plan["method"] == member_name:
                frame["host_source_storage"] = plan
                members.append({"owner": expected_owner, "kind": "field",
                                "name": plan["field"],
                                "signature": "private static final " + plan["java_type"] + " " + plan["field"]})
            if plan.get("consumer_atomic_ref") == atom["atomic_ref"]:
                producer = atoms_by_ref.get(plan["atomic_ref"])
                if producer is None:
                    raise ValueError("SOURCE_STORAGE_REPAIR_RECORD_MISSING")
                producer_atom = producer["source_platform_atomic"]
                reader = {"owner": entry["owner"], "kind": "method",
                          "name": plan["reader"], "field": plan["field"],
                          "atomic_ref": plan["atomic_ref"],
                          "source_definition": producer_atom["responsibility"],
                          "requirement_id": producer["source_platform_record"].get("source_requirement_id"),
                          "java_type": plan["java_type"],
                          "consumer_atomic_ref": atom["atomic_ref"],
                          "signature": "public static " + plan["java_type"] + " " + plan["reader"] + "()"}
                members.append(reader)
                required.append(reader)
        frame["host_source_readers"] = required
        frame["host_required_source_readers"] = required
        scoped = [{"role": "user", "content": json.dumps({
            "target_path": target_path, "response_source_frame": frame,
            "requirement": atom["responsibility"],
            "source_platform_record": selected["source_platform_record"],
            "source_platform_record_ref": atom["atomic_ref"],
            "source_platform_atomic": atom,
            "source_platform_producer_owner": expected_owner,
            "host_signature": original.split("{", 1)[0].strip(),
            "declared_member_api": members,
            "javac_diagnostic": focused_diagnostic,
            "previous_implementation": original,
            "inspected_target_api": atom_evidence,
            "materialized_prerequisite_api": list(prerequisite_api),
        }, ensure_ascii=False, default=str)}]
        revised = reauthor(scoped, data_name=f"repair_source_producer_{attempt}_{member_name}",
            frame=frame, purpose=atom["responsibility"], require_effect=True, legacy_statement=True)
        from .java_region_parser import class_body_token_identity
        if class_body_token_identity(revised) == class_body_token_identity(original):
            raise SourceDependencyFailure("SOURCE_MEMBER_RECOVERY_NO_PROGRESS",
                                          atomic_ref=atom["atomic_ref"],
                                          detail=focused_diagnostic)
        prefix, suffix = frame["prefix"], frame["suffix"]
        if not revised.startswith(prefix) or not revised.endswith(suffix):
            raise ValueError("JAVA_MEMBER_TRANSACTION_SOURCE_FRAME_INVALID")
        verify_required_source_reads(revised[len(prefix):len(revised)-len(suffix)] if suffix
                                     else revised[len(prefix):], frame)
        updated = (raw[:node.start_byte] + revised.encode("utf-8")
                   + raw[node.end_byte:]).decode("utf-8")
        return host_add_verified_imports(
            updated, symbols=symbols, owner=owner, target_path=target_path)
    # New private static source helpers remain bound to the same original
    # source record during javac repair. Do not expose other source owners or
    # broaden state permissions just because the helper is not an atom.
    from .source_owned_producers import source_owner_member_api, source_producer_owner
    from .java_region_parser import _name, _modifiers
    nested = node.parent.parent if node.parent is not None else None
    if nested is not None and nested.type == "class_declaration" and _name(nested, raw).startswith("MmmSourceProducer"):
        from .source_platform_member_units import source_platform_units, source_sync_read_contracts
        units = source_platform_units(source_platform_records, side=source_platform_side)
        matched = [u for u in units if source_producer_owner(
            u["source_platform_record_ref"], u["source_platform_record"]) == _name(nested, raw)]
        if not matched or not {"private", "static"} <= _modifiers(node, raw):
            raise ValueError("SOURCE_OWNER_AUXILIARY_REPAIR_UNBOUND: " + member_name)
        selected = matched[0]
        record, reference = selected["source_platform_record"], selected["source_platform_record_ref"]
        frame["host_single_source_record"] = reference
        frame["host_source_record_payload"] = dict(record)
        frame["host_source_producer_owner"] = _name(nested, raw)
        frame["host_source_auxiliary"] = True
        frame["host_verified_prerequisite_api"] = list(prerequisite_api)
        scoped_reads = source_sync_read_contracts(record, reference, frame.get("host_state_access") or ())
        if scoped_reads is not None:
            frame["host_state_access"] = scoped_reads
        from .construction_file_author import source_atom_api_catalogue
        from .construction_source_repair import validate_generated_java_source
        from .construction_java_context import scoped_java_member_messages
        scoped_atoms = [{**u["source_platform_atomic"], "record": record,
                         "method": member_name} for u in matched]
        catalogue = source_atom_api_catalogue(
            source_api_context or {"symbols": symbols, "source_pages": {}},
            router, scoped_atoms, target_path=target_path, owner=owner)
        inspected = {"target_api": [row for evidence in catalogue.values()
                                     for row in evidence.get("target_api", ())],
                     "class_members": [row for evidence in catalogue.values()
                                       for row in evidence.get("class_members", ())]}
        frame["host_inspected_source_api"] = [row for evidence in catalogue.values()
                                              for row in evidence.get("native_validation_api", ())]
        members = source_owner_member_api(raw, nested)
        from .source_sync_callback import sync_callback_name
        sync_atoms = [atom for atom in scoped_atoms if sync_callback_name(atom) == member_name]
        if sync_atoms:
            if len(sync_atoms) != 1:
                raise ValueError("SOURCE_SYNC_CALLBACK_REPAIR_AMBIGUOUS")
            ref = sync_atoms[0]["atomic_ref"]
            required = []
            atoms_by_ref = {u["source_platform_atomic"]["atomic_ref"]: u for u in units}
            for entry in (source_storage_plans or {}).values():
                plan = entry["plan"]
                if plan.get("consumer_atomic_ref") != ref:
                    continue
                original_unit = atoms_by_ref.get(plan["atomic_ref"])
                if original_unit is None:
                    raise ValueError("SOURCE_STORAGE_REPAIR_RECORD_MISSING")
                reader = {"owner": entry["owner"], "kind": "method",
                          "name": plan["reader"], "field": plan["field"],
                          "atomic_ref": plan["atomic_ref"],
                          "java_type": plan["java_type"],
                          "source_definition": original_unit["source_platform_atomic"]["responsibility"],
                          "requirement_id": original_unit["source_platform_record"].get("source_requirement_id"),
                          "consumer_atomic_ref": ref,
                          "signature": "public static " + plan["java_type"] + " " + plan["reader"] + "()"}
                members.append(reader)
                required.append(reader)
            frame["host_source_readers"] = required
            frame["host_required_source_readers"] = required
            frame["host_source_sync_callback"] = True
            sync_plan = (source_sync_plans or {}).get(ref)
            if sync_plan is not None:
                if sync_plan.get("ui_runtime_provider"):
                    raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_REAUTHOR_REQUIRED: " + ref)
                frame["host_state_access"] = sync_plan["state_reads"]
                frame["host_sync_state_names"] = sync_plan["work"]["state_names"]
                from .source_sync_callback import install_sync_value_frame
                sync_value_locals = install_sync_value_frame(frame, sync_plan["value_sources"])
        scoped = scoped_java_member_messages([{"role": "user", "content": json.dumps({
            "target_path": target_path, "response_source_frame": frame,
            "source_platform_record": record, "source_platform_record_ref": reference,
            "member_role": "source_owned_auxiliary",
            "source_platform_producer_owner": frame["host_source_producer_owner"],
            "host_signature": original.split("{", 1)[0].strip(),
            "declared_member_api": members,
            "source_operation_work": {
                **(sync_plan["work"] if sync_atoms and sync_plan is not None else {}),
                "value_producers": sync_value_locals if frame.get("host_sync_value_prelude") else []},
            "javac_diagnostic": focused_diagnostic, "previous_implementation": original,
            "inspected_target_api": inspected, "materialized_prerequisite_api": list(prerequisite_api),
        }, ensure_ascii=False, default=str)}], frame)
        revised = reauthor(scoped, data_name=f"repair_source_auxiliary_{attempt}_{member_name}",
            frame=frame, purpose=json.dumps(record, ensure_ascii=False, default=str),
            require_effect=bool(sync_atoms))
        revised = validate_generated_java_source(revised, frame, frame["prefix"], frame["suffix"])
        from .source_sync_callback import sync_callback_name, validate_sync_callback_body
        if any(sync_callback_name(atom) == member_name for atom in scoped_atoms):
            prefix, suffix = frame["prefix"], frame["suffix"]
            validate_sync_callback_body(revised[len(prefix):len(revised)-len(suffix)], frame)
        if revised == original:
            raise ValueError("SOURCE_OWNER_AUXILIARY_REPAIR_NO_PROGRESS: " + member_name)
        updated = (raw[:node.start_byte] + revised.encode("utf-8") +
                   raw[node.end_byte:]).decode("utf-8")
        return host_add_verified_imports(updated, symbols=symbols, owner=owner, target_path=target_path)
    if member_name.startswith("linkSourceRecord"):
        return_type = node.child_by_field_name("type")
        if return_type is not None and _text(raw, return_type) != "void":
            raise ValueError("SOURCE_RUNTIME_REUSE_HOST_OWNED_COMPILER_ERROR: " + member_name)
        from .source_platform_member_units import source_platform_units
        from .host_java_statement_author import author_java_callback_statements

        units = source_platform_units(
            source_platform_records, side=source_platform_side)
        selected = next((unit for unit in units
                         if unit["name"] == member_name), None)
        if selected is None:
            raise ValueError(
                "SOURCE_PLATFORM_REPAIR_RECORD_REQUIRED: " + member_name)
        from .source_platform_data_compiler import source_data_candidate, materialize_source_data
        from .java_region_parser import class_body_token_identity
        matched = [
            receipt for receipt in source_data_receipts
            if isinstance(receipt, dict)
            and receipt.get("source_record_ref") == selected["source_platform_record_ref"]
        ]
        if source_data_candidate(selected):
            # Only the approved source record owns the data; a stale or
            # forged checkpoint receipt cannot replace it during repair.
            canonical = materialize_source_data(None, selected, original_requirement="")
            if matched and matched != [canonical]:
                raise ValueError("SOURCE_DATA_REPAIR_RECEIPT_INVALID")
            restored = frame["prefix"] + canonical["statement"] + frame["suffix"]
            if class_body_token_identity(restored) == class_body_token_identity(original):
                raise ValueError(
                    "SOURCE_DATA_BACKEND_COMPILER_ERROR: host-generated "
                    "producer failed javac; do not regenerate it as free-form Java")
            updated = (raw[:node.start_byte] + restored.encode("utf-8")
                       + raw[node.end_byte:]).decode("utf-8")
            return host_add_verified_imports(
                updated, symbols=symbols, owner=owner, target_path=target_path)
        if matched:
            raise ValueError("SOURCE_DATA_REPAIR_RECEIPT_INVALID")
        # If the actual nested producer exists, the link is host-owned and
        # must call that exact method. It must never turn into model Java.
        from .source_owned_producers import source_producer_owner, source_producer_method
        from .java_region_parser import _name
        expected_owner = source_producer_owner(
            selected["source_platform_record_ref"], selected["source_platform_record"])
        expected_method = source_producer_method(selected["source_platform_atomic"])
        outer = node.parent
        nested = [n for n in outer.named_children if n.type == "class_declaration"
                  and _name(n, raw) == expected_owner] if outer is not None else []
        if nested:
            if len(nested) != 1:
                raise ValueError("SOURCE_PLATFORM_PRODUCER_OWNER_DUPLICATED")
            restored = frame["prefix"] + expected_owner + "." + expected_method + "();" + frame["suffix"]
            if class_body_token_identity(restored) == class_body_token_identity(original):
                raise ValueError("SOURCE_PLATFORM_LINK_BACKEND_COMPILER_ERROR: " + member_name)
            updated = (raw[:node.start_byte] + restored.encode("utf-8")
                       + raw[node.end_byte:]).decode("utf-8")
            return host_add_verified_imports(
                updated, symbols=symbols, owner=owner, target_path=target_path)
        # The first-pass author knows this helper is one exact source record;
        # compiler repair must preserve that identity and its verified owner
        # declarations rather than downgrading it to an arbitrary Java method.
        frame["host_single_source_record"] = selected["source_platform_record_ref"]
        frame["host_verified_prerequisite_api"] = list(prerequisite_api)
        scoped = [{"role": "user", "content": json.dumps({
            "target_path": target_path, "response_source_frame": frame,
            "current_unit_purpose": selected["purpose"],
            "source_platform_record": selected["source_platform_record"],
            "source_platform_record_ref": selected["source_platform_record_ref"],
            "javac_diagnostic": focused_diagnostic,
            "previous_implementation": original,
            "inspected_target_api": api_evidence,
            "materialized_prerequisite_api": list(prerequisite_api),
            "host_declared_neighbor_signatures": _host_declared_neighbor_signatures(
                source, selected_name=original.split("{", 1)[0].strip()),
        }, ensure_ascii=False, default=str)}]
        revised = reauthor(scoped, data_name=f"repair_platform_record_{attempt}_{member_name}",
            frame=frame, purpose=selected["purpose"], require_effect=True, legacy_statement=True)
        if revised == original:
            raise ValueError("SOURCE_PLATFORM_REPAIR_NO_PROGRESS")
        updated = (raw[:node.start_byte] + revised.encode("utf-8")
                   + raw[node.end_byte:]).decode("utf-8")
        return host_add_verified_imports(
            updated, symbols=symbols, owner=owner, target_path=target_path)
    messages = [{
        "role": "system",
        "content": (
            "Repair only the requested Java method or constructor body. Return "
            "JSON with one implementation string. The host preserves "
            "its exact signature and every assigned behavior. The host owns "
            "imports, class identity and other methods. Use only real APIs "
            "from the inspected target; no package statements, imports, "
            "placeholder bodies or new declarations. Every replacement must "
            "address the displayed compiler error: inaccessible fields must "
            "not be read or written directly, and assignments to the same "
            "expression do not repair an inaccessible field. Do not try to "
            "repair unrelated compiler errors in this member."
        ),
    }, {
        "role": "user",
        "content": json.dumps({
            "target_path": target_path, "javac_diagnostic": focused_diagnostic,
            "current_member": original, "response_source_frame": frame,
            "host_declared_neighbor_signatures": _host_declared_neighbor_signatures(
                source, selected_name=original.split("{", 1)[0].strip()),
            "inspected_api": api_evidence,
            "materialized_prerequisite_api": list(prerequisite_api),
            "host_state_access": list(state_access),
        }, ensure_ascii=False, default=str),
    }]
    fingerprint = hashlib.sha256(
        (original + diagnostic).encode("utf-8")).hexdigest()[:16]
    revised = reauthor(messages, data_name=f"repair_compiler_member_{attempt}_{fingerprint}",
        frame=frame, purpose=original_requirement or "Preserve the member contract and address the compiler diagnostic")
    if revised == original and not typed_source_members:
        # The decoder just repeated the invalid member byte-for-byte. A
        # second identical request cannot make compiler progress. Issue one
        # DIFFERENT focused request with the exact javac error and immutable
        # signature; fail closed if it still emits the same member.
        focused = {
            "javac_diagnostic": focused_diagnostic,
            "rejected_member": original,
            "immutable_source_frame": frame,
            "host_declared_neighbor_signatures": _host_declared_neighbor_signatures(
                source, selected_name=original.split("{", 1)[0].strip()),
            "selected_inspected_api": api_evidence.get("target_api", ()),
            "materialized_prerequisite_api": list(prerequisite_api),
            "host_state_access": list(state_access),
            "correction_obligation": (
                "The first correction returned the ORIGINAL member without "
                "addressing the javac diagnostic. Replace the actual invalid "
                "expression or call; preserve the complete requested effects. "
                "Return only one implementation body using exact verified "
                "APIs, not a different declaration or a TODO."
            ),
        }
        revised = router.generate_java_source(
            "coder", [
                {"role": "system", "content": (
                    "Repair exactly the failing Java member using the concrete "
                    "compiler diagnostic. The previous attempt made NO change. "
                    "Do not repeat that unchanged implementation. The host "
                    "owns the class and signature; all outputs must still pass "
                    "the actual javac compiler.")},
                {"role": "user", "content": json.dumps(
                    focused, ensure_ascii=False, default=str)},
            ], data_name=f"repair_compiler_member_no_progress_{attempt}_{fingerprint}",
            source_frame=frame,
        )
        if revised == original:
            raise ValueError("JAVA_HOST_REPAIR_NO_MEMBER_PROGRESS")
    updated = (raw[:node.start_byte] + revised.encode("utf-8") +
               raw[node.end_byte:]).decode("utf-8")
    # The host reconstructs imports after a member edit; never delegate that
    # responsibility to the decoder or keep obsolete imports indefinitely.
    updated = re.sub(
        r"(?m)^import\s+(?:static\s+)?[\w.$*]+\s*;\s*\n",
        "", updated,
    )
    return host_add_verified_imports(
        updated, symbols=symbols, owner=owner, target_path=target_path)
