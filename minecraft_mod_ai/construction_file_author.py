"""Inspected API retrieval and full-source verification for host construction."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
import re
from pathlib import Path



class ConstructionFileError(ValueError):
    """A complete source unit could not be produced and verified."""


def _only_java(text: object) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ConstructionFileError("CONSTRUCTION_FILE_SOURCE_MISSING")
    source = text.strip()
    # Small chat-tuned models sometimes emit a fictitious file-write tool
    # invocation despite enable_tools=False. Extract exactly one embedded
    # compilation unit, then apply all normal identity/parser/compile gates.
    # A tool-only response is never treated as an executable action.
    if not source.startswith("package ") and source.count("<parameter=content>") == 1:
        embedded = source.split("<parameter=content>", 1)[1].split("</parameter>", 1)[0].strip()
        if embedded.startswith("package "):
            source = embedded
    if source.startswith("```"):
        lines = source.splitlines()
        if len(lines) < 3 or not lines[-1].strip() == "```":
            raise ConstructionFileError("CONSTRUCTION_FILE_FENCE_INVALID")
        source = "\n".join(lines[1:-1]).strip()
    if "```" in source:
        raise ConstructionFileError("CONSTRUCTION_FILE_EXTRA_CONTENT")
    if not source.startswith("package "):
        raise ConstructionFileError("CONSTRUCTION_FILE_NON_JAVA_RESPONSE")
    return source.rstrip() + "\n"


def _lexical_code(source: str) -> str:
    """Hide comments and strings when checking host-owned structural contracts.

    This is not a replacement for the Java parser; it prevents a model from
    satisfying a required initializer/method using a comment or string literal.
    """
    out = list(source)
    state = 'code'
    idx = 0
    while idx < len(source):
        two = source[idx:idx + 2]
        three = source[idx:idx + 3]
        if state == 'code':
            if two == '//':
                state = 'line'
                out[idx] = out[idx + 1] = ' '
                idx += 2
                continue
            if two == '/*':
                state = 'block'
                out[idx] = out[idx + 1] = ' '
                idx += 2
                continue
            if three == '"""':
                state = 'text_block'
                out[idx:idx + 3] = '   '
                idx += 3
                continue
            if source[idx] in ('"', "'"):
                state = source[idx]
                out[idx] = ' '
        elif state == 'line':
            if source[idx] == '\n':
                state = 'code'
            else:
                out[idx] = ' '
        elif state == 'block':
            if two == '*/':
                state = 'code'
                out[idx] = out[idx + 1] = ' '
                idx += 2
                continue
            if source[idx] != '\n':
                out[idx] = ' '
        elif state == 'text_block':
            if three == '"""':
                state = 'code'
                out[idx:idx + 3] = '   '
                idx += 3
                continue
            if source[idx] != '\n':
                out[idx] = ' '
        else:
            if source[idx] == '\\':
                out[idx] = ' '
                if idx + 1 < len(source):
                    out[idx + 1] = ' '
                idx += 2
                continue
            if source[idx] == state:
                state = 'code'
            out[idx] = ' '
        idx += 1
    return ''.join(out)


def _method_body(code: str, name: str) -> str | None:
    """Extract a zero-argument method body from structurally masked Java."""
    pattern = r"\b(?:void)\s+" + re.escape(name) + r"\s*\(\s*\)\s*\{"
    match = re.search(pattern, code)
    if not match:
        return None
    start = match.end()
    depth = 1
    for pos in range(start, len(code)):
        if code[pos] == '{':
            depth += 1
        elif code[pos] == '}':
            depth -= 1
            if depth == 0:
                return code[start:pos]
    return None


def _contains_unimplemented_source(source: str, code: str) -> bool:
    """Distinguish unfinished Java from literal text that happens to name it."""
    if re.search(r"\bUnsupportedOperationException\b", code):
        return True
    from .java_region_parser import _parser, _walk_named
    encoded = source.encode("utf-8")
    root = _parser().parse(encoded).root_node
    return any(
        re.search(rb"\b(?:TODO|FIXME)\b", encoded[node.start_byte:node.end_byte])
        for node in _walk_named(root)
        if node.type in {"line_comment", "block_comment"}
    )


