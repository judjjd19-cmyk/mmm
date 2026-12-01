"""Transactional Java declaration authoring.

An individual member signature is an indivisible ABI. Neither free-form Java
types nor a valid JSON fragment are proof of a declared/accessible type.
Source-owned auxiliary declarations are admitted against the actual owner,
the inspected target and already materialized prerequisites before any body
or downstream consumer is authored. Rejected candidates are never journaled.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json
import re

from .first_pass_java_declarations import (
    IDENTIFIER, declaration_header, metadata_schema, validate_declaration_metadata,
    canonicalize_field_type_metadata,
)
from .fixed_template_generation import _validate_native_arguments
from .structured_output import StructuredOutputValidationError
from .construction_journal import JournaledConstructionRouter

_TOKEN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)*")
_PRIMITIVES = {"boolean", "byte", "short", "int", "long", "char", "float", "double", "void"}
_RESERVED = ("__mmmSourceSlot", "__mmmSyncSeen", "readSourcePart", "produceSourcePart", "syncSourcePart")


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _call(router, prompt, name, schema):
    from .model_output_atomicity_contract import assert_atomic_model_schema
    assert_atomic_model_schema(schema, surface=name)
    raw = router.generate_structured_data("coder", prompt, data_name=name, parameters=schema)
    if not isinstance(raw, Mapping):
        raise ValueError("JAVA_DECLARATION_RESPONSE_NOT_OBJECT")
    return dict(_validate_native_arguments(raw, schema))


def _checked_attempts(router, prompt, name, schema, validate, author):
    """Use one bounded correction transaction, not independent failed slots."""
    diagnostic = None
    rejected = set()
    for attempt in range(3):
        messages = list(prompt)
        if diagnostic is not None:
            messages.append({"role": "user", "content": json.dumps(
                {"metadata_correction": diagnostic}, ensure_ascii=False)})
        raw = None
        try:
            raw = author(router, messages, name if not attempt else name + "_correction_" + str(attempt), schema)
            accepted = validate(raw)
        except (ValueError, StructuredOutputValidationError) as exc:
            key = json.dumps(raw, sort_keys=True, default=str) if raw is not None else getattr(exc, "output", str(exc))
            diagnostic = {"error": str(exc), "rejected_declaration": raw,
                          "instruction": "Replace the invalid complete declaration. Preserve the original owner, work and admitted signatures."}
            if key in rejected or attempt == 2:
                raise ValueError("JAVA_DECLARATION_TRANSACTION_UNRESOLVED: " + name + ": " + str(exc)) from exc
            rejected.add(key)
            continue
        return raw, accepted
    raise AssertionError("unreachable declaration transaction")


def _transaction(router, prompt, name, schema, validate, infer):
    if isinstance(router, JournaledConstructionRouter):
        return router.generate_validated_structured_data(
            "coder", prompt, data_name=name, parameters=schema, validate=validate, infer=infer)
    return infer(router)[1]


def author_checked_metadata(router, messages, *, kind, member_name, owner,
                            name, schema, page_structure, author):
    """Use the existing general declaration protocol, but commit it atomically.

    Nested plans can still use independent bounded pages. A page is NOT a
    declaration receipt: only the assembled and parser-checked metadata is
    published. Corrections receive the entire invalid declaration.
    """
    def validate(raw):
        raw = dict(_validate_native_arguments(raw, schema))
        result = canonicalize_field_type_metadata(kind, member_name, raw)
        validate_declaration_metadata(kind, member_name, result, owner=owner)
        return result

    def infer(base):
        return _checked_attempts(base, messages, name, schema, validate,
            lambda raw_router, prompt, action, contract: author(
                raw_router, prompt, name=action, schema=contract, page_structure=page_structure))

    return _transaction(router, messages, name + "_validated_metadata", schema, validate, infer)


class DeclarationTypeInventory:
    """Resolve types from installed bytecode and real materialized source ABI."""

    def __init__(self, symbols, *, target_path, owner, prerequisites=(), local_types=(),
                 state_owners=()):
        from .construction_file_api_evidence import FileAPIEvidence
        from .construction_type_contracts import canonical_type_name
        from .construction_java_context import _source_producer_prerequisites
        self.api = FileAPIEvidence(symbols, target_path=target_path, owner=owner)
        self.owner = owner
        self.prerequisites = []
        self.source_types = set()
        self.local_types = set(local_types)
        for row in prerequisites:
            if not isinstance(row, Mapping):
                continue
            # read_prerequisite_apis has already parsed materialized source,
            # not a list of model-proposed class names.
            types = []
            for type_ in row.get("types", ()):
                if not isinstance(type_, Mapping) or not type_.get("owner"):
                    continue
                path = str(row.get("path", ""))
                if path.startswith("src/client/") and not target_path.startswith("src/client/"):
                    continue
                if type_.get("publicly_accessible") is False:
                    package = str(type_["owner"]).rpartition(".")[0]
                    if package != owner.rpartition(".")[0]:
                        continue
                self.source_types.add(canonical_type_name(type_["owner"]))
                types.append({key: type_[key] for key in (
                    "owner", "declaration", "members", "empty_void_methods",
                    "registered_fields", "identifier_fields", "verified_dispatch_ids",
                ) if key in type_})
            if types:
                self.prerequisites.append({"path": row.get("path", ""), "types": types})
        self.prerequisites = _source_producer_prerequisites(self.prerequisites, set(state_owners))
        self.simple_sources = {}
        for name in self.source_types:
            self.simple_sources.setdefault(name.rsplit(".", 1)[-1], set()).add(name)

    def resolve(self, name, variables=()):
        from .construction_type_contracts import canonical_type_name
        name = canonical_type_name(name)
        if name in _PRIMITIVES or name in variables or name in self.local_types:
            return name
        if name in self.source_types or (name in self.api.classes and self.api._accessible(name)):
            return name
        if "." in name:
            raise ValueError("JAVA_DECLARATION_TYPE_UNINSPECTED: " + name)
        local = self.owner.rpartition(".")[0] + "." + name
        if local in self.source_types or (local in self.api.classes and self.api._accessible(local)):
            return local
        implicit = "java.lang." + name
        if implicit in self.api.classes and self.api._accessible(implicit):
            return implicit
        choices = set(self.simple_sources.get(name, ())) | {
            candidate for candidate in self.api.simple.get(name, ())
            if self.api._accessible(candidate)}
        if len(choices) != 1:
            raise ValueError("JAVA_DECLARATION_TYPE_UNRESOLVED: " + name + " (" + ", ".join(sorted(choices)[:12]) + ")")
        return next(iter(choices))

    def _type(self, value, variables=(), *, allow_void=False):
        if not isinstance(value, str) or not value.strip() or any(c in value for c in "\n\r;={}()@"):
            raise ValueError("JAVA_DECLARATION_TYPE_SYNTAX: " + str(value))
        tokens = _TOKEN.findall(value)
        if not tokens or "var" in tokens:
            raise ValueError("JAVA_DECLARATION_TYPE_SYNTAX: " + value)
        if "void" in tokens and not (allow_void and value.strip() == "void"):
            raise ValueError("JAVA_DECLARATION_VOID_VALUE_TYPE")
        for token in tokens:
            if token not in {"extends", "super"}:
                self.resolve(token, variables)

    def verify_member(self, kind, row, *, owner):
        from .java_region_parser import _parse, _text
        name = row["name"]
        validate_declaration_metadata(kind, name, row, owner=owner)
        if kind == "field":
            self._type(row["type"])
            return
        params = row["parameters"]
        if len({p["name"] for p in params}) != len(params):
            raise ValueError("JAVA_DECLARATION_PARAMETER_DUPLICATE")
        generic = row["type_parameters"].strip()
        variables = []
        if generic:
            raw, root = _parse("class MmmGenericMetadata { <" + generic + "> void f() {} }")
            method = root.named_children[0].child_by_field_name("body").named_children[0]
            type_parameters = next((n for n in method.named_children if n.type == "type_parameters"), None)
            if type_parameters is None:
                raise ValueError("JAVA_DECLARATION_GENERIC_SYNTAX")
            for child in type_parameters.named_children:
                if child.type != "type_parameter":
                    continue
                type_name = next((n for n in child.named_children if n.type == "type_identifier"), None)
                if type_name is None:
                    raise ValueError("JAVA_DECLARATION_GENERIC_SYNTAX")
                variables.append(_text(raw, type_name))
            if len(variables) != len(set(variables)):
                raise ValueError("JAVA_DECLARATION_GENERIC_DUPLICATE")
            # Every generic bound must resolve. A bare, unused invented formal
            # conveys no needed helper ABI and must not be silently accepted.
            for token in _TOKEN.findall(generic):
                if token not in {"extends", "super"}:
                    self.resolve(token, variables)
        self._type(row["return_type"], variables, allow_void=True)
        for param in params:
            self._type(param["type"], variables)
        for type_ in row["throws"]:
            self._type(type_, variables)
        used = set(_TOKEN.findall(" ".join([row["return_type"], *(p["type"] for p in params), *row["throws"]])))
        if set(variables) - used:
            raise ValueError("JAVA_DECLARATION_GENERIC_UNUSED: " + ", ".join(sorted(set(variables) - used)))


def _aux_schema(kind):
    # Private static helpers do not override a public API. The host fixes
    # modifiers and annotations; no separate decoder call can invent imports,
    # override annotations or a declaration wrapper.
    props = metadata_schema(kind, "Member")["properties"]
    props = {"name": deepcopy(IDENTIFIER), **props}
    props.pop("visibility")
    props.pop("static")
    props.pop("annotations", None)
    return _object(props)


def _fixed(kind, raw):
    return {**raw, "visibility": "private", "static": True,
            **({"annotations": []} if kind == "method" else {})}


def _signature_view(parts):
    return [{"kind": kind, "name": row["name"],
             "signature": declaration_header(kind, row["name"], row)}
            for kind, key in (("field", "fields"), ("method", "methods"))
            for row in parts[key]]


def source_atoms_needing_authoring(atoms, base, dependency_graph):
    """Plan helpers for every model-authored body, not compiled storage writes."""
    storage = {method["host_storage_write"]["atomic_ref"]: method["host_storage_write"]
               for method in base.get("methods", ()) if method.get("host_storage_write")}
    result = []
    for atom in atoms:
        ref = atom["atomic_ref"]
        output = storage.get(ref)
        if output is not None:
            if not any(output.get(key) for key in ("mixed_writes", "registered_writes")):
                result.append(atom)
        elif dependency_graph[ref]["mode"] == "authored_operation":
            result.append(atom)
    return result


def author_source_owner_declarations(router, unit, base, *, authored_atoms,
                                     atom_api_catalogue, inventory, data_name,
                                     state_plans=(), source_inputs=None,
                                     original_requirement="", recovery=None):
    """Plan an owner's fields and helpers together before authoring its bodies."""
    from .source_owned_producers import merge_source_owner_auxiliaries
    from .java_authoring_api import target_interfaces

    owner = unit["name"]
    field_schema, method_schema = (_aux_schema(k) for k in ("field", "method"))
    schema = _object({"fields": {"type": "array", "maxItems": 8, "items": field_schema},
                      "methods": {"type": "array", "maxItems": 8, "items": method_schema}})
    from .generation_source_recovery import source_recovery_for_atom
    work = []
    storage = {method["host_storage_write"]["atomic_ref"]: method["host_storage_write"]
               for method in base.get("methods", ()) if method.get("host_storage_write")}
    for atom in authored_atoms:
        evidence = atom_api_catalogue.get(atom["atomic_ref"], {})
        checked = target_interfaces(evidence)
        # Metadata needs selected callable signatures, not bodies or the full
        # class member catalogue. The real index remains authoritative below.
        item = {"atom": atom, "target_api": checked["target_api"],
                "typed_input_producers": checked["typed_input_producers"],
                "required_source_inputs": list((source_inputs or {}).get(atom["atomic_ref"], ()))}
        output = storage.get(atom["atomic_ref"])
        if output is not None:
            item["required_source_output"] = {
                key: output[key] for key in
                ("atomic_ref", "field", "reader", "kind", "java_type", "types", "consumer_atomic_ref")
                if key in output
            }
        if "source_operation_work" in evidence:
            item["source_operation_work"] = evidence["source_operation_work"]
        plan = dict(state_plans).get(atom["atomic_ref"])
        if plan:
            item["host_runtime_contract"] = {key: plan.get(key) for key in
                ("work", "callback_event", "bound_state_reads", "change_observation")}
        previous = source_recovery_for_atom(recovery, atom["atomic_ref"])
        if previous is not None:
            item["previous_source_failure"] = previous
        work.append(item)
    task = {"owner": owner, "source_work": work, "original_requirement": original_requirement,
            "fixed_members": _signature_view(base),
            "materialized_prerequisite_api": inventory.prerequisites}
    prompt = [{"role": "system", "content": (
        "Choose the additional private static Java fields and helper methods together as one owner layout. "
        "Host-fixed members already exist; do not repeat them. Use real inspected or materialized Java types, "
        "prefer qualified names, and keep each method return type and parameter list coherent. "
        "Use an empty type_parameters string for a non-generic method. The host owns modifiers, annotations, "
        "imports, registration and body generation. Plan persistent fields or typed readers when the owned "
        "work must keep data available after its initializer returns and no materialized owner supplies it. "
        "Do not mistake temporary local allocations or unrelated native registries for an owned data store. "
        "The fixed void producer signatures are entry points to your implementation, not storage or readers. "
        "For each value which must outlive a producer call, use existing owned storage where declared or "
        "declare the field that will store it. Include helpers only when the work needs their callable ABI. "
        "Return only the requested closed JSON declaration metadata.")},
        {"role": "user", "content": json.dumps(task, ensure_ascii=False, default=str)}]
    reserved = {row["name"] for key in ("fields", "methods") for row in base[key]}

    def check_member(kind, raw, occupied):
        row = _fixed(kind, raw)
        name = row["name"]
        if name in occupied or name.startswith(_RESERVED):
            raise ValueError("SOURCE_OWNER_DECLARATION_COLLISION: " + name)
        inventory.verify_member(kind, row, owner=owner)
        return row

    def validate(raw):
        raw = _validate_native_arguments(raw, schema)
        occupied = set(reserved)
        extra = {"fields": [], "methods": []}
        for kind, key in (("field", "fields"), ("method", "methods")):
            for candidate in raw[key]:
                row = check_member(kind, candidate, occupied)
                occupied.add(row["name"])
                extra[key].append(row)
        return merge_source_owner_auxiliaries(unit, base, extra)

    # Generate a semantic layout once, then complete each indivisible Java ABI.
    # An owner-sized schema multiplies the parameter and exception arrays by
    # the number of helpers, encouraging a small decoder to repeat long type
    # strings and regenerate unrelated declarations after one mistake.
    layout_item = _object({"name": deepcopy(IDENTIFIER),
                           "purpose": {"type": "string", "minLength": 1, "maxLength": 240}})
    layout_schema = _object({
        key: {"type": "array", "maxItems": 8, "items": layout_item}
        for key in ("fields", "methods")
    })
    actual_types = sorted(inventory.source_types | inventory.local_types)
    task["available_project_types"] = actual_types
    prompt[-1] = {"role": "user", "content": json.dumps(task, ensure_ascii=False, default=str)}

    def infer(raw_router):
        layout_prompt = [
            {"role": "system", "content": (
                "Design the private owner layout for the supplied work. Choose names and concrete "
                "responsibilities of necessary persistent fields and helper methods; no Java type "
                "strings or signatures yet. Use existing fixed storage and readers where available. "
                "A conceptual name in the requirement is not a declared Java class. Do not duplicate "
                "fixed members. Return empty lists only when no additional member is needed.")},
            prompt[-1],
        ]
        layout = _call(raw_router, layout_prompt, data_name + "_layout", layout_schema)
        occupied = set(reserved)
        raw = {"fields": [], "methods": []}
        extra = {"fields": [], "methods": []}
        for kind, key in (("field", "fields"), ("method", "methods")):
            for index, planned in enumerate(layout[key]):
                member_schema = deepcopy(field_schema if kind == "field" else method_schema)
                member_schema["properties"]["name"] = {"const": planned["name"]}
                member_task = {
                    **task, "owner_layout": layout, "selected_member": planned,
                    "member_kind": kind, "completed_auxiliary_signatures": _signature_view(extra),
                }
                member_prompt = [
                    {"role": "system", "content": (
                        "Complete exactly one Java member signature for the selected responsibility. "
                        "Use the fixed signatures, selected target API and actual project types. "
                        "Do not spell a conceptual manager, registry or domain type as a Java class "
                        "unless it is declared in that evidence. Prefer existing concrete value types "
                        "and standard Java collections when the work needs owned storage. "
                        "A generic type must be complete; use no type_parameters for a non-generic "
                        "method and no throws unless needed. Return metadata only, not implementation.")},
                    {"role": "user", "content": json.dumps(
                        member_task, ensure_ascii=False, default=str)},
                ]

                def accept(candidate):
                    return check_member(kind, candidate, occupied)

                candidate, row = _checked_attempts(
                    raw_router, member_prompt, data_name + "_" + kind + "_" + str(index),
                    member_schema, accept, _call)
                occupied.add(row["name"])
                raw[key].append(candidate)
                extra[key].append(row)
        # The existing journal still commits the entire owner atomically.
        # Individual rejected candidates never enter the source or journal.
        return raw, merge_source_owner_auxiliaries(unit, base, extra)

    try:
        return _transaction(router, prompt, data_name + "_member_layout_owner", schema, validate, infer)
    except Exception as exc:
        from .llama_finish_reason_contract import CONTEXT_PRESSURE, completion_boundary_error
        boundary = completion_boundary_error(exc)
        if boundary is None or boundary.kind != CONTEXT_PRESSURE or len(work) <= 1:
            raise
        # Split the original work units, not the required Java signature.
        # Each half receives the exact immutable source obligations and
        # declarations from the preceding half. Return nothing until both
        # halves have passed the ordinary declaration and owner validators.
        atoms = [item["atom"] for item in work]
        middle = len(atoms) // 2
        common = dict(atom_api_catalogue=atom_api_catalogue, inventory=inventory,
                      state_plans=state_plans, source_inputs=source_inputs,
                      original_requirement=original_requirement, recovery=recovery)
        left = author_source_owner_declarations(
            router, unit, base, authored_atoms=atoms[:middle],
            data_name=data_name + "_left", **common)
        return author_source_owner_declarations(
            router, unit, left, authored_atoms=atoms[middle:],
            data_name=data_name + "_right", **common)
