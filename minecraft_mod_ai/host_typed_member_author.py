"""Typed operation authoring for immutable host Java member frames.

The model selects operation/operand IDs via the existing JavaOperations
engine; it never authors Java fragments. A local graph is provisional until
both type checking and the original source-owner/effect proof succeed. Only
that entire graph may enter the construction inference journal.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping

from .java_operation_ir import PRIMITIVES, BOXING, identifier, parameter_types
from .construction_task import ConstructionTask


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


def _erase(value):
    depth, out = 0, []
    for char in value.replace("...", "[]"):
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
        elif depth == 0:
            out.append(char)
    if depth != 0:
        raise ValueError("CONSTRUCTION_TYPED_GENERIC_SYNTAX")
    return "".join("".join(out).split()).replace("$", ".")


def _payloads(messages):
    for msg in messages:
        if msg.get("role") != "user":
            continue
        try:
            row = json.loads(msg.get("content") or "")
        except (ValueError, TypeError):
            continue
        if isinstance(row, dict):
            yield row


def _api_evidence(payloads):
    for payload in payloads:
        for key in ("inspected_target_api", "inspected_api", "api_evidence"):
            evidence = payload.get(key)
            if isinstance(evidence, Mapping):
                yield evidence


def _api_rows(evidence):
    for key in ("target_api", "selected_target_api", "class_members"):
        yield from (row for row in evidence.get(key, ()) or () if isinstance(row, Mapping))
    for slot in evidence.get("typed_input_producers", ()) or ():
        if not isinstance(slot, Mapping):
            continue
        if isinstance(slot.get("owner"), str):
            yield slot
        yield from (row for row in slot.get("verified_producers", ()) or ()
                    if isinstance(row, Mapping))


def _member_work(frame, symbols, key):
    member = symbols[key]
    sources = {
        row["name"]: row["atomic_ref"]
        for row in frame.get("host_source_input_bindings", ())
    }
    sources.update({
        row["name"]: row.get("producer_value_ref") or row.get("observation")
        for row in frame.get("host_runtime_value_inputs", ())
    })
    behavior = frame.get("host_behavior_contract") or {}
    wanted = {"writeState_" + name for name in behavior.get("state_writes", ())}
    state_owners = {row["owner"] for row in frame.get("host_state_access", ()) if row.get("owner")}
    storage = frame.get("host_source_storage") or {}
    return {
        "inputs": [{
            "name": row["name"], "type": row["generic_type"],
            **({"producer": sources[row["name"]]} if sources.get(row["name"]) else {}),
        } for row in member["parameters"]],
        "result_type": member["generic_return_type"],
        "state_write_symbols": [
            ref for ref, row in symbols.items()
            if row.get("owner") in state_owners and row.get("name") in wanted
        ],
        **({"owned_output_field": storage["field"]} if storage.get("field") else {}),
    }


def _contract_from_declaration(value, owner, kind, *, frame=None):
    from .java_region_parser import _parse, _class_body, _node_contracts, _text
    simple = owner.rsplit(".", 1)[-1]
    if frame is not None:
        value = frame["prefix"] + ("null" if kind == "field" else "") + frame["suffix"]
    else:
        value = value.strip().removesuffix(" { ... }")
        if kind == "field":
            value = value.rstrip(";") + ";"
        else:
            value += " {}"
    raw, root = _parse("class " + simple + " {\n" + value + "\n}")
    members = [n for n in _class_body(root).named_children
               if n.type not in {"line_comment", "block_comment"}]
    if len(members) != 1:
        raise ValueError("CONSTRUCTION_TYPED_MEMBER_FRAME")
    node = members[0]
    rows = _node_contracts(node, raw)
    if len(rows) != 1 or rows[0]["kind"] != kind:
        raise ValueError("CONSTRUCTION_TYPED_MEMBER_FRAME")
    result = dict(rows[0])
    result["throws"] = []
    result["type_variables"] = {}
    for child in node.named_children:
        if child.type == "throws":
            result["throws"] = [_text(raw, n) for n in child.named_children]
        elif child.type == "type_parameters":
            for param in child.named_children:
                name = next((n for n in param.named_children if n.type == "type_identifier"), None)
                bound = next((n for n in param.named_children if n.type == "type_bound"), None)
                if name is not None:
                    result["type_variables"][_text(raw, name)] = (
                        _text(raw, bound.named_children[0]) if bound is not None
                        and bound.named_children else "java.lang.Object")
    return result


def _parse_class_header(header, expected_name):
    """Parse a declaration-only ABI, including the legacy open-body form.

    First-pass compilation units used to retain the opening brace. Repairs
    reconstruct headers without it. Normalize the delimiter once, never
    remove an actual class body or allow multiple declarations.
    """
    from .java_region_parser import _parse, _name

    header = header.strip()
    if header.endswith(" { ... }"):
        header = header.removesuffix(" { ... }").rstrip()
    elif header.endswith("{"):
        header = header[:-1].rstrip()
    raw, tree = _parse(header + " {}")
    declarations = [node for node in tree.named_children
                    if node.type not in {"line_comment", "block_comment"}]
    if (len(declarations) != 1
            or declarations[0].type not in {
                "class_declaration", "interface_declaration",
                "record_declaration", "enum_declaration"}
            or _name(declarations[0], raw) != expected_name):
        raise ValueError("CONSTRUCTION_TYPED_CLASS_HEADER_IDENTITY")
    node = declarations[0]
    body = node.child_by_field_name("body")
    if body is None or body.named_children:
        raise ValueError("CONSTRUCTION_TYPED_CLASS_HEADER_BODY_FORBIDDEN")
    return node, raw


class _DecisionFrontierStalled(ValueError):
    """The current typed authoring strategy no longer has a novel decision."""


class _DecisionBudget:
    """Stop repeated semantic requests; never escape to raw Java generation."""
    def __init__(self, router, maximum=192):
        self.router = router
        self.remaining = maximum
        self.seen = set()

    def generate_structured_data(self, role, messages, *, data_name, parameters, **kwargs):
        identity = _hash([role, messages, data_name, parameters])
        if self.remaining <= 0:
            raise _DecisionFrontierStalled("CONSTRUCTION_TYPED_DECISION_BUDGET")
        if identity in self.seen:
            raise _DecisionFrontierStalled("CONSTRUCTION_TYPED_DECISION_NO_PROGRESS: " + data_name)
        self.seen.add(identity)
        self.remaining -= 1
        return self.router.generate_structured_data(
            role, messages, data_name=data_name, parameters=parameters, **kwargs)

    def __getattr__(self, name):
        if name in {"generate_java_source", "generate_source_member_candidate"}:
            raise AttributeError(name)
        return getattr(self.router, name)


class HostTypedMemberCompiler:
    def __init__(self, symbols, *, outer_owner, target_path, prerequisites=(),
                 state_contracts=(), source_pages=None, authoring_contract=None):
        from .host_prerequisite_api import inspected_prerequisite_symbols
        from .host_typed_state_access import verified_state_accessor_symbols
        self.outer = outer_owner
        self.path = target_path
        self.base = symbols
        self.prerequisite = inspected_prerequisite_symbols(list(prerequisites))
        state_contracts = tuple(state_contracts)
        self.state = verified_state_accessor_symbols(state_contracts)
        self.state_owners = {row["owner"] for row in self.state.values()}
        self.state_owners.update(row["owner"] for row in state_contracts if row.get("owner"))
        self.source_pages = source_pages or {}
        self.contract = dict(authoring_contract or {})
        self.by_owner = defaultdict(list)
        self.by_simple = defaultdict(set)
        for inventory in (self.base, self.prerequisite, self.state):
            for key, row in inventory.items():
                owner = row.get("owner")
                if not owner:
                    continue
                if row.get("kind") == "CLASS":
                    self.by_simple[owner.rsplit(".", 1)[-1]].add(owner)
                else:
                    self.by_owner[owner].append((key, row))

    def _class(self, name):
        return self.prerequisite.get(name) or self.base.get(name) or self.state.get(name)

    def _qualify(self, name, local):
        if name == self.outer.rsplit(".", 1)[-1]:
            return self.outer
        if name in local:
            return self.outer + "." + name
        return name

    def _resolve(self, value, local, variables=()):
        plain = _erase(value)
        suffix = ""
        while plain.endswith("[]"):
            plain, suffix = plain[:-2], suffix + "[]"
        if plain in variables:
            plain = _erase(variables[plain])
        if plain in PRIMITIVES:
            return plain + suffix
        qualified = self._qualify(plain, local)
        if qualified == self.outer or qualified.startswith(self.outer + "."):
            return qualified + suffix
        if self._class(qualified):
            return qualified + suffix
        for candidate in ("java.lang." + plain, self.outer.rpartition(".")[0] + "." + plain):
            if self._class(candidate):
                return candidate + suffix
        choices = self.by_simple.get(plain, ())
        if len(choices) == 1:
            return next(iter(choices)) + suffix
        raise ValueError("CONSTRUCTION_TYPED_DECLARATION_TYPE_UNRESOLVED: " + value)

    def _generic(self, value, local, variables=()):
        # Normalize actual type tokens, preserving type arguments for the
        # generic collection/foreach proof. Unresolved variables are erased
        # only at the operation descriptor boundary.
        def token(match):
            name = match.group()
            if name in {"extends", "super"}:
                return name
            return self._resolve(name, local, variables)
        return re.sub(r"[A-Za-z_$][A-Za-z0-9_$.]*", token, value.replace("...", "[]"))

    def _row(self, member, owner, local):
        kind = member["kind"].upper()
        variables = member.get("type_variables") or {}
        original = member.get("declared_type") if kind == "FIELD" else member.get("return_type", "void")
        ret = self._resolve(original, local, variables)
        params = [{"name": identifier(p["name"]), "type": self._resolve(p["type"], local, variables),
                   "generic_type": self._generic(p["type"], local, variables)}
                  for p in member.get("parameters", ())]
        visibility = member["visibility"] if member["visibility"] != "package" else ""
        access = {"public": 1, "private": 2, "protected": 4, "": 0}[visibility]
        return {"kind": kind, "owner": owner,
                "name": "<init>" if kind == "CONSTRUCTOR" else member["symbol"],
                "return_type": ret, "parameters": params,
                "generic_parameters": [p["generic_type"] for p in params],
                "generic_return_type": self._generic(original, local, variables),
                "visibility": visibility, "access": access | (8 if member["static"] else 0)
                    | (16 if member["final"] else 0),
                "static": member["static"], "final": member["final"],
                "throws": [self._resolve(t, local, variables) for t in member.get("throws", ())],
                "side": "CLIENT" if self.path.startswith("src/client/") else "COMMON",
                "provenance": "host_declaration_abi", "host_render_owner": owner.rsplit(".", 1)[-1]}

    def scope(self, messages, frame, *, owner, declarations=(), class_headers=None, expanded=False):
        from .source_consumer_inputs import source_input_bindings, source_input_prelude
        from .source_sync_callback import sync_value_prelude
        from .source_producer_abi import project_owned_members
        from .java_region_parser import _parse, _text, _modifiers
        from .host_typed_state_access import verified_state_accessor_symbols, scoped_behavior_state_contracts
        scoped_state = scoped_behavior_state_contracts(
            frame.get("host_state_access") or (), frame.get("host_behavior_contract"))
        allowed_state = verified_state_accessor_symbols(scoped_state)
        state_owners = self.state_owners | {row["owner"] for row in scoped_state if row.get("owner")}
        if frame.get("host_single_source_record") and not frame.get("host_source_sync_callback"):
            allowed_state = {}
        state_calls = {(r["owner"], r["name"], tuple(parameter_types(r)))
                       for r in allowed_state.values() if r.get("kind") == "METHOD"}
        context_bindings = {}
        if "host_typed_state_context" in frame:
            from .host_callback_state_context import typed_state_context_bindings
            state_calls, context_bindings = typed_state_context_bindings(state_calls, frame)
        payloads = list(_payloads(messages))
        declared = list(declarations)
        for row in payloads:
            if isinstance(row.get("declared_member_api"), list):
                declared.extend(row["declared_member_api"])
        declared = [r for r in declared if isinstance(r, Mapping)
                    and r.get("kind") in {"method", "constructor", "field"}
                    and isinstance(r.get("signature"), str) and isinstance(r.get("owner"), str)]
        local = {r["owner"] for r in declared if "." not in r["owner"]}
        local.update(class_headers or {})
        local.discard(self.outer.rsplit(".", 1)[-1])
        current_owner = self._qualify(owner, local | {owner})
        if current_owner != self.outer:
            local.add(owner)
        current = _contract_from_declaration("", current_owner, frame["kind"], frame=frame)
        result = {}
        package = self.outer.rpartition(".")[0]
        # These are actual declared source types, not model-proposed API
        # classes. Restrict private nested access to this exact Java nest.
        for name in sorted({self.outer.rsplit(".", 1)[-1], *local}):
            full = self._qualify(name, local)
            header = (class_headers or {}).get(name, {})
            header = header.get("declaration", "") if isinstance(header, Mapping) else header
            flags, parent, interfaces = {"public"} if full == self.outer else {"private", "static"}, "", []
            if header:
                node, raw = _parse_class_header(header, name)
                flags = _modifiers(node, raw)
                supers = node.child_by_field_name("superclass")
                if supers is not None and supers.named_children:
                    parent = self._resolve(_text(raw, supers.named_children[0]), local)
                impl = node.child_by_field_name("interfaces")
                if impl is not None:
                    for child in impl.named_children:
                        for t in child.named_children if child.type == "type_list" else [child]:
                            interfaces.append(self._resolve(_text(raw, t), local))
            access = (1 if "public" in flags else 2 if "private" in flags else 4 if "protected" in flags else 0)
            result[full] = {"kind": "CLASS", "owner": full, "name": name,
                "package": package, "access": access,
                "superclass": parent or "java.lang.Object", "interfaces": interfaces,
                "enclosing_owner": "" if full == self.outer else self.outer,
                "host_nest_host": self.outer, "provenance": "host_declaration_abi"}
        if frame.get("host_single_source_record"):
            recipient_owners = {unit["name"] for unit in frame.get(
                "host_presentation_recipient_units", ())}
            recipient_constructors = [entry for entry in declared
                                      if entry["owner"] in recipient_owners
                                      and entry["kind"] == "constructor"]
            declared = project_owned_members(
                declared, owner=owner, signature=current["declaration"].removesuffix(" { ... }"),
                readers=frame.get("host_source_readers", ()), storage=frame.get("host_source_storage"))
            declared.extend(recipient_constructors)
        for entry in declared:
            full = self._qualify(entry["owner"], local)
            if full not in result:
                continue
            # Producer links and lifecycle registrars are not standalone
            # source effect endpoints. Only the exact owned fields/helpers
            # and checked readers survive the source projection above.
            if frame.get("host_single_source_record") and entry.get("name", "").startswith(
                    ("produceSourcePart", "syncSourcePart", "registerBehavior", "linkSourceRecord")):
                continue
            try:
                parsed = _contract_from_declaration(entry["signature"], full, entry["kind"])
                row = self._row(parsed, full, local)
            except (ValueError, StopIteration):
                # An unrelated incomplete sibling signature cannot become an
                # API. The current frame itself must resolve or fail closed.
                continue
            if row["kind"] == "FIELD" and entry.get("name") != parsed["symbol"]:
                continue
            key = full + "#" + row["name"] + "(" + ",".join(parameter_types(row)) + ")"
            result[key] = row
        current_row = self._row(current, current_owner, local)
        current_row["host_typed_generics"] = True
        key = current_owner + "#" + current_row["name"] + "(" + ",".join(parameter_types(current_row)) + ")"
        prelude = ""
        extra = []
        if frame.get("host_required_source_readers") and not frame.get("host_source_sync_callback"):
            bindings = source_input_bindings(frame["host_required_source_readers"])
            if frame.get("host_source_input_bindings", bindings) != bindings:
                raise ValueError("CONSTRUCTION_TYPED_SOURCE_INPUT_DRIFT")
            prelude = source_input_prelude(bindings)
            extra = [(row["name"], row["java_type"]) for row in bindings]
        if frame.get("host_sync_value_sources"):
            rows, fixed = sync_value_prelude(frame["host_sync_value_sources"])
            if fixed != frame.get("host_sync_value_prelude") or not frame["prefix"].endswith(fixed):
                raise ValueError("CONSTRUCTION_TYPED_SYNC_INPUT_DRIFT")
            extra += [(row["local"], row["java_type"]) for row in rows]
        for name, java_type in extra:
            if name in {p["name"] for p in current_row["parameters"]}:
                raise ValueError("CONSTRUCTION_TYPED_INPUT_COLLISION")
            current_row["parameters"].append({"name": identifier(name),
                "type": self._resolve(java_type, local), "generic_type": self._generic(java_type, local)})
        current_row["generic_parameters"] = [p["generic_type"] for p in current_row["parameters"]]
        result[key] = current_row
        # Start from exact nominated APIs, actual receiver/argument types,
        # source-owned declarations and materialized prerequisite symbols.
        # Include their full callable families and parent types, not only
        # a ranked single overload. The host never adds a guessed API.
        roots = set()
        selected_rows = [row for evidence in _api_evidence(payloads)
                         for row in _api_rows(evidence)]
        roots.update(row["owner"] for row in selected_rows if isinstance(row.get("owner"), str))
        for row in result.values():
            for value in [row.get("return_type", ""), *parameter_types(row),
                          *row.get("throws", ()), row.get("superclass", ""),
                          *row.get("interfaces", ())]:
                if value:
                    roots.add(value.split("[", 1)[0])
            for value in [row.get("generic_return_type", ""), *row.get("generic_parameters", ())]:
                roots.update(x for x in re.findall(r"[A-Za-z_$][A-Za-z0-9_$.]*", value) if self._class(x))
        # JDK type-system support is shared across every feature, not
        # inferred from a particular request.
        roots.update({"java.lang.Object", "java.lang.String", *BOXING.values(),
                      "java.lang.Iterable", "java.util.Iterator", "java.util.Collection",
                      "java.util.List", "java.util.Set", "java.util.Map", "java.util.Map.Entry"})
        roots.update(row["owner"] for row in self.prerequisite.values())
        roots.update(row["owner"] for row in allowed_state.values())
        roots.update(r.get("return_type", "").split("[", 1)[0] for r in selected_rows
                     if isinstance(r.get("return_type"), str))
        roots = {name for name in roots if name and self._class(name)}
        def add_class(name):
            name = name.split("[", 1)[0]
            if name in result or name in PRIMITIVES or not name:
                return
            row = self._class(name)
            if row is None or row.get("kind") != "CLASS":
                return
            result[name] = row
            for parent in [row.get("superclass", ""), row.get("enclosing_owner", ""), *row.get("interfaces", ())]:
                add_class(parent)
        if expanded:
            # One finite wider frontier built from real return/parameter ABI
            # dependencies, not a search through all unrelated classpath code.
            extra_roots = set()
            for name in roots:
                for _, row in self.by_owner.get(name, ()):
                    if int(row.get("access", 0)) & 1:
                        for value in [row.get("return_type", ""), *parameter_types(row)]:
                            base = value.split("[", 1)[0]
                            if self._class(base):
                                extra_roots.add(base)
            roots.update(sorted(extra_roots - roots)[:48])
        # Preserve inherited callable families and verified prerequisite
        # fields. Side and access checks remain in JavaOperations.
        pending = list(sorted(roots))
        visited = set()
        while pending:
            name = pending.pop()
            if name in visited:
                continue
            visited.add(name)
            add_class(name)
            cls = self._class(name) or {}
            pending.extend(parent for parent in [cls.get("superclass", ""), *cls.get("interfaces", ())] if parent)
            for ref, row in self.by_owner.get(name, ()):
                if row.get("kind") not in {"FIELD", "METHOD", "CONSTRUCTOR"}:
                    continue
                if name in state_owners and (name, row["name"], tuple(parameter_types(row))) not in state_calls:
                    continue
                if not int(row.get("access", 0)) & 5:
                    continue
                if row.get("side") == "CLIENT" and not self.path.startswith("src/client/"):
                    continue
                context_parameter = context_bindings.get((name, row["name"], tuple(parameter_types(row))))
                if context_parameter:
                    row = {**row, "host_state_context_parameter": context_parameter}
                result.setdefault(ref, row)
                for value in [row.get("return_type", ""), row.get("enclosing_instance_type", ""),
                              *parameter_types(row), *row.get("throws", ())]:
                    if value:
                        add_class(value)
        for row in list(result.values()):
            for value in [row.get("superclass", ""), *row.get("interfaces", ())]:
                if value:
                    add_class(value)
        return result, key, prelude

    def _reference_pages(self, evidence, symbols):
        """Carry only indexed source pages relevant to the current member."""
        paths = dict.fromkeys(symbols[row["symbol_id"]].get("source_path")
                             for item in evidence for row in _api_rows(item)
                             if isinstance(row.get("symbol_id"), str) and row["symbol_id"] in symbols)
        paths.update(dict.fromkeys(
            row.get("path") for item in evidence for row in item.get("source", ()) or ()
            if isinstance(row, Mapping)))
        return {path: self.source_pages[path] for path in paths
                if isinstance(path, str) and path in self.source_pages
                and (self.path.startswith("src/client/") or not path.startswith("src/client/"))}

    def author(self, router, messages, *, data_name, frame, owner, purpose,
               declarations=(), class_headers=None, require_effect=False, rejected_source=None,
               source_validator=None, graph_validator=None, validation_identity="",
               operation_scope="member"):
        from .construction_journal import JournaledConstructionRouter
        from .construction_author import author_task_operations
        from .construction_java import render_task_member
        from .construction_source_repair import validate_generated_java_source
        from .construction_java_context import scoped_java_member_messages
        from .host_java_member_escalation import validate_complete_source_member
        from .generation_source_recovery import SourceDependencyFailure
        from .java_region_parser import class_body_token_identity

        from .source_consumer_inputs import source_input_bindings
        frame = dict(frame)
        if frame.get("host_required_source_readers") and not frame.get("host_source_sync_callback"):
            frame["host_source_input_bindings"] = source_input_bindings(frame["host_required_source_readers"])
        original_messages = list(messages)
        messages = list(scoped_java_member_messages(original_messages, frame))
        record = frame.get("host_single_source_record")
        if (operation_scope == "member" and require_effect and record
                and frame["kind"] == "method" and frame.get("host_source_producer_owner")):
            operation_scope = "source_effect"
        intent = str(purpose or "").strip()
        if not intent:
            raise ValueError("CONSTRUCTION_TYPED_MEMBER_PURPOSE_REQUIRED")
        if frame.get("host_source_atomic_contract"):
            intent = frame["host_source_atomic_contract"].get("responsibility") or intent
        # Preserve the actual scoped semantics, not just the member-purpose label.
        behavior = frame.get("host_behavior_contract") or {}
        payloads = list(_payloads(messages))
        evidence = tuple(_api_evidence(_payloads(original_messages)))
        semantic = {field: behavior[field] for field in (
            "behavior_id", "requirement_id", "intent", "source_quote", "trigger", "effects",
            "state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes",
            "event_binding") if field in behavior}
        source_work_fields = ()
        if operation_scope == "source_effect":
            source_work_fields = ("source_platform_atomic", "source_operation_work",
                                  "source_platform_producer_owner", "verified_event_callback", "member_role")
        for payload in reversed(payloads) if source_work_fields else payloads:
            for field in ("source_quote", "requirement", "trigger", "effects",
                          "assigned_behavior", "source_obligations", "host_source_atomic_contract",
                          "source_authoring_work", "source_cross_side_delivery",
                          "source_storage_contract", "host_presentation_recipients",
                          "host_presentation_recipient", *source_work_fields):
                if field in payload and field not in semantic:
                    semantic[field] = payload[field]
        if frame.get("host_source_atomic_contract"):
            semantic["source_atomic_contract"] = frame["host_source_atomic_contract"]
        if frame.get("host_runtime_value_inputs"):
            semantic["runtime_value_inputs"] = frame["host_runtime_value_inputs"]
        for field in ("host_presentation_recipient", "host_presentation_recipient_units"):
            if frame.get(field):
                semantic[field] = frame[field]
        diagnostics = [row["javac_diagnostic"] for row in _payloads(original_messages) if row.get("javac_diagnostic")]
        if diagnostics:
            intent += "\nRepair actual compiler diagnostic: " + str(diagnostics[-1])[:1500]
        # Worksheet producers have their own operation and owner. The
        # containing feature entrypoint's instructions describe a different
        # job and can contradict the producer's immutable source work.
        contract = {k: v for k, v in self.contract.items() if k != "binding_pages"}
        if operation_scope == "source_effect":
            contract.pop("implementation_requirements", None)
            contract.pop("rules", None)
        last = None
        previous_scope = None
        empty_owned_value_abi = False
        for expanded in (False, True):
            try:
                symbols, key, prelude = self.scope(
                    original_messages, frame, owner=owner, declarations=declarations,
                    class_headers=class_headers, expanded=expanded)
            except ValueError as exc:
                last = exc
                break
            reference_pages = self._reference_pages(evidence, symbols)
            work = _member_work(frame, symbols, key)
            scope_digest = _hash([symbols, reference_pages, work])
            current = symbols[key]
            empty_owned_value_abi = (
                operation_scope == "source_effect"
                and not current.get("parameters")
                and not prelude
                and not any(ref != key and row.get("owner") == current["owner"]
                            and row.get("kind") in {"FIELD", "METHOD", "CONSTRUCTOR"}
                            for ref, row in symbols.items())
                and not frame.get("host_required_source_readers")
                and not frame.get("host_source_storage")
                and not frame.get("host_source_sync_callback")
            )
            if operation_scope == "source_effect" and scope_digest == previous_scope:
                break
            previous_scope = scope_digest
            task = ConstructionTask(
                task_id="host_member_" + _hash([self.path, key, data_name, frame])[:20],
                requirement_ids=(str(record or "host_member_" + _hash(intent)[:20]),),
                kind="logic", intent=intent, target_path=self.path, owner_symbol=key,
                output_symbols=(key,),
                trigger=str(behavior.get("trigger") or ""),
                effects=str(behavior.get("effects") or intent),
                state_reads=tuple(behavior.get("state_reads") or ()),
                state_writes=tuple(behavior.get("state_writes") or ()),
                allowed_writes=(self.path,),
                behavior_id=str(record or key) if require_effect else "")
            def validate(value):
                if not isinstance(value, dict) or set(value) != {"nodes"} or not isinstance(value["nodes"], list):
                    raise ValueError("CONSTRUCTION_TYPED_MEMBER_GRAPH_INVALID")
                from .host_callback_state_context import validate_typed_state_context_graph
                validate_typed_state_context_graph(value["nodes"], symbols)
                if graph_validator is not None:
                    graph_validator(value["nodes"])
                body = render_task_member(task, value["nodes"], symbols, body_only=True, host_source=True)
                body = prelude + body
                source = frame["prefix"] + body + frame["suffix"]
                validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
                if frame["kind"] == "method" and (require_effect or frame.get("host_single_source_record")):
                    checked = validate_complete_source_member({"implementation": body}, frame, require_effect)
                    source = frame["prefix"] + checked["implementation"] + frame["suffix"]
                if rejected_source is not None and class_body_token_identity(source) == class_body_token_identity(rejected_source):
                    raise ValueError("CONSTRUCTION_TYPED_MEMBER_COMPILER_NO_PROGRESS")
                if source_validator is not None:
                    source_validator(source)
                return source
            def validate_completion(nodes):
                try:
                    validate({"nodes": list(nodes)})
                except ValueError as exc:
                    raise ValueError("CONSTRUCTION_TYPED_MEMBER_CONTRACT: " + str(exc)) from exc
            schema = {"type": "object", "properties": {"nodes": {"type": "array", "items": {"type": "object"}}},
                      "required": ["nodes"], "additionalProperties": False}
            # Bind exact symbols + frame, not an unverified Java candidate.
            identity = [{"role": "user", "content": json.dumps({
                "protocol": "mmm/host-typed-member-v2", "task": task.to_dict(),
                "validation_identity": validation_identity,
                **({"operation_scope": operation_scope} if operation_scope != "member" else {}),
                "frame": frame, "scope_sha256": scope_digest, "expanded": expanded,
                "rejected_sha256": _hash(rejected_source), "source_messages_sha256": _hash(messages),
            }, ensure_ascii=False, sort_keys=True, default=str)}]
            def infer(base_router):
                scoped_router = _DecisionBudget(base_router)
                context = {
                    "symbols": symbols, "source_pages": reference_pages,
                    "member_work": work,
                    "operation_scope": operation_scope,
                    "authoring_contract": {**contract,
                        "responsibility": intent, "typed_member_only": True,
                        "original_member_contract": semantic},
                    "owned_runtime_records": ([frame["host_source_record_payload"]]
                        if frame.get("host_source_record_payload") else []),
                    "construction_declaration_ids": [ref for ref, row in symbols.items()
                        if row.get("owner") == symbols[key]["owner"] and row.get("kind") != "CLASS"],
                    "operation_step_budget": 256,
                    "checkpoint_transaction": lambda *args: None,
                    "completion_validator": validate_completion,
                }
                # Partial graph work stays in memory and has no publication
                # authority. The final graph is independently checked twice.
                nodes = author_task_operations(scoped_router, task, context)
                value = {"nodes": list(nodes)}
                return value, validate(value)
            try:
                if isinstance(router, JournaledConstructionRouter):
                    return router.generate_validated_structured_data(
                        "coder", identity, data_name=data_name + "_typed_graph",
                        parameters=schema, validate=validate, infer=infer)
                return infer(router)[1]
            except ValueError as exc:
                last = exc
                # A stalled model decision is terminal. Widen only when
                # the typed author reports a missing API or type.
                if expanded or not any(code in str(exc) for code in (
                        "EVIDENCE_MISSING", "ALTERNATIVE_MISSING", "DECLARATION_TYPE_UNRESOLVED")):
                    break
                intent += "\nTyped frontier diagnostic: " + str(exc)[:1200]
        if record:
            # Keep the original atom in the failure report.
            code = ("SOURCE_MEMBER_EFFECT_AUTHORING_STALLED"
                    if operation_scope == "source_effect" and isinstance(last, _DecisionFrontierStalled)
                    else "SOURCE_MEMBER_PRODUCER_UNRESOLVED")
            detail = str(last)
            if code == "SOURCE_MEMBER_EFFECT_AUTHORING_STALLED" and empty_owned_value_abi:
                detail += "; SOURCE_EFFECT_NO_OWNED_VALUE_ABI: failed producer has no owned fields, helpers, parameters or incoming readers"
            raise SourceDependencyFailure(code,
                atomic_ref=record, detail=detail) from last
        raise last


def parsed_member_inventory(source):
    """Reconstruct only declarations present in the actual failed source."""
    from .java_region_parser import _parse, _name, _node_contracts
    raw, tree = _parse(source)
    rows, headers = [], {}
    kinds = {"class_declaration", "interface_declaration", "record_declaration", "enum_declaration"}
    def walk(node):
        owner = _name(node, raw)
        body = node.child_by_field_name("body")
        if not owner or body is None or owner in headers:
            raise ValueError("CONSTRUCTION_TYPED_LOCAL_OWNER_AMBIGUOUS")
        headers[owner] = {"declaration": raw[node.start_byte:body.start_byte].decode("utf-8").strip()}
        for child in body.named_children:
            if child.type in kinds:
                walk(child)
                continue
            for member in _node_contracts(child, raw):
                if member.get("kind") not in {"method", "constructor", "field"}:
                    continue
                rows.append({"owner": owner, "kind": member["kind"],
                    "name": member["symbol"], "signature": member["declaration"]})
    for child in tree.named_children:
        if child.type in kinds:
            walk(child)
    return rows, headers
