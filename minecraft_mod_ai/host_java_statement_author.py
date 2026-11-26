"""Host-owned statement AST authoring for Fabric callback implementations.

The small coder never authors a method declaration or compilation unit. It
chooses one Java statement at a time through a closed native JSON schema. The
host parses every statement with Tree-sitter, assembles the fixed signature and
checks typed state access before returning to the existing javac admission.
This deliberately replaces the free-form JSON 'implementation' blob for
request-feature callback handlers, not the entire Java toolchain.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from .construction_source_repair import validate_generated_java_source
from .java_region_parser import _parse, _text

_STATEMENT_SCHEMA = {
    "type": "object",
    "properties": {
        # Empty is a terminal marker; source never contains this sentinel.
        "statement": {"type": "string", "maxLength": 2048},
    },
    "required": ["statement"],
    "additionalProperties": False,
}
_MAX_MEMBER_STATEMENTS = 32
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
                       owned_method_effect=None, transfer_only: bool = False) -> bool:
    """Require an external mutation on a syntactically reachable path.

    Traversal is in statement order: a direct return/throw makes subsequent
    statements unreachable, and a literal-false branch cannot manufacture
    effect coverage. This is still necessary structural proof, not a playtest.
    """
    from .host_callback_body import _effect_operation
    from .java_effect_receivers import receiver_base

    raw, root = _parse("class MmmEffectFrame { void f() {\n" + source + "\n} }")
    method = root.named_children[0].child_by_field_name("body").named_children[0]

    def local_receiver(node, locally_allocated):
        base = receiver_base(node)
        return (base is not None and (base.type in {
                    "object_creation_expression", "array_creation_expression",
                } or (base.type == "identifier" and _text(raw, base) in locally_allocated)))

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
        if kind in {"else_clause", "labeled_statement"}:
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
                        return resolved, True
                if local_receiver(receiver, locally_allocated):
                    # If it matters to the game, the new value must still be
                    # passed to an external owner via a separate observable call.
                    return False, True
            if expression.type == "assignment_expression":
                target = expression.child_by_field_name("left")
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
                    return True, True
                if operation == "assign":
                    target = expression.child_by_field_name("left")
                    if (target is not None and target.type in {"field_access", "array_access"}
                            and not local_receiver(target, locally_allocated)):
                        return True, True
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
                        return True, True
            if (expression.type == "update_expression"
                    and expression.named_children
                    and expression.named_children[0].type in {"field_access", "array_access"}):
                return not local_receiver(expression.named_children[0], locally_allocated), True
            return False, True

        possible = False
        for child in node.named_children:
            effect, _continues = visit(child, set(locally_allocated))
            possible = possible or effect
        return possible, True

    return visit(method.child_by_field_name("body"), set())[0]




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

    raw, root = _parse("class MmmVerifiedPrerequisiteFrame {\n" + source + "\n}")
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
                        raise ValueError(
                            "HOST_PREREQUISITE_METHOD_UNVERIFIED: "
                            + owner_name + "." + member_name
                            + " absent from materialized declarations")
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

def author_java_callback_statements(
    router: Any,
    messages: Sequence[Mapping[str, Any]],
    *,
    data_name: str,
    frame: Mapping[str, Any],
    require_effect: bool,
) -> str:
    """Generate a bounded AST statement sequence with a durable journal.

    Every source statement has a separate closed schema and checkpoint. A bad
    fragment receives ONE grammar-guided correction rather than replaying a
    complete invalid method with ever more project source.
    """
    from .construction_journal import JournaledConstructionRouter
    if (isinstance(router, JournaledConstructionRouter)
            and frame.get("host_single_source_record")
            and callable(getattr(router.router, "generate_java_source", None))):
        from .host_java_member_escalation import journaled_source_member_transaction
        return journaled_source_member_transaction(
            router, messages, data_name=data_name, frame=frame,
            require_effect=require_effect)

    # A compound consumer already has concrete upstream values. Do not ask
    # a small decoder to re-author those values one arbitrary Java statement
    # at a time. The host materializes the reader inputs, then the complete
    # member path checks the real downstream effect before publication.
    if frame.get("host_source_input_bindings"):
        from .host_java_member_escalation import recover_complete_source_member
        return recover_complete_source_member(
            router, messages, data_name=data_name, frame=frame,
            require_effect=require_effect, accepted_statements=(),
            diagnostic="Host-bound source inputs require one connected member transaction")

    from .construction_java_context import scoped_java_member_messages

    scoped = list(scoped_java_member_messages(messages, frame))
    # The context projector emits the old whole-member directive. Replace
    # rather than append it: the model must see ONE consistent transport
    # contract, with system-first chat template order preserved.
    scoped = [
        {"role": "system", "content": (
            "Author exactly ONE Java statement in an existing host-owned "
            "method; the JSON field is 'statement', NOT 'implementation'. "
            "Preserve the original assigned behavior, verified callback ABI "
            "and state ownership. Do not invent methods, imports or classes."
        )} if (message.get("role") == "system"
              and '"implementation"' in message.get("content", ""))
        else message
        for message in scoped
    ]
    statements: list[str] = []
    statement_identities: set[tuple] = set()
    from .source_owned_producers import frame_source_owner_effect
    owned_effect = frame_source_owner_effect(frame)
    def has_required_effect(body: str) -> bool:
        if frame.get("host_source_sync_callback"):
            from .source_sync_callback import validate_sync_callback_body
            try:
                validate_sync_callback_body(body, frame)
            except ValueError:
                return False
            return True
        if not _executable_effect(
                body, source_connection=bool(frame.get("host_single_source_record")),
                owned_method_effect=owned_effect):
            return False
        if frame.get("host_source_storage") is not None:
            from .source_producer_abi import verify_storage_write
            try:
                verify_storage_write(body, frame["host_source_storage"],
                                     frame["host_source_producer_owner"])
            except ValueError:
                return False
        from .source_producer_abi import verify_required_source_reads
        try:
            verify_required_source_reads(body, frame)
        except ValueError:
            return False
        return True
    # A tiny model often emits the callback's PASS/FAIL result before doing
    # any effect. The host can postpone that terminal statement without
    # treating it as a completed implementation or discarding the request.
    # Neither the return nor a no-op can satisfy an effect contract.
    deferred_return: str | None = None
    premature_returns = 0

    def recover_invalid_statement(diagnostic: str, cause: Exception) -> str:
        # Escalate from one-statement output to whole-member authoring ONLY
        # after the atomic transport exhausts its validated corrections.
        # The replacement body must still pass source/ABI/effect admission;
        # unsupported test routers retain the original fail-closed behavior.
        from .construction_journal import JournaledConstructionRouter
        recovery_backend = (
            router.router if isinstance(router, JournaledConstructionRouter)
            else router
        )
        if (frame.get("host_single_source_record")
                and callable(getattr(recovery_backend, "generate_java_source", None))):
            from .host_java_member_escalation import recover_complete_source_member
            return recover_complete_source_member(
                router, messages, data_name=data_name, frame=frame,
                require_effect=require_effect, accepted_statements=statements,
                diagnostic=diagnostic,
            )
        raise ValueError("JAVA_CALLBACK_ATOMIC_STATEMENT_INVALID: " + diagnostic) from cause

    for index in range(_MAX_MEMBER_STATEMENTS):
        last_error = ""
        for correction in range(2):
            prompt = [
                *scoped,
                {"role": "system", "content": (
                    "You are authoring ONE Java statement inside an EXISTING "
                    "method, not a class, method, field or import. Return a JSON "
                    "object with only the key 'statement'. The statement must "
                    "be a SINGLE complete Java block statement including its "
                    "semicolon or its matching braces. To finish, return an "
                    "EMPTY statement, only after every assigned behavioral "
                    "effect has been implemented. The immutable method signature "
                    "and event registration are owned by the host. Never output "
                    "method signatures, imports, nested class declarations or "
                    "additional independent statements. Do not invent state "
                    "accessors or replace one state with another. "
                    "For a behavior EFFECT handler, do not return PASS, FAIL, "
                    "SUCCESS or any other result before implementing the "
                    "specific effect using verified APIs. A return is not an "
                    "effect. A top-level return TERMINATES the method: the host "
                    "will not ask for any further statements after it. "
                    "If a return has been deferred by the host, write the "
                    "REAL effect as the NEXT statement, using verified APIs, "
                    "rather than another return or empty implementation. "
                    "Do not repeat a previous statement."
                )},
                {"role": "user", "content": json.dumps({
                    "immutable_signature": {
                        "kind": frame.get("kind"), "prefix": frame.get("prefix"),
                        "suffix": frame.get("suffix"),
                    },
                    "already_accepted_statements": statements,
                    "deferred_terminal": deferred_return,
                    "effect_required_before_terminal": bool(require_effect and deferred_return),
                    "next_statement_index": index,
                    "last_error": last_error,
                    "instruction": ("Correct the rejected statement only."
                                    if last_error else
                                    "Write the next atomic statement, or finish."),
                }, ensure_ascii=False, separators=(",", ":"))},
            ]
            # A journal row must represent a syntactically and semantically
            # admissible statement, not merely a JSON string. Otherwise every
            # resumed run replays the same rejected Java before its repair.
            from .fixed_template_generation import _validate_native_arguments
            from .construction_journal import JournaledConstructionRouter
            from .structured_output import StructuredOutputValidationError
            from .model_adapters.base import ModelBackendError
            from .model_adapters.llama_cpp_adapter import _is_degenerate_decode_error
            from .host_typed_state_access import (
                validate_behavior_state_provenance,
                validate_host_state_access,
            )

            def validate_statement_response(raw):
                response = _validate_native_arguments(raw, _STATEMENT_SCHEMA)
                candidate = response["statement"]
                if not candidate.strip():
                    if not statements:
                        raise ValueError("JAVA_CALLBACK_EMPTY_IMPLEMENTATION")
                    if require_effect and not has_required_effect("\n".join(statements)):
                        raise ValueError("JAVA_CALLBACK_EFFECT_REQUIRED")
                    return response
                statement = parse_one_java_statement(candidate)
                _reject_unverified_source_self_dispatch(statement, frame)
                identity = _statement_token_identity(statement)
                if identity in statement_identities:
                    done = (
                        frame.get("host_single_source_record") and require_effect
                        and has_required_effect("\n".join(statements))
                    )
                    if not done:
                        raise ValueError("JAVA_CALLBACK_NO_SEMANTIC_PROGRESS")
                terminal = _top_level_terminates_method(statement)
                needs_effect = (
                    require_effect and terminal
                    and not has_required_effect("\n".join(statements))
                )
                if needs_effect and deferred_return == statement:
                    raise ValueError("JAVA_CALLBACK_PREMATURE_TERMINAL_DUPLICATE")
                if not needs_effect:
                    trial = (
                        frame["prefix"]
                        + "\n".join([*statements, statement]) + frame["suffix"]
                    )
                    contracts = frame.get("host_state_access", ())
                    validate_host_state_access(trial, contracts)
                    validate_behavior_state_provenance(
                        trial, contracts, frame.get("host_behavior_contract"))
                    _validate_verified_prerequisite_calls(
                        trial, frame.get("host_verified_prerequisite_api", ()),
                        source_connection=bool(frame.get("host_single_source_record")))
                    from .host_java_member_escalation import validate_inspected_native_calls
                    validate_inspected_native_calls(
                        trial, frame.get("host_inspected_source_api", ()))
                return response

            try:
                action_name = f"{data_name}_statement_{index}_try_{correction}"
                if isinstance(router, JournaledConstructionRouter):
                    response = router.generate_validated_structured_data(
                        "coder", prompt, data_name=action_name,
                        parameters=_STATEMENT_SCHEMA,
                        validate=validate_statement_response,
                    )
                else:
                    response = router.generate_structured_data(
                        "coder", prompt, data_name=action_name,
                        parameters=_STATEMENT_SCHEMA)
            except ModelBackendError as exc:
                if not _is_degenerate_decode_error(exc) or not frame.get("host_single_source_record"):
                    raise
                # Do not replay the exact statement grammar after a witnessed
                # decoder loop. Change to complete-member native authoring
                # inside the same uncommitted member transaction.
                return recover_invalid_statement("Native statement decoder stalled: " + str(exc), exc)
            except (ValueError, StructuredOutputValidationError) as exc:
                last_error = (f"{type(exc).__name__}: {exc}; "
                              "one block-level Java statement only")
                if correction:
                    return recover_invalid_statement(last_error, exc)
                continue
            candidate = response["statement"]
            if not candidate.strip():
                if not statements:
                    raise ValueError(
                        ("JAVA_CALLBACK_EFFECT_REQUIRED: no concrete gameplay "
                         "effect has been authored" if require_effect else
                         "JAVA_CALLBACK_EMPTY_IMPLEMENTATION: no behavior was authored")
                    )
                combined = "\n".join(statements)
                if require_effect and not has_required_effect(combined):
                    raise ValueError(
                        "JAVA_CALLBACK_EFFECT_REQUIRED: return-only or empty "
                        "implementation does not implement the assigned effect")
                if deferred_return is not None:
                    combined += "\n" + deferred_return
                source = frame["prefix"] + combined + frame["suffix"]
                return validate_generated_java_source(
                    source, frame, frame["prefix"], frame["suffix"])
            deferred_now = False
            try:
                statement = parse_one_java_statement(candidate)
                _reject_unverified_source_self_dispatch(statement, frame)
                statement_identity = _statement_token_identity(statement)
                if statement_identity in statement_identities:
                    # A single host-owned source record has one connection
                    # obligation. A repeated statement after a structurally
                    # reachable external mutation cannot add that connection;
                    # close the syntactically verified method instead of
                    # asking the same small model to repeat itself forever.
                    # This is NOT runtime acceptance: javac, source ownership
                    # and gameplay verification remain independent gates.
                    combined = "\n".join(statements)
                    if (frame.get("host_single_source_record") and require_effect
                            and has_required_effect(combined)):
                        if deferred_return is not None:
                            combined += "\n" + deferred_return
                        source = frame["prefix"] + combined + frame["suffix"]
                        return validate_generated_java_source(
                            source, frame, frame["prefix"], frame["suffix"])
                    raise ValueError(
                        "JAVA_CALLBACK_NO_SEMANTIC_PROGRESS: duplicate statement; "
                        "no structurally reachable effect to finalize")
                terminal = _top_level_terminates_method(statement)
                if (terminal and require_effect
                        and not has_required_effect("\n".join(statements))):
                    if deferred_return is None:
                        deferred_return = statement
                    premature_returns += 1
                    if premature_returns >= 3:
                        raise ValueError(
                            "JAVA_CALLBACK_EFFECT_NOT_AUTHORED: the model emitted "
                            "three effect-free returns instead of verified "
                            "world/state mutations; no no-op source is accepted")
                    deferred_now = True
                if deferred_now:
                    # Keep the host-validated terminal OUTSIDE executable code
                    # until the model actually authors the assigned effect.
                    # Continue the next statement slot with explicit ABI context.
                    pass
                # Reject a raw state accessor mistake before the next generated
                # statement; never allow it to drift into a different accessor.
                if not deferred_now:
                    trial = frame["prefix"] + "\n".join([*statements, statement]) + frame["suffix"]
                    from .host_typed_state_access import (
                        validate_behavior_state_provenance,
                        validate_host_state_access,
                    )
                    contracts = frame.get("host_state_access", ())
                    validate_host_state_access(trial, contracts)
                    validate_behavior_state_provenance(
                        trial, contracts, frame.get("host_behavior_contract"),
                    )
                    _validate_verified_prerequisite_calls(
                        trial, frame.get("host_verified_prerequisite_api", ()),
                        source_connection=bool(frame.get("host_single_source_record")),
                    )
                    from .host_java_member_escalation import validate_inspected_native_calls
                    validate_inspected_native_calls(
                        trial, frame.get("host_inspected_source_api", ()))
            except ValueError as exc:
                last_error = (f"{type(exc).__name__}: {exc}; "
                              "one block-level Java statement only")
                if correction:
                    return recover_invalid_statement(last_error, exc)
                continue
            if deferred_now:
                break
            statements.append(statement)
            statement_identities.add(statement_identity)
            if terminal:
                source = frame["prefix"] + "\n".join(statements) + frame["suffix"]
                return validate_generated_java_source(
                    source, frame, frame["prefix"], frame["suffix"])
            break
    # The statement count is a transport bound, not a reason to discard
    # an unfinished source producer or silently accept its partial body.
    limit = ValueError("JAVA_CALLBACK_STATEMENT_PLAN_TOO_LARGE: "
                       "the atomic statement transport is exhausted")
    if frame.get("host_single_source_record"):
        return recover_invalid_statement(str(limit), limit)
    raise limit


__all__ = ["parse_one_java_statement", "author_java_callback_statements"]
