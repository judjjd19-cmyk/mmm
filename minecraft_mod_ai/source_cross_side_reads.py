"""Bind cross-side source obligations to actual typed state and client getters."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from copy import deepcopy


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def validate_read_bindings(record, partition):
    from .source_platform_member_units import _atomic_source_spans
    value = partition["read_bindings"]
    spans = _atomic_source_spans(record)
    if (not isinstance(value, Mapping) or set(value) != {"catalogue_sha256", "atoms"}
            or not isinstance(value["catalogue_sha256"], str)
            or len(value["catalogue_sha256"]) != 64
            or not isinstance(value["atoms"], Mapping)):
        raise ValueError("SOURCE_CROSS_SIDE_READ_MANIFEST_INVALID")
    expected = {str(i) for i, route in enumerate(partition["routes"]) if route == "COMMON_CLIENT"}
    if set(value["atoms"]) != expected:
        raise ValueError("SOURCE_CROSS_SIDE_READ_ATOM_COVERAGE_DRIFT")
    for key, row in value["atoms"].items():
        start, end = spans[int(key)]
        quote = str(record.get("purpose") or "")[start:end]
        if (not isinstance(row, Mapping) or set(row) != {"source_sha256", "mode", "fields"}
                or row["source_sha256"] != _digest(quote)
                or row["mode"] not in {"snapshot", "operation", "unresolved"}
                or not isinstance(row["fields"], list)):
            raise ValueError("SOURCE_CROSS_SIDE_READ_ATOM_DRIFT")
        fields = row["fields"]
        if bool(fields) != (row["mode"] == "snapshot"):
            raise ValueError("SOURCE_CROSS_SIDE_READ_MODE_INVALID")
        if any(not isinstance(f, Mapping) or set(f) != {"name", "sha256"}
               or not isinstance(f["name"], str) or not isinstance(f["sha256"], str)
               or len(f["sha256"]) != 64 for f in fields):
            raise ValueError("SOURCE_CROSS_SIDE_READ_FIELD_INVALID")
        if len({f["name"] for f in fields}) != len(fields):
            raise ValueError("SOURCE_CROSS_SIDE_READ_FIELD_DUPLICATE")
    return value


def _catalogue(sections):
    from .authored_structured_design import active_concern_records
    from .typed_plan_production import _typed_sync_recipient_scope
    from .source_ui_delivery import _GLOBAL, _MEMBERSHIP, _TYPES, _IDENTIFIER
    from .structured_state_runtime import validate_custom_team_membership
    states = {}
    for row in active_concern_records(sections, "state_model").get("variables", ()):
        name = row.get("name")
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            continue
        if name in states:
            raise ValueError("SOURCE_CROSS_SIDE_STATE_OWNER_AMBIGUOUS: " + name)
        states[name] = row
    validate_custom_team_membership(states.values())
    public = {str(row["state"]).strip() for row in active_concern_records(
        sections, "authority_and_network").get("synchronization", ())
        if _typed_sync_recipient_scope(row, states) == "all"}
    return {name: row for name, row in sorted(states.items())
            if row.get("type") in _TYPES and
            (row.get("owner") == "player" or row.get("owner") in _MEMBERSHIP
             or row.get("owner") in _GLOBAL and name in public)}


def _owned_projection_reads(record, quote, catalogue, projections):
    from .registry_projection_contract import domain_words

    direct_read = re.match(
        r"\s*(?:the\s+)?(?:client|ui)\s+(?:reads?|receives?|consumes?)\s+"
        r"(.+?)(?:\b(?:from|through|using|to)\b|[.;]|$)", quote, re.IGNORECASE)
    if direct_read is None:
        return []
    terms = domain_words(direct_read[1])
    return [name for name, producer in projections.items()
            if name in catalogue and producer["requirement_id"] == record.get("source_requirement_id")
            and domain_words(producer["source_name"]) <= terms]


def rebind_projected_state_fields(partitions, previous_sections, sections, aliases, projections):
    """Retarget authorized reads when their generated aliases acquire a real producer."""
    from .authored_structured_design import active_concern_records
    from .source_platform_member_units import _atomic_source_spans
    from .source_platform_partitions import validate_partition

    previous, current = _catalogue(previous_sections), _catalogue(sections)
    previous_hash, current_hash = _digest(previous), _digest(current)
    updated = deepcopy(partitions)
    records = active_concern_records(sections, "resources_and_ui").get("assets", ())
    for index, record in enumerate(records):
        partition = updated.get(f"resources_and_ui.assets[{index}]") or {}
        saved = partition.get("read_bindings")
        if not saved or saved["catalogue_sha256"] != previous_hash:
            continue
        validate_partition(record, partition)
        fields = [field for atom in saved["atoms"].values() for field in atom["fields"]]
        names = {field["name"]: aliases.get(field["name"], field["name"]) for field in fields}
        if any(name not in current or field["name"] not in previous
               or field["sha256"] != _digest(previous[field["name"]])
               or previous[field["name"]]["owner"] != current[name]["owner"]
               or (field["name"] not in aliases and previous[field["name"]] != current[name])
               for field in fields for name in (names[field["name"]],)):
            continue
        spans = _atomic_source_spans(record)
        for index, atom in saved["atoms"].items():
            selected = dict.fromkeys(names[field["name"]] for field in atom["fields"])
            start, end = spans[int(index)]
            direct = _owned_projection_reads(record, record["purpose"][start:end], current, projections)
            selected.update(dict.fromkeys(direct))
            atom["fields"] = [{"name": name, "sha256": _digest(current[name])} for name in selected]
            if selected:
                atom["mode"] = "snapshot"
        saved["catalogue_sha256"] = current_hash
    return updated


def author_cross_side_read_bindings(router, plan, partitions, *, budget=None):
    from .registry_collection_state import collection_writes
    from .source_platform_member_units import _atomic_source_spans
    from .source_platform_partitions import asset_records, validate_partition
    from .fixed_template_generation import generate_fixed_template_value
    if not any("COMMON_CLIENT" in p["routes"] for p in partitions.values()):
        return partitions
    catalogue = _catalogue(plan.structured_sections)
    projections = collection_writes(plan.request_scope, plan.structured_sections)
    can_author = callable(getattr(router, "generate_text", None)) or callable(
        getattr(router, "generate_tool_decision", None))
    assets = asset_records(plan)
    features = {row["requirement_id"]: row for row in plan.request_scope.get("requirements", ())}
    result = deepcopy(partitions)
    catalogue_hash = _digest(catalogue)
    for ref, partition in result.items():
        record = assets[ref]
        validate_partition(record, partition)
        indices = [i for i, route in enumerate(partition["routes"]) if route == "COMMON_CLIENT"]
        if not indices:
            continue
        spans = _atomic_source_spans(record)
        quotes = {index: record["purpose"][spans[index][0]:spans[index][1]] for index in indices}
        required = {index: _owned_projection_reads(record, quote, catalogue, projections)
                    for index, quote in quotes.items()}
        saved = partition.get("read_bindings")
        if saved is not None and saved["catalogue_sha256"] == catalogue_hash:
            if all(field["name"] in catalogue and field["sha256"] == _digest(catalogue[field["name"]])
                   for atom in saved["atoms"].values() for field in atom["fields"]):
                for index in indices:
                    atom = saved["atoms"][str(index)]
                    names = {field["name"] for field in atom["fields"]}
                    atom["fields"].extend({"name": name, "sha256": _digest(catalogue[name])}
                                          for name in required[index] if name not in names)
                    if atom["fields"]:
                        atom["mode"] = "snapshot"
                continue
        if not can_author:
            partition.pop("read_bindings", None)
            continue
        feature = features[record["source_requirement_id"]]
        atoms = {}
        for index in indices:
            quote = quotes[index]
            task = {"record_ref": ref, "original_record": record, "exact_clause": quote,
                    "requirement": feature.get("statement"),
                    "original_source_span": feature.get("source_span"),
                    "available_state_fields": list(catalogue.values())}
            def ask(properties, data, instruction):
                schema = {"type": "object", "properties": properties,
                          "required": list(properties), "additionalProperties": False}
                if budget is not None:
                    budget.consume("source_platform.cross_side_read")
                answer = generate_fixed_template_value(router, "planner", (
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": json.dumps({**task, **data},
                        ensure_ascii=False, separators=(",", ":"))},
                ), response_schema=schema, enable_tools=False)
                if (not isinstance(answer, Mapping) or set(answer) != set(properties)
                        or any(answer[k] not in field["enum"] for k, field in properties.items())):
                    raise ValueError("SOURCE_CROSS_SIDE_READ_DECISION_INVALID: " + ref)
                return answer
            modes = ["operation", "unresolved"]
            if catalogue:
                modes.insert(0, "snapshot")
            selected = list(required[index])
            mode = "snapshot" if selected else ask({"mode": {"type": "string", "enum": modes}}, {},
                "Classify the exact cross-side clause: snapshot = client reads declared state; "
                "operation = action/connection without such a read; unresolved = required value "
                "has no declared producer. Never invent state, recipients or permissions.")["mode"]
            if mode == "snapshot":
                remaining = [name for name in catalogue if name not in selected]
                while remaining:
                    picked = ask({"field": {"type": "string", "enum": [*remaining, "__done__"]}},
                        {"already_selected": selected},
                        "Choose one additional exact declared state field actually needed by "
                        "the original client clause, or __done__. Do not select unrelated values.")["field"]
                    if picked == "__done__":
                        break
                    selected.append(picked)
                    remaining.remove(picked)
                if not selected:
                    mode = "unresolved"
            atoms[str(index)] = {"source_sha256": _digest(quote), "mode": mode,
                                 "fields": [{"name": name, "sha256": _digest(catalogue[name])}
                                            for name in selected]}
        partition["read_bindings"] = {"catalogue_sha256": catalogue_hash, "atoms": atoms}
        validate_partition(record, partition)
    return result


def cross_side_ui_routes(sections, partitions, recipient_bindings, existing):
    """Compile real state accessors to existing per-recipient snapshot transport."""
    if not any("read_bindings" in p for p in partitions.values()):
        return {}
    from .authored_structured_design import active_concern_records
    from .source_platform_partitions import validate_partition
    from .source_ui_delivery import _ui_candidates, _validated_bindings
    from .source_platform_member_units import structured_source_sync
    catalogue = _catalogue(sections)
    catalogue_hash = _digest(catalogue)
    assets = active_concern_records(sections, "resources_and_ui").get("assets", ())
    candidates = _ui_candidates(sections, partitions)
    sync_rows = active_concern_records(sections, "authority_and_network").get("synchronization", ())
    named = {}
    for route in existing.values():
        for recipient in route["recipients"]:
            named.setdefault(recipient["presentation_ref"], set()).add(recipient["recipient"])
    for i, row in enumerate(sync_rows):
        ref = f"authority_and_network.synchronization[{i}]"
        if ref not in recipient_bindings:
            continue
        work = structured_source_sync(row, ref)
        assigned = _validated_bindings(row, work["recipients"], candidates, recipient_bindings[ref])
        for name, binding in assigned.items():
            if isinstance(binding, Mapping):
                named.setdefault(binding["presentation_ref"], set()).add(name)
    covered = {(r["presentation_ref"], r["recipient"], name)
               for route in existing.values() for r in route["recipients"] for name in route["fields"]}
    result = {}
    for i, record in enumerate(assets):
        ref = f"resources_and_ui.assets[{i}]"
        partition = partitions.get(ref)
        if partition is None or "read_bindings" not in partition:
            continue
        validate_partition(record, partition)
        binding = partition["read_bindings"]
        if binding["catalogue_sha256"] != catalogue_hash:
            raise ValueError("SOURCE_CROSS_SIDE_STATE_CATALOGUE_DRIFT: " + ref)
        recipients = sorted(named.get(ref) or {ref})
        for atom, plan in sorted(binding["atoms"].items(), key=lambda item: int(item[0])):
            if plan["mode"] != "snapshot":
                continue
            fields = {}
            for f in plan["fields"]:
                name = f["name"]
                row = catalogue.get(name)
                if row is None or f["sha256"] != _digest(row):
                    raise ValueError("SOURCE_CROSS_SIDE_STATE_FIELD_DRIFT: " + name)
                fields[name] = {"type": row["type"], "scope": row["owner"]}
            for recipient in recipients:
                missing = {name: value for name, value in fields.items()
                           if (ref, recipient, name) not in covered}
                if not missing:
                    continue
                route_id = _digest({"source": ref, "atomic_index": atom,
                    "record": record, "read_binding": plan, "recipient": recipient,
                    "fields": missing})
                class_name = "MmmUiRecipient" + _digest({"recipient": recipient,
                    "presentation_ref": ref})[:24]
                getters = {name: "readUi_" + _digest({"route": route_id,
                    "recipient": recipient, "state": name})[:24] for name in missing}
                key = "cross_side:" + ref + "#part" + atom + ":" + route_id[:24]
                result[key] = {"record_ref": ref, "record_sha256": _digest(record),
                    "route_id": route_id, "requirement_id": record.get("source_requirement_id"),
                    "fields": missing, "trigger_state": "", "trigger": "change",
                    "recipients": [{"recipient": recipient, "class_name": class_name,
                        "presentation_ref": ref, "presentation_sha256": _digest(record),
                        "getters": getters}], "common_recipients": [],
                    "source_cross_side_atom": {"index": int(atom),
                        "source_sha256": plan["source_sha256"]}}
                covered.update((ref, recipient, name) for name in missing)
    return result


def verified_common_snapshots(spec, units, *, project_root, source_context=()):
    """Reuse the actual typed publisher for the common half of a snapshot."""
    bindings = spec.get("bindings") or {}
    encoded = bindings.get("source_cross_side_delivery_json")
    if not project_root or not encoded or str(spec.get("side")).upper() != "COMMON":
        return {}
    routes = json.loads(encoded)
    state_section = json.loads(bindings.get("shared_state_contract_json") or "{}")
    states = {row["name"]: row for row in state_section.get("specification", {}).get("variables", ())}
    assignments = {}
    for unit in units:
        atom = unit["source_platform_atomic"]
        read_atoms = unit.get("source_platform_partition", {}).get("read_bindings", {}).get("atoms", {})
        reads = read_atoms.get(str(atom["index"]))
        if atom.get("route") != "COMMON_CLIENT" or not reads or reads["mode"] != "snapshot":
            continue
        if any(row["name"] not in states or _digest(states[row["name"]]) != row["sha256"]
               for row in reads["fields"]):
            continue
        wanted = {row["name"]: states[row["name"]] for row in reads["fields"]}
        record, ref = unit["source_platform_record"], atom["record_ref"]
        record_hash = _digest(record)
        selected = {}
        for route in routes.values():
            origin = route.get("source_cross_side_atom")
            if origin is not None:
                source_atom = read_atoms.get(str(origin.get("index")), {})
                if (route["record_ref"] != ref or route["record_sha256"] != record_hash
                        or route["requirement_id"] != record.get("source_requirement_id")
                        or source_atom.get("mode") != "snapshot"
                        or source_atom.get("source_sha256") != origin.get("source_sha256")
                        or not route["fields"].keys() <= {field["name"] for field in source_atom["fields"]}):
                    continue
            for recipient in route["recipients"]:
                if recipient["presentation_ref"] != ref or recipient["presentation_sha256"] != record_hash:
                    continue
                fields = selected.setdefault(recipient["recipient"], {})
                for field, state in wanted.items():
                    if (route["fields"].get(field) == {"type": state["type"], "scope": state["owner"]}
                            and recipient["getters"].get(field)):
                        fields.setdefault(field, route)
        if selected and all(wanted.keys() <= fields.keys() for fields in selected.values()):
            assignments[unit["name"]] = {
                fields[name]["route_id"]: fields[name]
                for fields in selected.values() for name in wanted
            }
    if not assignments:
        return {}

    from .request_runtime_records import checked_prerequisite_source_path
    paths = json.loads(bindings.get("required_content_source_paths_json") or "[]")
    paths = [p for p in paths if p.startswith("src/main/java/") and p.endswith("/AuthoredNetworkSync.java")]
    if len(paths) != 1:
        return {}
    relative, path = checked_prerequisite_source_path(project_root, paths[0])
    if not path.is_file() or not _registered_snapshot_owner(project_root, relative):
        return {}
    publisher = path.read_bytes()
    digest = hashlib.sha256(publisher).hexdigest()
    if source_context and not any(row.get("path") == relative and row.get("sha256") == digest
                                  for row in source_context):
        return {}
    verified = {}
    source = publisher.decode("utf-8")
    for assigned in assignments.values():
        for route_id, route in assigned.items():
            if route_id not in verified:
                verified[route_id] = _contains_snapshot_publisher(source, route)
    return {name: {"publisher_path": relative, "publisher_sha256": digest,
                   "route_ids": sorted(assigned)}
            for name, assigned in assignments.items() if all(verified[key] for key in assigned)}


def _registered_snapshot_owner(project_root, relative):
    from .java_region_parser import _name, _parse, _text
    from .project_edit import ProjectEditError, inspect_fabric_project
    from .request_runtime_records import checked_prerequisite_source_path

    owner = relative.removeprefix("src/main/java/").removesuffix(".java").replace("/", ".")
    try:
        info = inspect_fabric_project(project_root)
    except ProjectEditError:
        return False
    for entry in info.main_entrypoints:
        _, path = checked_prerequisite_source_path(
            project_root, "src/main/java/" + entry.replace(".", "/") + ".java")
        if not path.is_file():
            continue
        raw, root = _parse(path.read_text(encoding="utf-8"))
        imports = {_text(raw, node) for node in root.named_children if node.type == "import_declaration"}
        calls = {owner + ".register();"}
        if entry.rpartition(".")[0] == owner.rpartition(".")[0] or f"import {owner};" in imports:
            calls.add("AuthoredNetworkSync.register();")
        for cls in root.named_children:
            if cls.type != "class_declaration" or _name(cls, raw) != entry.rsplit(".", 1)[-1]:
                continue
            for method in cls.child_by_field_name("body").named_children:
                if method.type != "method_declaration" or _name(method, raw) != "onInitialize":
                    continue
                body = method.child_by_field_name("body")
                for statement in body.named_children if body is not None else ():
                    if statement.type in {"return_statement", "throw_statement"}:
                        break
                    if (statement.type == "expression_statement"
                            and re.sub(r"\s+", "", _text(raw, statement)) in calls):
                        return True
    return False


def _contains_snapshot_publisher(source, route):
    from .java_region_parser import _class_body, _name, _parse, _text, class_body_token_identity
    from .source_ui_delivery_java import render_ui_delivery_members
    from .typed_network_mojang import render_mojang_network_policy_files

    route_id = route["route_id"]
    if not re.fullmatch(r"[a-f0-9]{64}", route_id):
        return False
    method = "publish_" + route_id[:24]
    rendered = render_ui_delivery_members({route_id: route})

    def methods(java):
        raw, root = _parse(java)
        declarations = {}
        for node in _class_body(root).named_children:
            if node.type == "method_declaration":
                declarations.setdefault(_name(node, raw), []).append(node)
        return raw, declarations

    def tokens(raw, declarations, name):
        rows = declarations.get(name, ())
        return class_body_token_identity(_text(raw, rows[0])) if len(rows) == 1 else None

    expected = methods("class ExpectedPublisher {\n" + rendered["server_members"] + "\n}")
    actual = methods(source)
    if any(tokens(*actual, name) != tokens(*expected, name)
           for name in (method, "publishUi", "encodeUiValue")):
        return False

    raw, declarations = actual
    sync = declarations.get("syncUi", ())
    if len(sync) != 1:
        return False
    body = sync[0].child_by_field_name("body")
    if body is None:
        return False
    calls = [re.sub(r"\s+", "", _text(raw, node)) for node in body.named_children
             if node.type not in {"line_comment", "block_comment"}]
    if (calls.count(f"{method}(player,initial);") != 1
            or any(not re.fullmatch(r"publish_[a-f0-9]{24}\(player,initial\);", call) for call in calls)):
        return False

    # The renderer has two registration shapes, depending on whether it
    # also sends ordinary (unnamed) state. The route still uses both hooks.
    for field_types in ({}, {"state": "int"}):
        expected_server = render_mojang_network_policy_files(
            package_name="proof", mod_id="proof", field_types=field_types,
            interval=1, max_bytes=1, ui_deliveries={route_id: route},
        )["src/main/java/proof/AuthoredNetworkSync.java"]
        if tokens(*actual, "register") == tokens(*methods(expected_server), "register"):
            return True
    return False