def _check_identity(source: str, package: str, name: str, *, reject_placeholders=True) -> None:
    code = _lexical_code(source)
    package_decls = re.findall(r"(?m)^\s*package\s+([\w.]+)\s*;", code)
    if package_decls != [package]:
        raise ConstructionFileError("CONSTRUCTION_FILE_PACKAGE_MISMATCH")
    pattern = r"\bpublic\s+(?:(?:final|abstract)\s+)?class\s+" + re.escape(name) + r"\b"
    if not re.search(pattern, code):
        raise ConstructionFileError("CONSTRUCTION_FILE_PUBLIC_CLASS_MISMATCH")
    if reject_placeholders and _contains_unimplemented_source(source, code):
        raise ConstructionFileError("CONSTRUCTION_FILE_UNIMPLEMENTED_PLACEHOLDER")
    if not re.search(r"\{[^}]*[;{]", code, re.DOTALL):
        raise ConstructionFileError("CONSTRUCTION_FILE_EMPTY_CLASS")


def _check_concrete_entity(source: str, context: dict, name: str) -> None:
    """A generated ENTITY_EXISTS type must be instantiable, not a vacant shell."""
    contract = context.get("authoring_contract") or {}
    if contract.get("canonical_leaf") != "minecraft/entity/type":
        return
    code = _lexical_code(source)
    declaration = re.search(
        r"\bclass\s+" + re.escape(name) +
        r"\s+extends\s+([A-Za-z_$][\w$.]*)\b", code,
    )
    if declaration is None or declaration.group(1) in {"Object", "java.lang.Object"}:
        raise ConstructionFileError("CONSTRUCTION_ENTITY_SUPERCLASS_REQUIRED")
    if re.search(r'\bEntityType\s*\.\s*Builder\b', code):
        raise ConstructionFileError(
            'CONSTRUCTION_ENTITY_REGISTRY_OUTSIDE_TYPE: This file only implements the concrete '
            'entity subclass and its constructor. Remove EntityType.Builder/factory/registry '
            'creation here; the dependent minecraft/entity/registry artifact owns registration.')
    if not re.search(r"\b" + re.escape(name) + r"\s*\([^)]*\)\s*\{", code):
        raise ConstructionFileError("CONSTRUCTION_ENTITY_CONSTRUCTOR_REQUIRED")


def _check_entrypoint(source: str, spec: dict) -> None:
    """Check the actual lifecycle body, not arbitrary comments/string matches."""
    if not spec.get('bindings', {}).get('request_feature_entrypoint'):
        return
    code = _lexical_code(source)
    behaviors = json.loads(spec.get('bindings', {}).get('construction_behaviors_json') or '[]')
    method = 'onInitializeClient' if str(spec.get('side', '')).upper() == 'CLIENT' else 'onInitialize'
    interface = 'ClientModInitializer' if method.endswith('Client') else 'ModInitializer'
    if not re.search(r'\bimplements\b[^{}]*\b' + interface + r'\b', code):
        raise ConstructionFileError('CONSTRUCTION_FILE_ENTRYPOINT_INTERFACE_MISSING')
    lifecycle = _method_body(code, method)
    if lifecycle is None:
        raise ConstructionFileError('CONSTRUCTION_FILE_ENTRYPOINT_METHOD_MISSING')
    for behavior in behaviors:
        _check_behavior_registration(code, lifecycle, behavior)
    bindings = spec["bindings"]
    if bindings.get("source_ui_callbacks_json"):
        from .source_ui_callback_authoring import validated_source_ui_callbacks

        callbacks = validated_source_ui_callbacks(bindings, default_package=bindings["package_name"])
        called = re.findall(r"\bthis\s*\.\s*(\w+)\s*\(\s*\)\s*;", lifecycle)
        installed = "\n".join(_method_body(code, name) or "" for name in called)
        for callback in callbacks:
            field = re.escape(callback["event_owner"] + "." + callback["event_field"])
            if len(re.findall(field + r"\s*\.\s*register\s*\(", installed)) != 1:
                raise ConstructionFileError(
                    "CONSTRUCTION_FILE_UI_LISTENER_REGISTRATION_MISSING_OR_DUPLICATE: "
                    + callback["action_id"]
                )


