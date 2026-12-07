from __future__ import annotations

"""Fail-closed source/target checks for model-generated canonical Java candidates.

This deliberately validates only facts that the HOST can prove without guessing
Minecraft method signatures. Semantic/JDT/Gradle validation still owns correctness.
"""

import json
import re
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any


_LEGACY_YARN_26 = re.compile(
    r"\bnet\.minecraft\.(?:"
    r"client\.gui\.(?:screen|widget)(?:\.|\b)|"
    r"text\.(?:Text|MutableText)\b|"
    r"util\.(?:Identifier|WorldSavePath)\b|"
    r"server\.network\.(?:ServerPlayerEntity|ServerPlayNetworkHandler)\b|"
    r"entity\.effect\.(?:StatusEffect|StatusEffectInstance)\b"
    r")"
)
_REGISTRATION_SCREEN_BASE = re.compile(
    r"\bpublic\s+(?:final\s+)?class\s+\w+\s+extends\s+"
    r"(?:net\.minecraft\.client\.gui\.screens\.)?(?:Screen|HandledScreen)\b"
)


def _assert_source_presentation(source: str, bindings: Mapping[str, Any]) -> None:
    from .java_region_parser import _name, _parse, _walk_named

    records = json.loads(bindings["source_platform_records_json"])
    from .source_presentation_kinds import is_hud_record
    requires_hud = any(is_hud_record(item["record"]) for item in records)
    if not records or "MMM:HOST_26_SCREEN_SHELL" in source:
        raise ValueError("SOURCE_PRESENTATION_IMPLEMENTATION_REQUIRED")
    raw, root = _parse(source)
    if root.has_error:
        raise ValueError("SOURCE_PRESENTATION_JAVA_SYNTAX_INVALID")
    nodes = tuple(_walk_named(root))
    owner = bindings["source_presentation_entrypoint"].rsplit(".", 1)[-1]
    classes = defaultdict(list)
    methods = defaultdict(list)
    for node in nodes:
        if node.type == "class_declaration":
            classes[_name(node, raw)].append(node)
        elif node.type == "method_declaration":
            methods[_name(node, raw)].append(node)

    def enclosing_class(node):
        while node is not None:
            if node.type == "class_declaration":
                return node
            node = node.parent
        return None

    def reachable_nodes(node):
        """Walk executed syntax, not unrelated declarations or dead branches.

        Lambda/method-reference bodies are deferred; only an external
        registration call can expose them to the client lifecycle.
        """
        if node is None:
            return
        yield node
        kind = node.type
        if kind in {"class_declaration", "method_declaration", "constructor_declaration",
                    "lambda_expression", "method_reference", "class_body"}:
            return
        if kind == "if_statement":
            condition = node.child_by_field_name("condition")
            literal = condition.text.decode().strip("() \t\r\n") if condition else ""
            yield from reachable_nodes(condition)
            if literal != "false":
                yield from reachable_nodes(node.child_by_field_name("consequence"))
            if literal != "true":
                yield from reachable_nodes(node.child_by_field_name("alternative"))
            return
        if kind in {"while_statement", "for_statement"}:
            condition = node.child_by_field_name("condition")
            if condition is not None and condition.text.decode().strip("() \t\r\n") == "false":
                yield from reachable_nodes(node.child_by_field_name("init"))
                return
        for child in node.named_children:
            yield from reachable_nodes(child)
            if kind == "block" and child.type in {"return_statement", "throw_statement",
                                                  "break_statement", "continue_statement"}:
                break

    def unique_class(name):
        matches = classes.get(name, ())
        return matches[0] if len(matches) == 1 else None

    def local_methods(node, receiver, name, arity=None):
        if receiver in (None, "this"):
            current = enclosing_class(node)
            while current is not None:
                candidates = [method for method in methods.get(name, ())
                              if enclosing_class(method) == current]
                if candidates:
                    break
                current = enclosing_class(current.parent)
            else:
                candidates = []
        else:
            current = unique_class(receiver)
            candidates = [method for method in methods.get(name, ())
                          if current is not None and enclosing_class(method) == current]
        if arity is not None:
            candidates = [method for method in candidates
                          if len(method.child_by_field_name("parameters").named_children) == arity
                          or any(p.type == "spread_parameter" for p in
                                 method.child_by_field_name("parameters").named_children)]
        return candidates

    registrations = {"register", "registerKeyBinding", "addFirst", "addLast",
                     "attachElementBefore", "attachElementAfter", "setScreen"}
    owning_class = unique_class(owner)
    startup = next((node for node in owning_class.child_by_field_name("body").named_children
                    if node.type == "method_declaration" and _name(node, raw) == "onInitializeClient"),
                   None) if owning_class is not None else None
    reachable = []
    registered = []
    hud_reachable = []
    hud_registered = []
    hud_registry = "net.fabricmc.fabric.api.client.rendering.v1.hud.HudElementRegistry"
    hud_imported = any(
        node.type == "import_declaration"
        and node.text.decode().strip() == "import " + hud_registry + ";"
        for node in root.named_children
    )
    hud_registration_methods = {"addFirst", "addLast", "attachElementBefore", "attachElementAfter"}
    active_hud = False
    # Queue bodies, not entire classes. Only a constructed, registered UI
    # object's render lifecycle is admitted from a deferred client hook.
    pending = [(startup.child_by_field_name("body"), False, False)] if startup is not None else []
    visited = set()
    active_render_methods = {"render", "renderBackground", "extractRenderState",
                             "init", "tick", "onClose", "removed"}

    def enqueue_class(name, *, activated=False):
        cls = unique_class(name)
        if cls is None:
            return
        for member in cls.child_by_field_name("body").named_children:
            if (member.type == "constructor_declaration"
                    or activated and member.type == "method_declaration"
                    and _name(member, raw) in active_render_methods):
                pending.append((member.child_by_field_name("body"), False, active_hud))

    def enclosing_callable(node):
        while node is not None:
            if node.type in {"method_declaration", "constructor_declaration",
                             "lambda_expression"}:
                return node
            node = node.parent
        return None

    def field_values(cls, name):
        if cls is None:
            return []
        values = []
        for member in cls.child_by_field_name("body").named_children:
            if member.type != "field_declaration":
                continue
            for declarator in member.named_children:
                if declarator.type != "variable_declarator":
                    continue
                target = declarator.child_by_field_name("name")
                value = declarator.child_by_field_name("value")
                if target is not None and target.text == name and value is not None:
                    values.append(value)
        return values

    def scope_contains(declaration, use):
        parent = declaration.parent
        while parent is not None:
            if parent.type in {"block", "for_statement", "enhanced_for_statement",
                               "catch_clause", "lambda_expression"}:
                return parent.start_byte <= use.start_byte < parent.end_byte
            if parent.type in {"method_declaration", "constructor_declaration", "class_body"}:
                break
            parent = parent.parent
        return False

    def reaching_values(node):
        # Resolve local variables in the current callable and lexical scope.
        # A same-name local from another method cannot supply a screen value.
        # Only a reachable assignment BEFORE this use may replace its value.
        callable_node = enclosing_callable(node)
        cls = enclosing_class(node)
        if node.type == "field_access":
            field = node.child_by_field_name("field")
            receiver = node.child_by_field_name("object")
            if field is None or receiver is None:
                return []
            if receiver.text == b"this":
                return field_values(cls, field.text)
            owner_class = unique_class(receiver.text.decode())
            return field_values(owner_class, field.text)
        name = node.text
        if callable_node is None:
            return field_values(cls, name)
        body = callable_node.child_by_field_name("body")
        candidates = []
        declarations = []
        for item in reachable_nodes(body):
            if item.start_byte >= node.start_byte:
                continue
            if item.type == "variable_declarator":
                target = item.child_by_field_name("name")
                if target is not None and target.text == name and scope_contains(item, node):
                    declarations.append(item)
            elif item.type == "enhanced_for_statement":
                target = item.child_by_field_name("name")
                loop_body = item.child_by_field_name("body")
                if (target is not None and target.text == name and loop_body is not None
                        and loop_body.start_byte <= node.start_byte < loop_body.end_byte):
                    declarations.append(item)
        if declarations:
            declaration = max(declarations, key=lambda item: item.start_byte)
            initial = declaration.child_by_field_name("value")
            if initial is not None:
                candidates.append(initial)
            lower = (declaration.child_by_field_name("body").start_byte
                     if declaration.type == "enhanced_for_statement" else declaration.end_byte)
        else:
            parameters = callable_node.child_by_field_name("parameters")
            if parameters is not None:
                for param in parameters.named_children:
                    target = param.child_by_field_name("name")
                    if (target is not None and target.text == name) or (
                            param.type == "identifier" and param.text == name):
                        return []
            candidates = field_values(cls, name)
            lower = body.start_byte if body is not None else node.start_byte

        for item in reachable_nodes(body):
            if item.type != "assignment_expression" or not lower <= item.start_byte < node.start_byte:
                continue
            target = item.child_by_field_name("left")
            value = item.child_by_field_name("right")
            if target is None or target.type != "identifier" or target.text != name or value is None:
                continue
            # A conditional write may replace the previous value. Require
            # both possible definitions to be live, rather than selecting a
            # convenient historical assignment from a branch or loop.
            parent = item.parent
            conditional = False
            while parent is not None and parent != body:
                if parent.type in {"if_statement", "for_statement", "enhanced_for_statement",
                                   "while_statement", "do_statement", "switch_expression",
                                   "try_statement", "catch_clause"}:
                    conditional = True
                    break
                parent = parent.parent
            if conditional:
                candidates.append(value)
            else:
                candidates = [value]
        return candidates

    def activate_value(value, seen=frozenset()):
        """Follow a published screen/factory value, not incidental allocations."""
        if value is None or value.id in seen:
            return
        seen = seen | {value.id}
        if value.type == "object_creation_expression":
            type_node = value.child_by_field_name("type")
            if type_node is not None:
                enqueue_class(type_node.text.decode().rsplit(".", 1)[-1], activated=True)
        elif value.type == "lambda_expression":
            pending.append((value.child_by_field_name("body"), True, active_hud))
        elif value.type == "method_reference":
            # The constructor token 'new' is anonymous in tree-sitter.
            pieces = value.text.decode().split("::", 1)
            if len(pieces) == 2:
                receiver, method = (piece.strip() for piece in pieces)
                if method == "new":
                    enqueue_class(receiver.rsplit(".", 1)[-1], activated=True)
                else:
                    for target in local_methods(value, receiver, method):
                        pending.append((target.child_by_field_name("body"), True, active_hud))
        elif value.type in {"identifier", "field_access"}:
            for definition in reaching_values(value):
                activate_value(definition, seen)
        elif value.type == "method_invocation":
            receiver = value.child_by_field_name("object")
            args = value.child_by_field_name("arguments")
            for target in local_methods(value, receiver.text.decode() if receiver else None,
                                        _name(value, raw), len(args.named_children) if args else 0):
                pending.append((target.child_by_field_name("body"), True, active_hud))
        elif value.type in {"parenthesized_expression", "cast_expression", "ternary_expression"}:
            if value.type == "ternary_expression":
                condition = value.child_by_field_name("condition")
                literal = condition.text.decode().strip("() \\t\\r\\n") if condition else ""
                if literal != "false":
                    activate_value(value.child_by_field_name("consequence"), seen)
                if literal != "true":
                    activate_value(value.child_by_field_name("alternative"), seen)
            else:
                for child in value.named_children:
                    activate_value(child, seen)

    while pending:
        unit, factory, active_hud = pending.pop()
        if unit is None or (unit.id, factory, active_hud) in visited:
            continue
        visited.add((unit.id, factory, active_hud))
        if factory and unit.type != "block":
            activate_value(unit)
        for node in reachable_nodes(unit):
            if factory and node.type == "return_statement":
                for value in node.named_children:
                    activate_value(value)
            if node.type == "method_invocation":
                name = _name(node, raw)
                receiver = node.child_by_field_name("object")
                receiver_text = receiver.text.decode() if receiver is not None else None
                args = node.child_by_field_name("arguments")
                arguments = args.named_children if args is not None else ()
                called = local_methods(node, receiver_text, name, len(arguments))
                reachable.append(node)
                if active_hud:
                    hud_reachable.append(node)
                for method in called:
                    pending.append((method.child_by_field_name("body"), False, active_hud))
                if (name in registrations and not called and receiver_text is not None
                        and receiver_text != "this" and receiver_text not in classes):
                    registered.append(node)
                    is_hud_hook = (name in hud_registration_methods
                                   and (receiver_text == hud_registry or
                                        receiver_text == "HudElementRegistry" and hud_imported))
                    if is_hud_hook:
                        hud_registered.append(node)
                    previous_hud = active_hud
                    active_hud = is_hud_hook or active_hud
                    for argument in arguments:
                        activate_value(argument)
                    active_hud = previous_hud
            elif node.type == "object_creation_expression":
                type_node = node.child_by_field_name("type")
                if type_node is not None:
                    # Its constructor executes, but render/tick do not until
                    # the actual screen or factory escapes to the client hook.
                    enqueue_class(type_node.text.decode().rsplit(".", 1)[-1])
    if not registered:
        raise ValueError("SOURCE_PRESENTATION_CLIENT_HOOK_REQUIRED")
    if requires_hud and not hud_registered:
        raise ValueError("SOURCE_PRESENTATION_HUD_HOOK_REQUIRED")
    endpoints = json.loads(bindings.get("source_presentation_delivery_json") or "[]")
    if endpoints:
        from .source_ui_delivery_verification import verify_named_ui_consumers
        verify_named_ui_consumers(raw, root, reachable, endpoints,
                                  enclosing_class=enclosing_class,
                                  reaching_values=reaching_values,
                                  local_methods=local_methods,
                                  reachable_nodes=reachable_nodes)
    # A split cross-side asset also promises server-backed presentation,
    # regardless of whether the worksheet classified it as a registry or
    # a displayed_state. Its rendering path must actually read live values.
    from .source_platform_partitions import validate_partition
    split_live = False
    for item in records:
        partition = item.get("source_partition")
        if partition is None:
            continue
        if partition.get("side") != "CLIENT":
            raise ValueError("SOURCE_PRESENTATION_PARTITION_SIDE_MISMATCH")
        plan = {key: value for key, value in partition.items() if key != "side"}
        validate_partition(item["record"], plan)
        read_bindings = plan.get("read_bindings")
        if read_bindings is None:
            split_live |= "COMMON_CLIENT" in plan["routes"]
        else:
            split_live |= any(atom["mode"] in {"snapshot", "unresolved"}
                              for atom in read_bindings["atoms"].values())
    if not requires_hud and not split_live and not any(item["record_ref"].startswith(
            "resources_and_ui.displayed_state[") for item in records):
        return

    imports = {}
    for item in root.named_children:
        if item.type == "import_declaration":
            match = re.fullmatch(r"import\s+([\w.$]+)\s*;", item.text.decode().strip())
            if match:
                name = match.group(1)
                imports[name.rsplit(".", 1)[-1]] = name
    jdk_value_owners = {"String", "Integer", "Long", "Double", "Float", "Boolean",
                        "Byte", "Short", "Character", "Math", "StrictMath",
                        "System", "Object", "StringBuilder", "StringBuffer"}

    def reads_value(node, seen=frozenset()):
        if node is None:
            return False
        if node.type == "ternary_expression":
            condition = node.child_by_field_name("condition")
            literal = condition.text.decode().strip("() \t\r\n") if condition else ""
            if literal == "true":
                return reads_value(node.child_by_field_name("consequence"), seen)
            if literal == "false":
                return reads_value(node.child_by_field_name("alternative"), seen)
            return any(reads_value(child, seen) for child in node.named_children)
        if node.type in {"identifier", "field_access"}:
            key = ("value", node.id)
            values = reaching_values(node)
            return bool(values) and key not in seen and all(
                reads_value(value, seen | {key}) for value in values
            )
        if node.type == "method_invocation":
            method = _name(node, raw)
            receiver = node.child_by_field_name("object")
            receiver_text = receiver.text.decode() if receiver is not None else None
            arguments = node.child_by_field_name("arguments")
            if method in {"literal", "translatable", "of", "format", "valueOf", "toString"}:
                return (reads_value(receiver, seen) or reads_value(arguments, seen))
            local = receiver_text in (None, "this") or receiver_text in classes
            if not local:
                # Calls to ordinary allocation/formatting/diagnostic helpers
                # are not by themselves a live observation. External source
                # methods still need actual target compilation; this is only
                # a structural dataflow proof.
                if method in {"hashCode", "random", "currentTimeMillis", "nanoTime",
                              "println", "print", "log", "debug"}:
                    return False
                from .java_effect_receivers import receiver_base
                base = receiver_base(receiver)
                if base is not None:
                    base_name = base.text.decode()
                    resolved = imports.get(base_name, base_name)
                    if (receiver_text.startswith(("java.", "javax."))
                            or resolved.startswith(("java.", "javax."))
                            or base_name in jdk_value_owners and base_name not in imports):
                        return reads_value(arguments, seen)
                    if base.type in {"object_creation_expression", "string_literal",
                                     "array_creation_expression"}:
                        return reads_value(arguments, seen)
                    if base.type == "identifier":
                        definitions = reaching_values(base)
                        if definitions:
                            return (all(reads_value(value, seen) for value in definitions)
                                    or reads_value(arguments, seen))
                return True
            called = local_methods(node, receiver_text, method,
                                   len(arguments.named_children) if arguments else 0)
            key = ("method", tuple(body.id for body in called))
            if not called or key in seen:
                return False
            returns = [result for body in called
                       for statement in reachable_nodes(body.child_by_field_name("body"))
                       if statement.type == "return_statement"
                       for result in statement.named_children]
            return bool(returns) and all(reads_value(result, seen | {key}) for result in returns)
        return any(reads_value(child, seen) for child in node.named_children)

    text_draws = {"text", "drawString", "drawText", "drawCenteredString", "centeredText", "drawTextWithShadow"}
    def renders_live_value(calls, *, hud=False):
        for node in calls:
            name = _name(node, raw)
            args = node.child_by_field_name("arguments").named_children
            displayed = (args[1:2] if name in text_draws
                         else args[:1] if name == "setMessage" and not hud
                         else args if name in {"fill", "blit", "blitSprite"} and not hud else ())
            if any(reads_value(value) for value in displayed):
                return True
        return False

    if requires_hud and not renders_live_value(hud_reachable, hud=True):
        raise ValueError("SOURCE_PRESENTATION_HUD_LIVE_VALUE_REQUIRED")
    if not renders_live_value(reachable):
        raise ValueError("SOURCE_PRESENTATION_LIVE_VALUE_REQUIRED")


