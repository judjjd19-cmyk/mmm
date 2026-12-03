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
import hashlib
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
    props["purpose"] = {"type": "string", "minLength": 1, "maxLength": 240}
    if kind == "field":
        props["initialization"] = {"type": "string", "enum": ["expression", "empty_mutable_collection"]}
    return _object(props)


def _aux_type_catalogue(inventory, work, base):
    """Build a small vocabulary of real types from this owner's actual APIs.

    Type names are chosen as opaque IDs. The decoder cannot put a Java
    declaration, an invented nested class, or a repeated generic in a type
    slot. The host composes ordinary collection/array types from those IDs.
    """
    standard = (
        "boolean", "byte", "short", "int", "long", "char", "float", "double",
        "java.lang.String", "java.lang.Object", "java.lang.Boolean",
        "java.lang.Byte", "java.lang.Short", "java.lang.Integer", "java.lang.Long",
        "java.lang.Character", "java.lang.Float", "java.lang.Double",
        "java.util.UUID", "java.util.List", "java.util.Set", "java.util.Map",
        "java.util.Collection", "java.util.ArrayList", "java.util.HashMap",
        "java.util.HashSet", "java.util.LinkedHashMap", "java.util.LinkedHashSet",
        "java.util.Optional", "java.util.function.Supplier", "java.lang.Exception",
        "java.lang.RuntimeException", "java.io.IOException",
    )
    found = set()
    def add(value):
        try:
            name = inventory.resolve(value)
        except ValueError:
            return
        if name != "void" and name not in {"extends", "super"}:
            found.add(name)
    for name in (*standard, *sorted(inventory.local_types)):
        add(name)
    # Use only selected signatures, not all 872K indexed symbols. The tokens
    # are resolved against the actual class/source inventory before admission.
    def visit(value):
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key == "bound_state_reads" and isinstance(item, Mapping):
                    visit(list(item.values()))
                elif key in {"owner", "type", "return_type", "parameters", "throws",
                           "generic_return_type", "generic_parameters", "java_type",
                           "types", "signature", "target_api", "typed_input_producers",
                           "required_source_output", "required_source_inputs",
                           "host_runtime_contract", "callback_event", "bound_state_reads",
                           "state_reads", "methods", "fields", "members", "declaration",
                           "verified_class", "class_members", "host_storage_plan", "host_storage_reader",
                           "host_storage_write", "host_source_sync_callback", "observation_read"}:
                    visit(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item)
        elif isinstance(value, str):
            for token in _TOKEN.findall(value):
                add(token)
            # A full concrete signature can contain nested generic arguments
            # (including wildcards) that are not expressible as one wrapper.
            # Retain complete actual parameter/value types from source/API
            # evidence, not arbitrary model-authored Java fragments.
            candidate = value.strip().replace("$", ".")
            if ("<" in candidate or candidate.endswith("[]")) and not any(
                    ch in candidate for ch in ("(", ")", ";", "{", "}", "=", "\n", "\r")):
                try:
                    inventory._type(candidate)
                    from .java_region_parser import _parse
                    _, tree = _parse("class MmmType { " + candidate + " value; }")
                except ValueError:
                    pass  # Not a standalone type; e.g. a complete member signature.
                else:
                    if not tree.has_error:
                        found.add(candidate)
    visit(work)
    visit(base)
    for prerequisite in inventory.prerequisites:
        for declaration in prerequisite.get("types", ()):
            # A registry owner is a namespace for static fields, not the
            # runtime type of those fields. Use its actual member signatures.
            visit(declaration.get("members", ()))
            if any(" static " not in (" " + member + " ") for member in declaration.get("members", ())):
                add(declaration["owner"])
    # work entries are mappings with a selected target API; visit their
    # actual signatures, including each already materialized prerequisite.
    for item in work:
        visit(item.get("target_api", ()))
        visit(item.get("typed_input_producers", ()))
    return {f"t{i}": name for i, name in enumerate(sorted(found))}