def _check_behavior_registration(code: str, lifecycle: str, behavior: dict) -> None:
    """Enforce method, nonempty effect, lifecycle call, and coverage receipt."""
    key = str(behavior['behavior_id'])
    registrar = 'registerBehavior' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:20]
    member_body = _method_body(code, registrar)
    if member_body is None or not member_body.strip():
        raise ConstructionFileError('CONSTRUCTION_FILE_BEHAVIOR_METHOD_MISSING: ' + key)
    # An empty statement or an immediate bare return is not gameplay.
    # Compile-time validity alone cannot certify behavior, but it must not
    # admit the most obvious no-effect registrar implementation.
    if re.fullmatch(r'(?:\s*return\s*;|\s*;)*\s*', member_body):
        raise ConstructionFileError('CONSTRUCTION_FILE_BEHAVIOR_NOOP: ' + key)
    if not re.search(r'\bthis\s*\.\s*' + registrar + r'\s*\(\s*\)\s*;', lifecycle):
        raise ConstructionFileError('CONSTRUCTION_FILE_BEHAVIOR_REGISTRATION_MISSING: ' + key)
    # Downstream construction_coverage.record_constructed_requirement
    # requires these literal call/registration strings. Match that exact
    # receipt contract here, before persisting a misleading checkpoint.
    if registrar + '()' not in code or 'this.' + registrar + '();' not in lifecycle:
        raise ConstructionFileError('CONSTRUCTION_FILE_COVERAGE_SIGNATURE_MISMATCH: ' + key)



def _read_materialized_context(context: dict, *, target_path: str, source_context=()) -> list[dict]:
    root = Path(context["project_root"]).resolve()
    rows = []
    for item in source_context:
        if not isinstance(item, dict):
            continue
        relative = item.get("path")
        if not isinstance(relative, str) or not relative.endswith(".java"):
            continue
        absolute = (root / relative).resolve()
        if not absolute.is_relative_to(root) or not absolute.is_file() or absolute.is_symlink():
            continue
        if relative == target_path or absolute.stat().st_size > 120_000:
            continue
        rows.append({"path": relative, "authority": "materialized_prerequisite",
                     "code": absolute.read_text(encoding="utf-8")[:3500]})
        if len(rows) >= 4:
            return rows
    # Workspace paths are already materialized prerequisites, never donor code
    # fetched from an external mod repository.
    for relative, units in list(context.get("source_pages", {}).items())[:18]:
        if not isinstance(units, (list, tuple)):
            continue
        for item in units[:2]:
            if not isinstance(item, dict):
                continue
            code = item.get("code")
            if isinstance(code, str) and code.strip():
                rows.append({"path": str(relative), "signature": str(item.get("signature", "")),
                             "authority": str(item.get("authority", "source_only")),
                             "code": code[:3500]})
            if len(rows) >= 4:
                return rows
    # The full project will be verified by the normal production build after
    # emission; this bounded view is only a prompt context for the 9B model.
    return rows


def _file_api_intent(context: dict, intent: str, *, feature_entrypoint=False) -> str:
    if feature_entrypoint:
        # Feature entrypoints own gameplay behavior, not only registration glue.
        return intent
    contract = context.get('authoring_contract') or {}
    leaf = str(contract.get('canonical_leaf') or '')
    if leaf == 'minecraft/entity/type':
        # The concrete subclass must use real Entity/Mob/Monster constructors
        # from the selected 26.x classpath, not entity registration methods.
        return 'entity subclass constructor Entity Mob Monster EntityType Level'
    if leaf.startswith('minecraft/') and leaf.endswith('/registry'):
        # Registry is a host-owned operation, not the generic instruction
        # "Implement". Look up an inspected register callable on this domain.
        # The result is still admitted by exact classpath symbols, never by a
        # guessed API signature. Do not feed the unrelated game feature here.
        domain = leaf.split('/')[1]
        return ' '.join(('register', domain, 'in registry',
            *map(str, contract.get('host_requirements', {}).get('symbols', ()))))
    if leaf and contract.get('responsibility'):
        # Other narrow files retain their original host-owned responsibility.
        return ' '.join((str(contract['responsibility']), leaf,
            *map(str, contract.get('host_requirements', {}).get('symbols', ()))))
    return intent


def _project_file_evidence(evidence: dict, members, symbols: dict, intent: str) -> dict:
    from .construction_file_api_evidence import prompt_symbol_record
    owners = [symbols.get(row.get('symbol_id'), {}).get('owner', '')
              for row in evidence.get('target_api', ())]
    evidence['class_members'] = members.records(owners, intent=intent)
    evidence['target_api'] = [prompt_symbol_record(row) for row in evidence.get('target_api', ())]
    for inputs in evidence.get('typed_input_producers', ()):
        inputs['verified_producers'] = [prompt_symbol_record(row)
                                       for row in inputs.get('verified_producers', ())]
    return evidence