def assert_canonical_java_target(source: str, spec: Mapping[str, Any]) -> None:
    """Reject known epoch/source-set violations *before* writing candidate files."""
    if not isinstance(source, str):
        raise ValueError("CANONICAL_SOURCE_TEXT_REQUIRED")
    bindings = spec.get("bindings")
    if not isinstance(bindings, Mapping):
        raise ValueError("CANONICAL_SOURCE_TARGET_BINDINGS_REQUIRED")
    if bindings.get("source_presentation_entrypoint"):
        _assert_source_presentation(source, bindings)
    version = str(bindings.get("minecraft_version") or "")
    side = str(spec.get("side") or "").upper()
    leaf = str(spec.get("leaf_id") or "")
    target_path = str(spec.get("target_path") or "").replace("\\", "/")
    if not version.startswith("26."):
        return

    # These are Yarn symbols, not 26.1+ Mojang names. No string-based remap:
    # signatures and Fabric API registration conventions change with the epoch.
    # Strip comments and Java string literals, leaving only candidate code.
    without_comments = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.S)
    without_strings = re.sub(r'"(?:\\.|[^"\\])*"', '""', without_comments)
    match = _LEGACY_YARN_26.search(without_strings)
    if match is not None:
        raise ValueError(
            f"CANONICAL_MOJANG_API_REQUIRED: leaf={leaf} target={version}; "
            f"obsolete Yarn symbol {match.group(0)!r}; reject candidate before Gradle"
        )

    if side == "CLIENT":
        if not target_path.startswith("src/client/java/"):
            raise ValueError(
                f"CANONICAL_CLIENT_SOURCE_SET_REQUIRED: leaf={leaf}; "
                f"target={target_path!r} must be under src/client/java/"
            )
        if leaf == "minecraft/screen/registration" and _REGISTRATION_SCREEN_BASE.search(
            without_strings
        ):
            raise ValueError(
                "CANONICAL_SCREEN_REGISTRATION_CLASS_INVALID: registration "
                "initializer must not be a Screen subclass; implement screen "
                "UI separately with verified constructor and client API"
            )



