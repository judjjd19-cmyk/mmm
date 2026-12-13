"""Host-owned runtime mutation admission.

An inspected callable is only evidence that an invocation exists, not that
a Minecraft mechanic works.  Each planned runtime_state_write must select a
concrete, bytecode-indexed invocation on a live callback receiver, and that
invocation must appear in the effect body.  Runtime playtests remain required.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence


class RuntimeRepairBindings(dict):
    """Existing runtime bindings plus the draft proof owned by their repair."""

    def __init__(self, bindings, mutation_receipts, *, feature_bindings=None, target_context=None):
        super().__init__(bindings)
        self.mutation_receipts = mutation_receipts
        self.feature_bindings = dict(feature_bindings or {})
        self.target_context = dict(target_context or {})


def _mutation_page_item(identifier, item):
    return {
        "verified_call_id": identifier, "signature": item["signature"],
        "expression": item.get("expression"), "receiver": item.get("receiver"),
        "typed_arguments": [
            {"type": arg["type"], "expression": arg.get("expression"),
             "verified_value_count": len(arg.get("verified_values", ()))}
            for arg in item.get("arguments") or ()
        ],
    }


def _mutation_page_context(name, frame, options, signatures, statements, start, total):
    return {
        "instruction": (
            "Select the real inspected mutator for the EXACT original "
            "Minecraft state and event participant named below. Select "
            "'unavailable' if THIS PAGE has none; the host will search "
            "the remaining catalogue. A log, getter, callback registration, "
            "unrelated owner/setter or detached scalar cannot satisfy it. "
            "An existing exact invocation may cover another state it "
            "actually changes; the host emits identical invocations once. "
            "Actual semantic success still requires gameplay tests."
        ),
        "required_native_state": name,
        "behavior": frame.get("host_behavior_contract"),
        "catalogue_page": start // 32,
        "catalogue_candidates": total,
        "catalogue_has_more": start + 32 < total,
        "inspected_calls": [
            _mutation_page_item(identifier, item)
            for identifier, item in options.items()
        ],
        "prior_verified_signatures": sorted(signatures),
        "accepted_native_effects": list(statements),
    }


def mutation_targets(behavior: Mapping | None) -> tuple[str, ...]:
    if not isinstance(behavior, Mapping):
        return ()
    raw = behavior.get("runtime_state_writes") or ()
    if not isinstance(raw, (tuple, list)):
        raise ValueError("CALLBACK_RUNTIME_MUTATIONS_INVALID")
    targets = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("CALLBACK_RUNTIME_MUTATION_NAME_INVALID")
        if value not in targets:
            targets.append(value)
    return tuple(targets)


def _choose_native_argument(router, scoped, data_name, state_name, selected, argument, offset):
    from .host_callback_body import _ask

    values = argument["verified_values"]
    for start in range(0, len(values), 32):
        options = {"a" + str(i): values[i] for i in range(start, min(start + 32, len(values)))}
        value = _ask(router, scoped, name=data_name + "_native_argument_" + str(offset)
                     + "_page_" + str(start // 32),
            schema={"type": "object", "properties": {"verified_argument_id": {
                "type": "string", "enum": [*options, "unavailable"]}},
                "required": ["verified_argument_id"], "additionalProperties": False},
            context={
                "instruction": "Choose the exact inspected callback participant for this argument; unavailable searches the next page.",
                "required_native_state": state_name, "verified_method": selected["signature"],
                "argument_index": offset, "required_java_type": argument["type"],
                "verified_arguments": [{"verified_argument_id": key, "expression": expression}
                                       for key, expression in options.items()],
            }, lower=lambda row: options.get(row["verified_argument_id"]),
        )
        if value is not None:
            return value
    raise ValueError("CALLBACK_RUNTIME_ARGUMENT_UNRESOLVED: " + state_name + "/" + str(offset))


def _author_native_scalar(router, scoped, data_name, state_name, selected, argument, offset, behavior,
                          *, frame=None, typed_backend=None):
    if typed_backend is not None:
        return typed_backend.value(router, scoped, data_name=data_name + "_native_value_"
            + hashlib.sha256(state_name.encode("utf-8")).hexdigest()[:12] + "_" + str(offset),
            frame=frame, java_type=argument["type"], purpose="Compute argument " + str(offset)
            + " for " + selected["signature"] + " implementing " + state_name + ": "
            + str((behavior or {}).get("effects") or ""))
    raise ValueError("CALLBACK_TYPED_BACKEND_REQUIRED: " + state_name + " " + argument["type"])


def _native_mutation_expression(router, scoped, data_name, state_name, selected, behavior,
                                *, frame=None, typed_backend=None):
    if selected["kind"] == "bound":
        return str(selected["expression"])
    args = []
    for offset, argument in enumerate(selected["arguments"]):
        value = argument.get("expression")
        if argument.get("verified_values"):
            value = _choose_native_argument(router, scoped, data_name, state_name,
                                            selected, argument, offset)
        elif value is None:
            value = _author_native_scalar(router, scoped, data_name, state_name,
                                          selected, argument, offset, behavior,
                                          frame=frame, typed_backend=typed_backend)
        if argument.get("placed_state_validator"):
            value = argument["placed_state_validator"] + "(" + value + ")"
        args.append(value)
    return selected["receiver"] + "." + selected["name"] + "(" + ", ".join(args) + ")"


def author_runtime_mutation_calls(
    router, scoped, *, data_name: str, frame: Mapping,
    verified_calls: Sequence[Mapping], typed_candidates: Sequence[Mapping],
    targets: Sequence[str], statements: list[str],
    semantic_statements: list[str], effect_receipt: bool, receipt_name: str,
    typed_backend=None,
) -> None:
    """Resolve every native obligation against the complete inspected catalogue.

    Directly bound calls use the inspected callback ABI. Methods requiring a
    scalar argument use that same checked receiver and signature, but obtain
    each missing scalar from a separate bounded typed-value response. No
    model-authored method name, import, receiver, overload or source wrapper.
    """
    from .host_callback_body import (
        _ask, _effect_operation, lower_operation_from_host_verified_call,
    )

    known_pure = {
        "equals", "hashCode", "toString", "compareTo", "contains",
        "containsKey", "containsValue", "size", "length", "iterator",
        "stream", "spliterator", "clone", "copy", "matches",
        "startsWith", "endsWith", "indexOf", "lastIndexOf",
    }
    bound = {
        str(row["id"]): {"kind": "bound", **row}
        for row in verified_calls
        if isinstance(row, Mapping)
        and row.get("id") and row.get("expression") and row.get("signature")
        and "#" in str(row["signature"])
        and str(row["signature"]).split("#", 1)[1].split("(", 1)[0] not in known_pure
        and not str(row["signature"]).startswith(("java.lang.Object#", "java.lang.String#"))
        and _effect_operation("call", str(row["expression"]) + ";")
    }
    # The dedicated host catalogue also carries completely bound calls that
    # fell outside the ordinary prompt sample. A prompt's first page must
    # never be the authority for whether a callable exists.
    typed = {
        str(row["id"]): {"kind": "typed", **row}
        for row in typed_candidates
        if isinstance(row, Mapping)
        and row.get("id") and row.get("signature")
    }
    available = {**bound, **typed}
    placed_native = {row["id"]: row for row in frame.get("host_placed_native_candidates", ())}
    if not available and not placed_native:
        raise ValueError(
            "CALLBACK_RUNTIME_MUTATION_VERIFIED_API_UNAVAILABLE: "
            + ", ".join(targets))

    used_signatures: set[str] = set()
    for index, name in enumerate(targets):
        words = set(re.findall(r"[a-z]+", re.sub(
            r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()))

        def relevance(item):
            text = item[1]["signature"] + " " + str(item[1].get("receiver") or "")
            tokens = set(re.findall(r"[a-z]+", re.sub(
                r"(?<=[a-z0-9])(?=[A-Z])", " ", text).lower()))
            return -len(words & tokens)

        # A physical transition cannot be implemented by a different
        # setter, a copied state value, or a different callback participant.
        choices = placed_native if name == "block.state" and frame.get("host_placed_instance", {}).get("mode") in {"create", "remove", "after_remove"} else available
        ordered = sorted(choices.items(), key=relevance)
        options = {}

        def lower(row):
            choice = row["verified_call_id"]
            if choice == "unavailable":
                return None  # Absence on this page is not catalogue exhaustion.
            selected = options[choice]
            if typed_backend is not None:
                # Journal the exact catalogue selection first; do not perform
                # nested graph inference inside a replay validator.
                return selected
            expression = _native_mutation_expression(
                router, scoped, data_name, name, selected, frame.get("host_behavior_contract"))
            code = lower_operation_from_host_verified_call(
                expression, frame, statements, [])
            return {"statement": code, "signature": selected["signature"]}

        # This is a per-request prompt bound, never a catalogue-size bound.
        # Every remaining page is searched if the model reports unavailable.
        for start in range(0, len(ordered), 32):
            options = dict(ordered[start:start + 32])
            selected_result = _ask(
                router, scoped,
                name=(data_name + "_runtime_mutation_" +
                      hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
                      + "_page_" + str(start // 32)),
                schema={
                    "type": "object",
                    "properties": {"verified_call_id": {
                        "type": "string", "enum": [*options, "unavailable"],
                    }},
                    "required": ["verified_call_id"], "additionalProperties": False,
                },
                context=_mutation_page_context(name, frame, options, used_signatures,
                                               semantic_statements, start, len(ordered)),
                lower=lower,
            )
            if selected_result is not None:
                break
        else:
            raise ValueError(
                "CALLBACK_OPERATION_INVALID: CALLBACK_RUNTIME_MUTATION_TARGET_UNRESOLVED: "
                + name + "; inspected all " + str(len(ordered)) + " callable candidates")
        if typed_backend is not None:
            selected = selected_result
            expression = _native_mutation_expression(router, scoped, data_name, name, selected,
                frame.get("host_behavior_contract"), frame=frame, typed_backend=typed_backend)
            code = lower_operation_from_host_verified_call(expression, frame, statements, [])
            selected_result = {"statement": ("if (!(" + expression + ")) return false;"
                                 if selected.get("guarded_boolean") else code),
                               "signature": selected["signature"],
                               "guarded_boolean": bool(selected.get("guarded_boolean"))}
        # Signature is carried directly from the selected checked ID, not
        # rediscovered with a text-prefix search (which conflates overloads).
        used_signatures.add(selected_result["signature"])
        statement = selected_result["statement"]
        if statement not in statements:
            statements.append(statement)
            semantic_statements.append(statement)
        if effect_receipt:
            statements.append(receipt_name + " = true;")
        collector = frame.get("host_runtime_mutation_receipts")
        if collector is not None:
            collector.append({
                "behavior_id": str(
                    (frame.get("host_behavior_contract") or {}).get("behavior_id") or ""),
                "state_name": name,
                "verified_signature": selected_result["signature"],
                "statement": statement,
                **({"guarded_boolean": True} if selected_result.get("guarded_boolean") else {}),
            })



def verify_native_runtime_mutation_coverage(source, behaviors, receipts):
    """Recheck immutable native effect identity AFTER compiler repair and replay.

    The first-pass generator selected each call from inspected Java symbols,
    but compiler repair can replace a whole member. Compilation alone must
    not certify a repaired handler after it dropped a mandatory mutation.
    This proves call preservation/owner placement, not in-game semantics.
    """
    from .java_region_parser import _parse, _text, class_body_token_identity

    required = {
        (str(row.get("behavior_id") or ""), str(name))
        for row in behaviors
        for name in (row.get("runtime_state_writes") or ())
    }
    if not required:
        return
    if not isinstance(receipts, (list, tuple)):
        raise ValueError("NATIVE_MUTATION_PROOF_RECEIPTS_REQUIRED")
    by_key = {}
    for item in receipts:
        if not isinstance(item, dict):
            raise ValueError("NATIVE_MUTATION_PROOF_RECEIPT_INVALID")
        key = (str(item.get("behavior_id") or ""), str(item.get("state_name") or ""))
        if key in by_key or key not in required:
            raise ValueError("NATIVE_MUTATION_PROOF_OWNER_INVALID: " + repr(key))
        signature = str(item.get("verified_signature") or "")
        statement = str(item.get("statement") or "")
        if "#" not in signature or not statement.endswith(";"):
            raise ValueError("NATIVE_MUTATION_PROOF_ABI_INVALID: " + repr(key))
        by_key[key] = item
    if set(by_key) != required:
        raise ValueError("NATIVE_MUTATION_PROOF_COVERAGE_MISSING: " +
                         repr(sorted(required - set(by_key))))
    # Coverage belongs to (behavior, original state, concrete invocation).
    # The same API may legitimately change several states or run in separate
    # handlers. Each obligation below must still retain its exact live call.

    raw, tree = _parse(source)
    # Host handlers are direct members of the generated top-level class.
    # A same-named method in an unrelated nested type cannot discharge them.
    methods = {}
    for owner in tree.named_children:
        if owner.type != "class_declaration":
            continue
        class_body = owner.child_by_field_name("body")
        if class_body is None:
            continue
        for node in class_body.named_children:
            if node.type != "method_declaration":
                continue
            name = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            if name is not None and body is not None:
                methods.setdefault(_text(raw, name), []).append(body)
    for (behavior_id, state_name), item in by_key.items():
        handler = "applyBehavior" + hashlib.sha256(
            behavior_id.encode("utf-8")).hexdigest()[:20]
        matches = methods.get(handler, ())
        if not matches:
            raise ValueError("NATIVE_MUTATION_PROOF_HANDLER_MISSING: " + behavior_id)
        if len(matches) != 1:
            raise ValueError("NATIVE_MUTATION_PROOF_HANDLER_AMBIGUOUS: " + behavior_id)
        method = matches[0]
        def invocation_identity(statement):
            return class_body_token_identity("void __mmmEffect() { " + statement + " }")
        expected = invocation_identity(item["statement"])
        found = False
        for statement in method.named_children:
            if statement.type in {"return_statement", "throw_statement"}:
                break
            if item.get("guarded_boolean") is True:
                if statement.type != "if_statement" or statement.child_by_field_name("alternative") is not None:
                    continue
                consequence = statement.child_by_field_name("consequence")
                if (consequence is None or consequence.type != "return_statement"
                        or re.sub(r"\s+", "", _text(raw, consequence)) != "returnfalse;"):
                    continue
                if invocation_identity(_text(raw, statement)) == expected:
                    found = True
                    break
            else:
                if statement.type != "expression_statement":
                    continue
                calls = [child for child in statement.named_children if child.type == "method_invocation"]
                if len(calls) == 1 and invocation_identity(_text(raw, statement)) == expected:
                    found = True
                    break
        if not found:
            raise ValueError(
                "NATIVE_MUTATION_PROOF_EFFECT_DROPPED: " +
                behavior_id + "/" + state_name)