def _evidence(context: dict, intent: str, *, target_path: str, owner: str, router,
              feature_entrypoint=False) -> dict:
    from .construction_direct_writer import _evidence as _scoped_api_evidence
    from .construction_file_api_evidence import FileAPIEvidence
    from .construction_retrieval import ConstructionEvidenceIndex
    if (not feature_entrypoint and
            (context.get('authoring_contract') or {}).get('canonical_leaf') == 'minecraft/entity/type'):
        # Registration and concrete subclass construction are distinct graph
        # responsibilities. Do not ask the coder to choose a registry builder
        # while its task is only the entity class's usable super constructor.
        return FileAPIEvidence(context['symbols'], target_path=target_path,
                               owner=owner).entity_type_evidence()
    intent = _file_api_intent(context, intent, feature_entrypoint=feature_entrypoint)
    index = ConstructionEvidenceIndex(context["symbols"], context.get("source_pages", {}),
        router, target_path=target_path, owner=owner,
        authoring_contract=context.get("authoring_contract", {}))
    evidence = _scoped_api_evidence(index, intent, context.get("source_pages", {}))
    members = FileAPIEvidence(context['symbols'], target_path=target_path,
                              owner=owner, by_owner=index.by_owner)
    return _project_file_evidence(evidence, members, context['symbols'], intent)