def assert_canonical_client_source_set(project_root: str | Path, spec: Mapping[str, Any]) -> None:
    """Require the official split-client Gradle contract before a 26.1 model call."""
    bindings = spec.get("bindings")
    if not isinstance(bindings, Mapping):
        raise ValueError("CANONICAL_SOURCE_TARGET_BINDINGS_REQUIRED")
    version = str(bindings.get("minecraft_version") or "")
    if not version.startswith("26.") or str(spec.get("side") or "").upper() != "CLIENT":
        return
    root = Path(project_root).expanduser().resolve()
    build = root / "build.gradle"
    if not build.is_file() or build.is_symlink():
        raise ValueError("CANONICAL_CLIENT_BUILD_GRADLE_REQUIRED")
    script = build.read_text(encoding="utf-8")
    if ("splitEnvironmentSourceSets" not in script or
            "sourceSets.client" not in script):
        raise ValueError(
            "CANONICAL_CLIENT_GRADLE_SOURCE_SET_MISSING: Minecraft 26.1+ "
            "GUI requires loom.splitEnvironmentSourceSets() and "
            "the client sourceSet in loom.mods before source generation"
        )


def retire_owned_legacy_client_candidate(
    project_root: str | Path, spec: Mapping[str, Any]
) -> str | None:
    """Discard only the exact former main-source location of a moved GUI candidate.

    A successful new client candidate may otherwise coexist with stale invalid
    Yarn source in main on resume and fail every later compileJava invocation.
    Never remove arbitrary user files or an unproven candidate identity.
    """
    bindings = spec.get("bindings")
    if not isinstance(bindings, Mapping):
        return None
    if not str(bindings.get("minecraft_version") or "").startswith("26."):
        return None
    if str(spec.get("side") or "").upper() != "CLIENT":
        return None
    current = str(spec.get("target_path") or "").replace("\\", "/")
    if not current.startswith("src/client/java/") or "/client/generated/" not in current:
        return None
    name = str(bindings.get("class_name") or "")
    package = str(bindings.get("package_name") or "")
    if not name or not package:
        raise ValueError("CANONICAL_CLIENT_LEGACY_IDENTITY_MISSING")
    old_relative = current.replace("src/client/java/", "src/main/java/", 1)
    root = Path(project_root).expanduser().resolve()
    old = root / old_relative
    if not old.exists():
        return None
    if old.is_symlink() or not old.is_file() or not old.resolve().is_relative_to(root):
        raise ValueError("CANONICAL_CLIENT_LEGACY_PATH_UNSAFE")
    source = old.read_text(encoding="utf-8")
    package_match = re.search(
        r"(?m)^\s*package\s+([A-Za-z0-9_.]+)\s*;", source
    )
    class_match = re.search(
        r"\b(?:public\s+)?(?:final\s+)?class\s+([A-Za-z0-9_]+)\b", source
    )
    if (package_match is None or package_match.group(1) != package
            or class_match is None or class_match.group(1) != name):
        raise ValueError(
            "CANONICAL_CLIENT_LEGACY_SOURCE_CONFLICT: refusing to delete "
            f"unowned file {old_relative}"
        )
    old.unlink()
    return old_relative


__all__ = ["assert_canonical_java_target", "assert_canonical_client_source_set", "retire_owned_legacy_client_candidate"]
