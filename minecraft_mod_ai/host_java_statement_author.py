"""Java statement parsing and source-effect admission for typed member compilation."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from .java_region_parser import _parse, _text

_COMMENT_NODES = frozenset({"line_comment", "block_comment"})


def parse_one_java_statement(fragment: str) -> str:
    """Admit exactly ONE block-level Java statement, never other members.

    This uses the same tree-sitter-java grammar as the production source
    validator. Neither regex matching nor string suffix trimming can turn
    a method declaration into an authorized statement.
    """
    if not isinstance(fragment, str) or not fragment.strip():
        raise ValueError("JAVA_STATEMENT_REQUIRED")
    _, root = _parse("class MmmStatementFrame { void f() {\n" + fragment + "\n} }")
    owner = next((n for n in root.named_children if n.type == "class_declaration"), None)
    class_body = owner.child_by_field_name("body") if owner is not None else None
    methods = [n for n in class_body.named_children
               if n.type == "method_declaration"] if class_body is not None else []
    if len(methods) != 1:
        raise ValueError("JAVA_STATEMENT_HOST_METHOD_SCOPE")
    block = methods[0].child_by_field_name("body")
    statements = [n for n in block.named_children if n.type not in _COMMENT_NODES
                  ] if block is not None else []
    if len(statements) != 1:
        raise ValueError(
            f"JAVA_STATEMENT_ATOMICITY: expected one statement, got {len(statements)}")
    statement = statements[0]
    if statement.type in {
        "class_declaration", "interface_declaration", "enum_declaration",
        "record_declaration", "method_declaration",
        "import_declaration", "package_declaration", "module_declaration",
    }:
        raise ValueError("JAVA_STATEMENT_HOST_DECLARATION_OWNED")
    # The parser's statement starts after the wrapper. Accept whitespace and
    # source comments without interpreting or mutating user Java expressions.
    return fragment.strip()



def _statement_token_identity(fragment: str) -> tuple:
    """Normalize Java syntax, not text; comments/spacing are not progress.

    Literal values and receiver/member names remain part of the identity so
    genuinely distinct registrations are not collapsed into one effect.
    """
    raw, root = _parse("class MmmStatementIdentity { void f() {\n" + fragment + "\n} }")
    tokens = []

    def walk(node):
        if node.type in _COMMENT_NODES:
            return
        if not node.children:
            tokens.append((node.type, _text(raw, node)))
            return
        for child in node.children:
            walk(child)

    walk(root)
    return tuple(tokens)


def _reject_unverified_source_self_dispatch(fragment: str, frame: Mapping[str, Any]) -> None:
    """Never treat a generated source helper's name as a runtime action key.

    A dynamic dispatcher existing in a prerequisite class establishes only a
    Java method ABI.  It does NOT establish that the synthetic Java helper
    name is registered as a program action. The model used exactly this
    nonexistent key in production-logs (35) and repeated it as a no-op.
    """
    if not frame.get("host_single_source_record"):
        return
    from .java_region_parser import _name

    owner_raw, owner_root = _parse(
        "class MmmSourceOwner { " + frame["prefix"] + frame["suffix"] + " }"
    )
    owner = next((n for n in owner_root.named_children
                  if n.type == "class_declaration"), None)
    methods = [
        n for n in owner.child_by_field_name("body").named_children
        if n.type == "method_declaration"
    ] if owner is not None else []
    if len(methods) != 1:
        raise ValueError("SOURCE_PLATFORM_HOST_METHOD_UNRESOLVED")
    method_name = _name(methods[0], owner_raw)
    # Only a literal equal to this generated helper's *own* method identity
    # is recognized. Dynamic/nonliteral calls are not guessed or rewritten.
    raw, root = _parse(
        "class MmmSourceStatement { void f() {\n" + fragment + "\n} }"
    )
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "method_invocation":
            args = node.child_by_field_name("arguments")
            receiver = node.child_by_field_name("object")
            if receiver is not None and args is not None and args.named_children:
                first = args.named_children[0]
                if first.type == "string_literal":
                    try:
                        literal = json.loads(_text(raw, first))
                    except (ValueError, TypeError):
                        literal = None
                    if literal == method_name:
                        raise ValueError(
                            "SOURCE_PLATFORM_SELF_DISPATCH_UNVERIFIED: "
                            + str(frame["host_single_source_record"])
                            + " uses its own generated Java helper name as "
                              "an unregistered program action"
                        )
        pending.extend(node.named_children)


def _top_level_terminates_method(fragment: str) -> bool:
    """Stop after an unconditional, top-level return or throw.

    A return nested in an if/loop is conditional, so the caller may continue.
    The parser, not text prefix detection, owns the distinction.
    """
    _, root = _parse("class MmmStatementFrame { void f() {\n" + fragment + "\n} }")
    owner = next(n for n in root.named_children if n.type == "class_declaration")
    method = next(n for n in owner.child_by_field_name("body").named_children
                  if n.type == "method_declaration")
    statements = [n for n in method.child_by_field_name("body").named_children
                  if n.type not in _COMMENT_NODES]
    return len(statements) == 1 and statements[0].type in {
        "return_statement", "throw_statement",
    }


def _executable_effect(source: str, *, source_connection: bool = False,
                       owned_method_effect=None, transfer_only: bool = False,
                       owned_fields=(), effect_spans=None) -> bool:
    """Require an external mutation on a syntactically reachable path.

    Traversal is in statement order: a direct return/throw makes subsequent
    statements unreachable, and a literal-false branch cannot manufacture
    effect coverage. This is still necessary structural proof, not a playtest.
    """
    from .host_callback_body import _effect_operation
    from .java_effect_receivers import receiver_base

    wrapper = "class MmmEffectFrame { void f() {\n"
    raw, root = _parse(wrapper + source + "\n} }")
    offset = len(wrapper.encode("utf-8"))

    def mark(node, proven=True):
        if proven and effect_spans is not None:
            effect_spans.add((node.start_byte - offset, node.end_byte - offset))
        return proven, True
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    fields = set(owned_fields)
    if fields:
        from .java_region_parser import _walk_named
        for node in _walk_named(method):
            if node.type in {"variable_declarator", "enhanced_for_statement",
                             "catch_formal_parameter", "resource", "type_pattern"}:
                name = node.child_by_field_name("name")
                if name is not None:
                    fields.discard(_text(raw, name))

    def local_receiver(node, locally_allocated):
        base = receiver_base(node)
        return (base is not None and (base.type in {
                    "object_creation_expression", "array_creation_expression",
                } or (base.type == "identifier" and _text(raw, base) in locally_allocated)))

    # Track only reachable breaks to an enclosing label. A label's identifier
    # is not its executable body, and a labelled break is not a method return.
    active_labels = {}
    def visit(node, locally_allocated):
        """Return (effect_possible, path_can_continue)."""
        if node is None:
            return False, True
        kind = node.type
        if kind in {"class_body", "lambda_expression",
                    "method_declaration", "class_declaration"}:
            return False, True
        if kind in {"return_statement", "throw_statement",
                    "break_statement", "continue_statement"}:
            if kind == "break_statement":
                labels = [n for n in node.named_children if n.type == "identifier"]
                if labels:
                    label = _text(raw, labels[0])
                    if label in active_labels:
                        active_labels[label] = True
            return False, False
        if kind == "block":
            possible = False
            for child in node.named_children:
                if child.type in _COMMENT_NODES:
                    continue
                effect, continues = visit(child, locally_allocated)
                possible = possible or effect
                if not continues:
                    return possible, False
            return possible, True
        if kind == "local_variable_declaration":
            # A fresh local object is not itself a Minecraft/world mutation.
            # Changing only that object cannot discharge a gameplay effect.
            for child in node.named_children:
                if child.type != "variable_declarator":
                    continue
                name, value = (child.child_by_field_name("name"),
                               child.child_by_field_name("value"))
                if name is None:
                    continue
                identifier = _text(raw, name)
                if (value is not None and
                        local_receiver(value, locally_allocated)):
                    locally_allocated.add(identifier)
                else:
                    locally_allocated.discard(identifier)
            return False, True
        if kind == "if_statement":
            condition = node.child_by_field_name("condition")
            literal = _text(raw, condition).strip("() \t\r\n") if condition else ""
            then = node.child_by_field_name("consequence")
            alternate = node.child_by_field_name("alternative")
            if literal == "true":
                return visit(then, locally_allocated)
            if literal == "false":
                return visit(alternate, locally_allocated)
            yes_state, no_state = set(locally_allocated), set(locally_allocated)
            yes = visit(then, yes_state)
            no = visit(alternate, no_state)
            # A local allocation on either continuing path is not a proven
            # external owner. Preserve the conservative origin across joins.
            locally_allocated.clear()
            if yes[1]:
                locally_allocated.update(yes_state)
            if no[1]:
                locally_allocated.update(no_state)
            return yes[0] or no[0], yes[1] or no[1]
        if kind == "labeled_statement":
            children = [n for n in node.named_children if n.type not in _COMMENT_NODES]
            if len(children) < 2 or children[0].type != "identifier":
                return False, True
            label = _text(raw, children[0])
            active_labels[label] = False
            effect, continues = visit(children[-1], locally_allocated)
            broke = active_labels.pop(label)
            return effect, continues or broke
        if kind == "else_clause":
            for child in node.named_children:
                return visit(child, locally_allocated)
            return False, True
        if kind in {"while_statement", "for_statement", "enhanced_for_statement",
                    "do_statement"}:
            condition = node.child_by_field_name("condition")
            literal = _text(raw, condition).strip("() \t\r\n") if condition else ""
            loop_state = set(locally_allocated)
            initial_effect = False
            if kind == "for_statement":
                init = node.child_by_field_name("init")
                if init is not None:
                    initial_effect, _ = visit(init, loop_state)
            if kind != "do_statement" and literal == "false":
                return initial_effect, True
            effect, _continues = visit(node.child_by_field_name("body"), loop_state)
            # The loop may run zero times or change the receiver's origin.
            # Retain possible local origins instead of treating them as a
            # proven external owner after a conditional allocation.
            locally_allocated.update(loop_state)
            return initial_effect or effect, True
        if kind == "expression_statement" and node.named_children:
            expression = node.named_children[0]
            if expression.type == "assignment_expression":
                left = expression.child_by_field_name("left")
                right = expression.child_by_field_name("right")
                if left is not None and left.type == "identifier":
                    identifier = _text(raw, left)
                    if (right is not None and
                            local_receiver(right, locally_allocated)):
                        locally_allocated.add(identifier)
                    else:
                        locally_allocated.discard(identifier)
            if expression.type == "method_invocation":
                receiver = expression.child_by_field_name("object")
                if owned_method_effect is not None:
                    method = expression.child_by_field_name("name")
                    args = expression.child_by_field_name("arguments")
                    # A call to an owner-local helper has an effect only if
                    # its actual implementation has a reachable effect.
                    resolved = owned_method_effect(
                        _text(raw, receiver) if receiver is not None else None,
                        _text(raw, method) if method is not None else "",
                        len(args.named_children) if args is not None else 0)
                    if resolved is not None:
                        return mark(node, resolved)
                if local_receiver(receiver, locally_allocated):
                    # If it matters to the game, the new value must still be
                    # passed to an external owner via a separate observable call.
                    return False, True
            if expression.type == "assignment_expression":
                target = expression.child_by_field_name("left")
                if target is not None and target.type == "identifier" and _text(raw, target) in fields:
                    return mark(node)
                if target is not None and local_receiver(target, locally_allocated):
                    return False, True
            operation = {"method_invocation": "call",
                         "assignment_expression": "assign"}.get(expression.type)
            if operation and _effect_operation(operation, _text(raw, node)):
                if transfer_only and operation == "call":
                    method = expression.child_by_field_name("name")
                    receiver = expression.child_by_field_name("object")
                    args = expression.child_by_field_name("arguments")
                    name = _text(raw, method) if method is not None else ""
                    if (receiver is None or _text(raw, receiver) == "this"
                            or args is None or not args.named_children
                            or name.startswith(("register", "bind", "attach", "install"))):
                        return False, True
                if transfer_only and operation == "assign":
                    target = expression.child_by_field_name("left")
                    if target is None or target.type not in {"field_access", "array_access"}:
                        return False, True
                if not source_connection:
                    return mark(node)
                if operation == "assign":
                    target = expression.child_by_field_name("left")
                    if (target is not None and target.type in {"field_access", "array_access"}
                            and not local_receiver(target, locally_allocated)):
                        return mark(node)
                else:
                    method = expression.child_by_field_name("name")
                    receiver = expression.child_by_field_name("object")
                    name = _text(raw, method) if method is not None else ""
                    # A source-owned registration/data/UI job requires an
                    # observable binding operation. Generic lifecycle or
                    # dispatch calls are not evidence that its separate
                    # worksheet record has been implemented.
                    if (name.startswith(("register", "bind", "attach", "add",
                                          "put", "set", "write", "store",
                                          "persist", "publish", "draw", "install"))
                            and receiver is not None
                            and _text(raw, receiver) != "this"
                            and receiver.type != "object_creation_expression"):
                        return mark(node)
            if (expression.type == "update_expression"
                    and expression.named_children
                    and expression.named_children[0].type in {"field_access", "array_access"}):
                return mark(node, not local_receiver(expression.named_children[0], locally_allocated))
            return False, True

        possible = False
        for child in node.named_children:
            effect, _continues = visit(child, set(locally_allocated))
            possible = possible or effect
        return possible, True

    return visit(method.child_by_field_name("body"), set())[0]




def reachable_effect_spans(body: str, **kwargs) -> set[tuple[int, int]]:
    """Byte ranges of the same reachable external effects used for admission."""
    spans: set[tuple[int, int]] = set()
    _executable_effect(body, effect_spans=spans, **kwargs)
    return spans


def _validate_verified_prerequisite_calls(
    source: str, declarations: Sequence[Mapping[str, Any]],
    *, source_connection: bool = False,
) -> None:
    """Reject nonexistent calls on materialized prerequisite owner classes.

    A generated Java source can be syntactically valid while invoking methods
    that the host itself just materialized *without* those members.  Check
    their actual declaration catalogue before a compiler-repair model can
    repeatedly invent the same missing accessor.  This is not a substitute
    for javac overload/type checking or gameplay verification.
    """
    import re

    available: dict[str, set[str]] = {}
    ambiguous: set[str] = set()
    typed_actions: dict[str, set[str]] = {}
    ambiguous_typed_names: set[str] = set()
    for record in declarations:
        if not isinstance(record, Mapping):
            continue
        for owner in record.get("types", ()):
            if not isinstance(owner, Mapping):
                continue
            qualified = owner.get("owner")
            members = owner.get("members")
            if not isinstance(qualified, str) or not isinstance(members, (list, tuple)):
                continue
            names: set[str] = set()
            for signature in members:
                if not isinstance(signature, str) or "(" not in signature:
                    continue
                before = signature.split("(", 1)[0].strip()
                found = re.search(r"([A-Za-z_$][\w$]*)\s*$", before)
                if found:
                    names.add(found.group(1))
            if not names:
                continue
            available.setdefault(qualified, set()).update(names)
            simple = qualified.rsplit(".", 1)[-1]
            if simple in available and available[simple] is not available[qualified]:
                ambiguous.add(simple)
            else:
                available[simple] = available[qualified]
            registered_ids = owner.get("verified_dispatch_ids")
            if isinstance(registered_ids, list) and all(
                    isinstance(item, str) for item in registered_ids):
                ids = set(registered_ids)
                typed_actions[qualified] = ids
                if simple in typed_actions and typed_actions[simple] != ids:
                    ambiguous_typed_names.add(simple)
                else:
                    typed_actions[simple] = ids
    for name in ambiguous:
        available.pop(name, None)
    for name in ambiguous_typed_names | ambiguous:
        typed_actions.pop(name, None)
    if not available:
        return

    prefix = "class MmmVerifiedPrerequisiteFrame {\n"
    raw, root = _parse(prefix + source + "\n}")
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "method_invocation":
            receiver = node.child_by_field_name("object")
            method = node.child_by_field_name("name")
            if receiver is not None and method is not None:
                owner_name = _text(raw, receiver)
                allowed = available.get(owner_name)
                if allowed is not None:
                    member_name = _text(raw, method)
                    if member_name not in allowed:
                        error = ValueError(
                            "HOST_PREREQUISITE_METHOD_UNVERIFIED: "
                            + owner_name + "." + member_name
                            + " absent from materialized declarations; methods on this owner: "
                            + ", ".join(sorted(allowed)))
                        # The rejecting parser identifies the exact call receiver.
                        # A member author can use this to recover an existing local ABI.
                        args = node.child_by_field_name("arguments")
                        arity = sum(child.type not in _COMMENT_NODES for child in args.named_children)
                        error.prerequisite_call = (
                            member_name, arity, receiver.start_byte - len(prefix),
                            receiver.end_byte - len(prefix),
                        )
                        raise error
                    valid_ids = typed_actions.get(owner_name)
                    if member_name == "invoke" and valid_ids is not None:
                        args = node.child_by_field_name("arguments")
                        first = (args.named_children[0]
                                 if args is not None and args.named_children else None)
                        if first is None or first.type != "string_literal":
                            if source_connection:
                                raise ValueError(
                                    "HOST_TYPED_PLAN_ACTION_ID_UNVERIFIED: "
                                    + owner_name + ".invoke requires an exact "
                                      "source-owned action key")
                        else:
                            try:
                                action_id = json.loads(_text(raw, first))
                            except (ValueError, TypeError):
                                action_id = None
                            if action_id not in valid_ids:
                                raise ValueError(
                                    "HOST_TYPED_PLAN_ACTION_UNREGISTERED: "
                                    + repr(action_id)
                                    + " absent from the materialized typed-plan dispatch")
        pending.extend(node.named_children)

def author_java_callback_statements(router, messages, *, data_name, frame,
                                    require_effect=True, typed_compiler=None,
                                    owner=None, purpose=None, declarations=(), class_headers=None):
    """Compatibility import for a checked typed member, never raw statements."""
    if typed_compiler is None or not owner or not purpose:
        raise ValueError("CONSTRUCTION_TYPED_MEMBER_CONTEXT_REQUIRED")
    return typed_compiler.author(router, messages, data_name=data_name,
        frame=frame, owner=owner, purpose=purpose, require_effect=require_effect,
        declarations=declarations, class_headers=class_headers)