def source_atom_retrieval_intent(atom):
    """Retrieve from the exact source span or original structured duty.

    Never include host-added side restrictions in API ranking. Access to
    CLIENT-only members remains enforced by the actual target source set.
    """
    fragment = atom.get("source_text")
    if isinstance(fragment, str) and fragment.strip():
        return fragment.strip()
    record = atom.get("record")
    if not isinstance(record, Mapping) or not record:
        raise ValueError("SOURCE_ATOM_RETRIEVAL_IDENTITY_REQUIRED")
    return json.dumps({key: value for key, value in record.items()
                       if key != "source_requirement_id"},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def source_atom_api_catalogue(context, router, atoms, *, target_path, owner):
    """Retrieve callable evidence for each original source obligation.

    One actual classpath index is shared for the file. Do not replace an
    absent family hint with an empty ABI or substitute a broad feature query.
    Retrieval only nominates declarations; it never certifies their effects.
    """
    from .construction_direct_writer import _evidence as scoped_evidence
    from .construction_retrieval import ConstructionEvidenceIndex
    from .construction_file_api_evidence import FileAPIEvidence, prompt_symbol_record
    from .source_platform_member_units import (
        inspected_source_record_apis, structured_source_sync, source_sync_read_contracts,
    )

    symbols = context.get("symbols") or {}
    if not symbols or "source_pages" not in context:
        return {}
    index = ConstructionEvidenceIndex(
        symbols, context["source_pages"], router, target_path=target_path,
        owner=owner, authoring_contract=context.get("authoring_contract", {}))
    members = FileAPIEvidence(symbols, target_path=target_path, owner=owner,
                              by_owner=index.by_owner)
    result = {}
    for atom in atoms:
        # The execution-side responsibility includes host policy sentences
        # such as "Do not implement ... rendering". Those are access
        # restrictions, NOT requested API action verbs. Searching them
        # activates root-action filtering for prohibited methods and can
        # eliminate the real producer/consumer ABI. Keep policy in the
        # authoring contract, not the lexical retrieval query.
        intent = source_atom_retrieval_intent(atom)
        native = inspected_source_record_apis(
            atom["record"], symbols, record_ref=atom["record_ref"])
        sync = structured_source_sync(atom["record"], atom["record_ref"])
        # The state/recipient/trigger tuple is a typed work descriptor, not a
        # free-text API query. A name such as "selection" must not retrieve
        # desktop widgets, SSL protocol selection or loader internals.
        if sync is not None:
            # Retrieve the actual transfer/recipient APIs as well as the
            # native event ABI. Registration alone cannot implement a sink.
            evidence = scoped_evidence(index, intent, context["source_pages"], source_effect=True)
            reads = source_sync_read_contracts(
                atom["record"], atom["record_ref"], context.get("host_state_access") or ())
            from .host_typed_state_access import verified_state_accessor_symbols
            accessors = verified_state_accessor_symbols(reads or ())
            # The main symbol index may not contain generated prerequisite
            # declarations. Only use the previously parsed materialized ABI.
            sync["materialized_state_reads"] = [
                {**prompt_symbol_record(row), "symbol_id": key}
                for key, row in accessors.items() if row.get("kind") == "METHOD"
            ]
        else:
            evidence = scoped_evidence(index, intent, context["source_pages"], source_effect=True)
        nominated = []
        seen = set()
        for row in [*native, *evidence.get("target_api", ())]:
            ref = row.get("symbol_id")
            actual = symbols.get(ref)
            if actual is None or ref in seen:
                continue
            if actual.get("provenance") == "construction_plan":
                continue
            if actual.get("side") == "CLIENT" and not target_path.startswith("src/client/"):
                continue
            seen.add(ref)
            nominated.append({**prompt_symbol_record(actual), "symbol_id": ref})
        evidence["target_api"] = nominated
        evidence = _project_file_evidence(evidence, members, symbols, intent)
        # The compact planning view and actual body author use the same
        # nominated symbols. Only static methods are checked by the early
        # native arity gate; javac checks all other call forms.
        evidence["target_api"] = nominated
        # Search returns a ranked subset, not a complete overload family.
        # The host arity gate must see all actual overloads of a nominated
        # static member, including inherited overloads and varargs.
        families = {(row["owner"], row["name"]) for row in nominated
                    if row.get("kind") == "METHOD" and row.get("static") is True}
        validation_api = []
        for declared_owner, name in sorted(families):
            for _, row in members._member_options(declared_owner):
                if (row.get("kind") != "METHOD" or row.get("static") is not True
                        or row.get("name") != name):
                    continue
                validation_api.append({
                    "kind": "METHOD", "owner": declared_owner, "name": name,
                    "parameters": prompt_symbol_record(row)["parameters"],
                    "static": True, "varargs": bool(row.get("varargs")),
                    "simple_owner_ambiguous": len(members.simple.get(
                        declared_owner.rsplit(".", 1)[-1], ())) != 1,
                })
        evidence["native_validation_api"] = validation_api
        if sync is not None:
            # These records require NEW authored source. This work descriptor
            # is carried into declaration/body generation; it is not an ABI
            # classification result or a source-completion receipt.
            evidence["source_operation_work"] = sync
            evidence["target_api"].extend(sync["materialized_state_reads"])
        result[atom["atomic_ref"]] = evidence
    return result


def _diagnostic_api_evidence(context: dict, source: str, diagnostic: str) -> list[dict]:
    """Provide exact indexed candidate symbols after a compiler failure.

    Neither synthesize missing Minecraft APIs nor equate a lexical similarity
    with proof of behavior. The project symbol table is authoritative for the
    selected target classpath. The next model call receives concrete owners,
    fields and method signatures, not an unbounded search task.
    """
    if 'cannot find symbol' not in diagnostic and 'JAVA_PROJECT_ANALYSIS_FAILED' not in diagnostic:
        return []
    from .construction_file_api_evidence import FileAPIEvidence
    code = _lexical_code(source)
    package = re.search(r'\bpackage\s+([\w.]+)\s*;', code)
    name = re.search(r'\bclass\s+([\w$]+)', code)
    owner = (package.group(1) + '.' + name.group(1)) if package and name else ''
    index = FileAPIEvidence(context.get('symbols') or {},
        target_path=context.get('target_path', 'src/main/java/'), owner=owner)
    return index.records(index.source_owners(code, diagnostic), source=code, diagnostic=diagnostic)


def _verify_full_source(source: str, spec: dict, context: dict, *, package: str, name: str,
                        source_context=()) -> None:
    # A placeholder and a nonexistent Minecraft API are two different failures.
    # Check structural identity first, then compile to capture concrete missing
    # signatures. Only then reject semantic placeholders. Otherwise MiMo receives
    # the same generic placeholder error and reproduces identical broken Java.
    _check_identity(source, package, name, reject_placeholders=False)
    _check_concrete_entity(source, context, name)
    from .java_region_parser import _parse
    _parse(source)
    classpath = context.get("java_classpath")
    if not classpath:
        raise ConstructionFileError("CONSTRUCTION_FILE_TARGET_CLASSPATH_REQUIRED")
    from .construction_project_compile import verify_java_source_with_dependencies
    registered_ui = []
    use_source_receipts = (spec.get("bindings", {}).get("request_feature_entrypoint")
                           and context.get("symbols") and not context.get("host_direct_feature_source"))
    if use_source_receipts:
        from .source_owned_ui_event import read_verified_typed_ui_events
        registered_ui = read_verified_typed_ui_events(
            project_root=context["project_root"], symbols=context["symbols"],
            behaviors=json.loads(spec.get("bindings", {}).get("construction_behaviors_json") or "[]"),
            package=package, side=str(spec.get("side") or "COMMON").upper())
    # The event is in a separate generated namespace. Include every concrete
    # server producer source in this compile, including its startup transport;
    # discovery of same-package siblings cannot find these dependencies.
    source_context = [*source_context, *(
        {"path": path} for event in registered_ui for path in event["producer_source_paths"]
    )]
    # Compile the full owner and its materialized sibling sources, rather than
    # a detached method or an owner without its actual project prerequisites.
    compiled_sources = verify_java_source_with_dependencies(source, context=context,
        target_path=spec["target_path"], filename=name + ".java",
        source_context=source_context)
    _check_identity(source, package, name)
    _check_entrypoint(source, spec)
    if spec.get("bindings", {}).get("source_presentation_entrypoint"):
        from .canonical_java_target_contract import assert_canonical_java_target

        assert_canonical_java_target(source, spec)
    if use_source_receipts:
        # An initializer that calls an invented registrar is NOT a gameplay
        # hook. The exact source and all project prerequisites have already
        # compiled. Now require an actual installed Fabric callback field
        # from the same verified target classpath (also on checkpoint replay).
        from .host_fabric_callback_abi import callback_interfaces
        from .feature_registration_proof import validate_registered_event_sources
        checked_events = callback_interfaces(
            context["symbols"], side=str(spec.get("side") or "COMMON"))
        checked_behaviors = json.loads(
            spec.get("bindings", {}).get("construction_behaviors_json") or "[]")
        from .source_owned_custom_event import read_verified_custom_event_receipts
        registered_custom = read_verified_custom_event_receipts(
            project_root=context["project_root"], symbols=context["symbols"],
            behavior_ids=[row["behavior_id"] for row in checked_behaviors],
            package=package, side=str(spec.get("side") or "COMMON").upper(),
        )
        registered_custom.extend(registered_ui)
        from .host_timed_block_operation import registered_block_runtime_events
        registered_custom.extend(registered_block_runtime_events(source, checked_behaviors, context, spec, source_context))
        bound = validate_registered_event_sources(
            source, checked_behaviors, checked_events,
            materialized_events=registered_custom)
        from .placed_instance_plan import BINDING as PLACED_BINDING
        from .native_inventory_plan import BINDING as INVENTORY_BINDING
        if any(spec.get("bindings", {}).get(key) for key in (PLACED_BINDING, INVENTORY_BINDING)):
            from .placed_instance_dispatch import resolve_placed_receipts, verify_placed_handlers
            from .host_timed_block_operation import materialized_timer_owners
            from .host_prerequisite_api import read_prerequisite_apis
            from .host_typed_state_access import state_access_contract
            from .construction_file_api_evidence import FileAPIEvidence
            prerequisite = read_prerequisite_apis(context, target_path=spec["target_path"], source_context=source_context)
            owners = materialized_timer_owners({**context, "host_verified_prerequisite_api": prerequisite})
            contracts = state_access_contract(prerequisite)
            placed = resolve_placed_receipts(spec["bindings"], checked_behaviors, owners, contracts)
            from .native_inventory_plan import resolve_inventory_bindings, verify_inventory_handlers
            inventory = resolve_inventory_bindings(spec["bindings"], checked_behaviors, contracts)
            for bid in placed.keys() & inventory.keys():
                placed[bid]["inventory"] = inventory[bid]
            api = FileAPIEvidence(context["symbols"], target_path=spec["target_path"], owner=package + "." + name)
            verify_placed_handlers(source, placed, bound, checked_behaviors, api)
            verify_inventory_handlers(source, inventory, bound, api, placed=placed)
    verify_source = context.get("verify_source")
    if verify_source:
        verify_source(source, spec["target_path"])
    from .java_source_snapshot import record_compiled_sources
    record_compiled_sources(context, source=source,
        target_path=spec["target_path"], sources=compiled_sources)


def compose_direct_feature_source(router, spec, context, *, package, name,
                                  original_requests, source_context=()):
    """Write the owned feature before asking about any inferred implementation."""
    from .construction_coverage import record_authored_source_calls
    from .token_budgeted_text import token_budgeted_text

    bindings = spec["bindings"]
    compile_spec = {**spec, "bindings": {
        "request_feature_entrypoint": bindings["request_feature_entrypoint"],
    }}
    # Keep the actual Fabric initializer ABI and target compiler. The planner's
    # private method names, UI protocol and callback selection are not an ABI.
    compile_context = {**context, "host_direct_feature_source": True}
    requirement = "\n".join(original_requests) or spec["requirement"]
    client = str(spec.get("side", "")).upper() == "CLIENT"
    payload = {
        "requested_gameplay": requirement,
        "implementation_focus_advisory": spec["requirement"],
        "mod_id": bindings.get("mod_id"),
        "project_content": json.loads(bindings.get("content_owner_classes_json") or "[]"),
        "package": package,
        "class": name,
        "initializer": "ClientModInitializer" if client else "ModInitializer",
        "target": context["target"],
        "target_api": _evidence(context, spec["requirement"],
                                target_path=spec["target_path"],
                                owner=package + "." + name, router=router,
                                feature_entrypoint=True),
        "project_dependencies": _read_materialized_context(
            context, target_path=spec["target_path"], source_context=source_context),
    }
    messages = [{"role": "system", "content": (
        "Write one complete Java compilation unit for the requested gameplay. "
        "Implement this unit's focus within the original request. Reuse the project's "
        "registered identifiers and classes. Omit inferred details that conflict with "
        "the request or available APIs. Do not duplicate another feature's work. "
        "Use the assigned package, class and Fabric initializer. Use the actual "
        "target APIs and project dependencies. Implement the simplest working "
        "gameplay flow, with server authority for world or inventory changes. "
        "Use helper methods or nested classes where useful. Do not emit a "
        "placeholder, fake functionality, external process or network code. "
        "Return the source only in the provided JSON field."
    )}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}]
    schema = {"type": "object", "properties": {"source": token_budgeted_text()},
              "required": ["source"], "additionalProperties": False}
    for attempt in range(3):
        answer = router.generate_structured_data(
            "coder", messages, data_name="direct_feature_source", parameters=schema)
        raw = answer.get("source") if isinstance(answer, Mapping) else None
        try:
            source = _only_java(raw)
            _verify_full_source(source, compile_spec, compile_context, package=package,
                                name=name, source_context=source_context)
        except (RuntimeError, ValueError) as exc:
            if attempt == 2:
                raise
            messages = [*messages[:2], {"role": "user", "content": json.dumps({
                "candidate": raw,
                "compiler_feedback": str(exc)[-12000:],
                "target_signatures": _diagnostic_api_evidence(context, raw, str(exc)),
                "request": "Correct this candidate without removing the requested gameplay.",
            }, ensure_ascii=False)}]
        else:
            record_authored_source_calls(context["project_root"], spec["target_path"],
                                         source, source_kind="direct")
            return source


def _required_entrypoint_bindings(spec: dict, behavior_specs) -> dict:
    client_side = str(spec.get("side", "")).upper() == "CLIENT"
    return {
        "required_registrations": [
            {"behavior_id": str(row["behavior_id"]),
             "method_name": "registerBehavior" + hashlib.sha256(
                 str(row["behavior_id"]).encode("utf-8")).hexdigest()[:20],
             "intent": row["intent"]}
            for row in behavior_specs
        ],
        "required_entrypoint": {
            "interface": ("net.fabricmc.api.ClientModInitializer" if client_side
                          else "net.fabricmc.api.ModInitializer"),
            "method": "onInitializeClient" if client_side else "onInitialize",
        },
    }


def compose_complete_source(router, spec: dict, context: dict, *, package: str, name: str,
                            owner: str, behaviors=(), source_context=()) -> str:
    """Historical import name; use the same checked host compiler."""
    from .construction_host_source import compose_host_java_source
    return compose_host_java_source(
        router, spec, context, package=package, name=name, owner=owner,
        behaviors=behaviors, source_context=source_context,
    )