def _typed_aux_transport(kind, schema, catalogue, inventory):
    """Transport a structural type selection, render the original metadata ABI."""
    result = deepcopy(schema)
    ids = list(catalogue)
    reference_ids = [key for key in ids if catalogue[key] not in _PRIMITIVES]
    from .construction_type_contracts import inspected_subtype
    exception_ids = [
        key for key in reference_ids if catalogue[key] in inventory.api.classes
        and inspected_subtype(inventory.api.type_symbols, catalogue[key], "java.lang.Throwable")
    ]
    wrappers = {"direct": "", "array": "[]"}
    for name in ("List", "Set", "Collection", "ArrayList", "HashSet", "LinkedHashSet",
                 "Optional", "Map", "HashMap", "LinkedHashMap"):
        qualified = "java.util." + name
        if qualified in catalogue.values():
            wrappers[name] = qualified
    def shape(allow_void=False):
        variants = [_object({
            "container": {"type": "string", "enum": [name for name in wrappers if not name.endswith("Map")]},
            "value": {"type": "string", "enum": ids},
            "key": {"const": "none"},
        })]
        maps = [name for name in wrappers if name.endswith("Map")]
        if maps:
            variants.append(_object({
                "container": {"type": "string", "enum": maps},
                "value": {"type": "string", "enum": ids},
                "key": {"type": "string", "enum": ids},
            }))
        if allow_void:
            variants.append(_object({
                "container": {"const": "direct"}, "value": {"const": "void"},
                "key": {"const": "none"},
            }))
        return {"anyOf": variants} if len(variants) > 1 else variants[0]
    props = result["properties"]
    # The author supplies the purpose and ABI, never the Java identity of
    # a new member. The same host owns both fixed and auxiliary names.
    props.pop("name")
    result["required"].remove("name")
    if kind == "field":
        props["type"] = shape()
    else:
        props["return_type"] = shape(True)
        props["parameters"]["items"] = shape()
        props["parameters"]["maxItems"] = 8
        # Private implementation helpers use concrete, already known types.
        # Generic collection shapes are composed by the host instead.
        props["type_parameters"] = {"const": ""}
        props["throws"] = ({"type": "array", "maxItems": 8,
                            "items": {"type": "string", "enum": exception_ids}}
                           if exception_ids else {"type": "array", "maxItems": 0,
                                                  "items": {"type": "string"}})
    def render(choice):
        name = "void" if choice["value"] == "void" else catalogue[choice["value"]]
        container = choice["container"]
        if container == "direct":
            return name
        if container == "array":
            return name + "[]"
        # Java generic arguments cannot be primitives. Box them mechanically.
        boxed = dict(zip(("boolean","byte","short","int","long","char","float","double"),
                         ("Boolean","Byte","Short","Integer","Long","Character","Float","Double")))
        def box(typ):
            return "java.lang." + boxed[typ] if typ in boxed else typ
        value = box(name)
        if container.endswith("Map"):
            key = catalogue[choice["key"]]
            return wrappers[container] + "<" + box(key) + ", " + value + ">"
        return wrappers[container] + "<" + value + ">"
    def decode(raw):
        raw = deepcopy(raw)
        if kind == "field":
            raw["type"] = render(raw["type"])
        else:
            raw["return_type"] = render(raw["return_type"])
            raw["parameters"] = [{"type": render(choice), "name": "arg" + str(index)}
                                 for index, choice in enumerate(raw["parameters"])]
            raw["throws"] = [catalogue[key] for key in raw["throws"]]
        # Derive a stable descriptive name from the semantic purpose and
        # complete typed declaration. Identical requests share one member.
        stem = re.sub(r"[^a-zA-Z0-9]+", "_", raw["purpose"]).strip("_")[:32]
        digest = hashlib.sha256(json.dumps([kind, raw], sort_keys=True,
            ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:20]
        raw["name"] = "mmmAux_" + (stem or kind) + "_" + digest
        return raw
    return result, decode


def _fixed(kind, raw):
    return {**raw, "visibility": "private", "static": True,
            **({"annotations": []} if kind == "method" else {})}


def auxiliary_collection_initializer(parts):
    """Allocate mutable collection storage from the selected concrete ABI."""
    if parts.get("initialization") != "empty_mutable_collection":
        return None
    typ = parts.get("type", "").strip()
    base = typ.split("<", 1)[0].strip()
    implementation = {
        "java.util.Map": "java.util.LinkedHashMap",
        "java.util.List": "java.util.ArrayList",
        "java.util.Set": "java.util.LinkedHashSet",
        "java.util.Collection": "java.util.ArrayList",
        "java.util.ArrayList": "java.util.ArrayList",
        "java.util.HashMap": "java.util.HashMap",
        "java.util.LinkedHashMap": "java.util.LinkedHashMap",
        "java.util.HashSet": "java.util.HashSet",
        "java.util.LinkedHashSet": "java.util.LinkedHashSet",
    }.get(base)
    if implementation is None or not typ.endswith(">"):
        return None
    # Allocate storage only; its original producer body still supplies data.
    return "new " + implementation + "<>()"


def _signature_view(parts):
    return [{"kind": kind, "name": row["name"],
             "signature": declaration_header(kind, row["name"], row),
             **({"purpose": row["purpose"]} if row.get("purpose") else {})}
            for kind, key in (("field", "fields"), ("method", "methods"))
            for row in parts[key]]


def source_atoms_needing_authoring(atoms, base, dependency_graph):
    """Plan helpers for every model-authored body, not compiled storage writes."""
    storage = {method["host_storage_write"]["atomic_ref"]: method["host_storage_write"]
               for method in base.get("methods", ()) if method.get("host_storage_write")}
    result = []
    compiled_providers = {method["host_source_sync_callback"]["atom"]["atomic_ref"]
                          for method in base.get("methods", ())
                          if (method.get("host_source_sync_callback") or {}).get("ui_runtime_provider")}
    for atom in atoms:
        ref = atom["atomic_ref"]
        if ref in compiled_providers:
            continue  # Host compiles registration AND provider body.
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
                "class_members": [{"verified_class": row.get("verified_class"),
                                   "declaration": row.get("declaration", {}),
                                   "members": [{key: member[key] for key in (
                                       "return_type", "generic_return_type", "parameters",
                                       "generic_parameters", "throws") if key in member}
                                               for member in row.get("members", ())]}
                                  for row in checked["class_members"]],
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
            "fixed_members": _signature_view(base)}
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

    # Select complete typed signatures directly, not a speculative layout
    # followed by one model request per name. Existing fixed source ports
    # are the first implementation choice. Private helpers are optional.
    actual_types = sorted(inventory.source_types | inventory.local_types)
    catalogue = _aux_type_catalogue(inventory, work, base)
    # The full API stays in inventory for type resolution and body generation.
    # Layout decisions need the original obligation and known value ports,
    # not every method of every generated prerequisite class.
    compact_work = []
    for item in work:
        atom = item["atom"]
        compact = {key: item[key] for key in (
            "required_source_inputs", "required_source_output", "source_operation_work",
            "host_runtime_contract", "previous_source_failure") if key in item}
        compact["atom"] = {key: atom[key] for key in (
            "atomic_ref", "record_ref", "source_text", "responsibility", "record") if key in atom}
        compact["target_api"] = list({
            (row.get("owner"), row.get("kind"), row.get("name"), str(row.get("parameters"))): {
                key: row[key] for key in (
                    "owner", "kind", "name", "static", "return_type", "parameters",
                    "generic_return_type", "generic_parameters") if key in row}
            for row in item["target_api"]
        }.values())
        compact_work.append(compact)
    task["source_work"] = compact_work
    task["available_project_types"] = actual_types
    value_members = [{"owner": declaration["owner"],
                      "members": declaration.get("members", ())}
                     for page in inventory.prerequisites
                     for declaration in page.get("types", ())
                     if declaration.get("members")]
    task["materialized_value_members"] = value_members
    task["type_choices"] = catalogue
    prompt[-1] = {"role": "user", "content": json.dumps(task, ensure_ascii=False, default=str)}

    def infer(raw_router):
        occupied = set(reserved)
        raw = {"fields": [], "methods": []}
        extra = {"fields": [], "methods": []}
        for kind, key in (("field", "fields"), ("method", "methods")):
            member_schema, decode_type_metadata = _typed_aux_transport(
                kind, field_schema if kind == "field" else method_schema,
                catalogue, inventory)
            batch_schema = _object({key: {"type": "array", "maxItems": 8,
                                          "items": member_schema}})
            member_task = {
                **task, "member_kind": kind,
                "completed_auxiliary_signatures": _signature_view(extra),
            }
            guidance = (
                "Declare only additional persistent fields which must survive a producer call. "
                "Use existing fixed storage or an actual prerequisite field when it supplies the value. "
                "Do not declare temporary locals as fields. Select empty_mutable_collection only "
                "for a collection that a real producer will populate; otherwise expression. "
                if kind == "field" else
                "Declare only additional methods necessary for shared or separately callable work. "
                "Ordinary statements, loops, local variables and collection operations belong "
                "inside the existing fixed producer body, not new helpers. Do not create wrappers "
                "around an existing callable API or split one operation into redundant methods. "
            )
            member_prompt = [
                {"role": "system", "content": (
                    "Choose the complete typed signatures and precise responsibilities together. "
                     "The host assigns names from each purpose and signature. "
                     "Do not declare an already fixed member as new work. "
                    + guidance +
                    "Return an empty array when fixed members are sufficient. "
                    "Select actual type IDs from type_choices. A registry class is not the "
                    "type of the items it stores. For a simple value use direct with key none; "
                    "for a collection choose the container, value and (for a map) key. "
                    "Parameters are types in argument order; the host supplies names. "
                    "Use no type parameters or throws unless the selected signature needs them. "
                    "Do not invent classes. Do not write implementation bodies. "
                    "The array limit is a ceiling, not a target. Prefer the smallest layout "
                    "that implements every original source duty.")},
                {"role": "user", "content": json.dumps(member_task, ensure_ascii=False,
                                                       separators=(",", ":"), default=str)},
            ]

            def accept(candidate):
                used = set(occupied)
                result = []
                identities = {row["name"]: row for row in extra[key]}
                # For a split owner, the previous batch is part of base.
                identities.update({row["name"]: row for row in base[key]
                                   if row.get("host_source_auxiliary")})
                for entry in candidate[key]:
                    decoded = decode_type_metadata(entry)
                    existing = identities.get(decoded["name"])
                    if existing is not None:
                        # Same purpose and signature is a reference to the
                        # one existing helper, not a second declaration.
                        expected = _fixed(kind, decoded)
                        if all(existing.get(k) == v for k, v in expected.items()):
                            continue
                    if decoded["name"] in used:
                        # Host allocation never redefines a fixed member.
                        stem = decoded["name"]
                        index = 2
                        while decoded["name"] in used:
                            decoded["name"] = stem + "_" + str(index)
                            index += 1
                    row = check_member(kind, decoded, used)
                    used.add(row["name"])
                    identities[row["name"]] = row
                    result.append((decoded, row))
                return result

            _, accepted = _checked_attempts(
                raw_router, member_prompt, data_name + "_" + key,
                batch_schema, accept, _call)
            for decoded, row in accepted:
                occupied.add(row["name"])
                raw[key].append(decoded)
                extra[key].append(row)
        return raw, merge_source_owner_auxiliaries(unit, base, extra)

    try:
        return _transaction(router, prompt, data_name + "_typed_signature_batch_owner_v8", schema, validate, infer)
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
