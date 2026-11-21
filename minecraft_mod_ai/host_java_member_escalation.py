"""Bounded, source-neutral escalation for stalled Java statement authoring.

Whole-member recovery is an alternate *authoring* path, never a success
shortcut: the immutable frame, state ownership, actual source effects,
verified prerequisite APIs, and inspected native call signatures are checked
before a response is accepted into the construction journal.
"""
from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

_MEMBER_SCHEMA = {
    "type": "object",
    "properties": {
        "implementation": {"type": "string", "minLength": 1, "maxLength": 16000},
    },
    "required": ["implementation"],
    "additionalProperties": False,
}


def validate_inspected_native_calls(source: str, evidence: Sequence[Mapping]) -> None:
    """Reject wrong-arity calls to an inspected static API owner.

    Only exact owner names or unambiguous simple class aliases are checked.
    Calls on arbitrary variables are left to javac; this is an early admission
    check, not a fabricated type checker or a replacement for compilation.
    """
    from .java_region_parser import _parse, _text

    methods: dict[tuple[str, str], set[int]] = defaultdict(set)
    aliases: dict[str, set[str]] = defaultdict(set)
    for method in evidence or ():
        if (not isinstance(method, Mapping)
                or method.get("kind") != "METHOD"
                or method.get("static") is not True):
            continue
        owner, name, parameters = (method.get("owner"), method.get("name"),
                                    method.get("parameters"))
        if (not isinstance(owner, str) or not isinstance(name, str)
                or not isinstance(parameters, list)):
            continue
        methods[(owner, name)].add(len(parameters))
        aliases[owner.rsplit(".", 1)[-1]].add(owner)
    if not methods:
        return

    raw, root = _parse("class MmmInspectedNativeFrame {\n" + source + "\n}")
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "method_invocation":
            receiver = node.child_by_field_name("object")
            name = node.child_by_field_name("name")
            arguments = node.child_by_field_name("arguments")
            if receiver is not None and name is not None:
                owner = _text(raw, receiver)
                if owner not in {key[0] for key in methods}:
                    matching = aliases.get(owner, ())
                    owner = next(iter(matching)) if len(matching) == 1 else ""
                allowed = methods.get((owner, _text(raw, name)))
                if allowed is not None:
                    actual = len(arguments.named_children) if arguments else 0
                    if actual not in allowed:
                        raise ValueError(
                            "SOURCE_NATIVE_API_ARITY_MISMATCH: "
                            + owner + "." + _text(raw, name)
                            + f" got {actual}, inspected {sorted(allowed)}"
                        )
        stack.extend(node.named_children)


def recover_complete_source_member(
    router: Any, messages: Sequence[Mapping[str, Any]], *,
    data_name: str,
    frame: Mapping[str, Any],
    require_effect: bool,
    accepted_statements: Sequence[str],
    diagnostic: str,
) -> str:
    """Use ONE complete body as an alternative to an exhausted atomic plan.

    This replaces the partial body rather than appending to a potentially
    valid-but-irrelevant sequence. The same source and ABI validators run
    *before* journaling the new body. Failed recovery is not a receipt.
    """
    from .java_authoring_prompt import java_body_messages
    from .construction_journal import JournaledConstructionRouter

    prompt = [
        *java_body_messages(messages, frame, focus=True),
        {"role": "system", "content": (
            "The atomic statement author could not complete this one method. "
            "Use the alternate COMPLETE-BODY transport, with exactly one JSON "
            "string field named implementation. Output only the interior of the "
            "already declared method. You may replace the partial statements "
            "when they do not implement the original obligation. Keep the "
            "original source-owned responsibility and exact inspected ABI. "
            "Produce an executable external mutation, registration or binding; "
            "calling an unrelated helper, merely returning, logging, or "
            "inventing method names is not completion. Do not add class, "
            "method or import declarations. Compilation and source ownership "
            "will be independently verified."
        )},
        {"role": "user", "content": json.dumps({
            "immutable_signature": {
                key: frame.get(key) for key in ("kind", "prefix", "suffix")},
            "source_record_ref": frame.get("host_single_source_record"),
            "source_record": frame.get("host_source_record_payload"),
            "inspected_native_apis": frame.get("host_inspected_source_api", ()),
            "verified_prerequisite_apis": frame.get("host_verified_prerequisite_api", ()),
            "accepted_partial_statements": list(accepted_statements),
            "rejected_atomic_diagnostic": diagnostic,
            "requires_external_effect": require_effect,
        }, ensure_ascii=False, default=str)},
    ]

    def validate(raw):
        return validate_complete_source_member(raw, frame, require_effect)

    if isinstance(router, JournaledConstructionRouter):
        response = router.generate_validated_structured_data(
            "coder", prompt, data_name=data_name + "_complete_member_recovery",
            parameters=_MEMBER_SCHEMA, validate=validate)
    else:
        response = validate(router.generate_structured_data(
            "coder", prompt, data_name=data_name + "_complete_member_recovery",
            parameters=_MEMBER_SCHEMA))
    return frame["prefix"] + response["implementation"] + frame["suffix"]


def validate_complete_source_member(raw: Any, frame: Mapping[str, Any],
                                    require_effect: bool) -> dict[str, str]:
    """Validate a member on BOTH first publication and checkpoint replay."""
    from .construction_source_repair import validate_generated_java_source
    from .fixed_template_generation import _validate_native_arguments
    from .host_java_statement_author import (
        _executable_effect, _reject_unverified_source_self_dispatch,
        _validate_verified_prerequisite_calls,
    )
    from .host_typed_state_access import (
        validate_behavior_state_provenance, validate_host_state_access,
    )

    response = _validate_native_arguments(raw, _MEMBER_SCHEMA)
    body = response["implementation"]
    source = frame["prefix"] + body + frame["suffix"]
    validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
    if require_effect and not _executable_effect(
            body, source_connection=bool(frame.get("host_single_source_record"))):
        raise ValueError("JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED")
    _reject_unverified_source_self_dispatch(body, frame)
    _validate_verified_prerequisite_calls(
        source, frame.get("host_verified_prerequisite_api", ()),
        source_connection=bool(frame.get("host_single_source_record")))
    validate_inspected_native_calls(source, frame.get("host_inspected_source_api", ()))
    contracts = frame.get("host_state_access", ())
    validate_host_state_access(source, contracts)
    validate_behavior_state_provenance(
        source, contracts, frame.get("host_behavior_contract"))
    return response


def journaled_source_member_transaction(
    journal: Any, messages: Sequence[Mapping[str, Any]], *,
    data_name: str, frame: Mapping[str, Any], require_effect: bool,
) -> str:
    """Publish an entire source member as ONE independently validated row.

    Internal atomic statements and a possible complete-body recovery are
    provisional until the member's complete, exact output passes admission.
    If inference fails, no partial statement row poisons the next restart.
    The original messages and immutable frame bind the replay identity.
    """
    from .host_java_statement_author import author_java_callback_statements

    def validate(raw):
        return validate_complete_source_member(raw, frame, require_effect)

    def infer(base_router):
        source = author_java_callback_statements(
            base_router, messages, data_name=data_name, frame=frame,
            require_effect=require_effect,
        )
        prefix, suffix = frame["prefix"], frame["suffix"]
        if not (isinstance(source, str)
                and source.startswith(prefix) and source.endswith(suffix)):
            raise ValueError("JAVA_MEMBER_TRANSACTION_SOURCE_FRAME_INVALID")
        body = source[len(prefix):len(source) - len(suffix)] if suffix else source[len(prefix):]
        result = {"implementation": body}
        return result, validate(result)

    identity_messages = [
        *messages,
        {"role": "user", "content": json.dumps({
            "transaction_protocol": "mmm/source-member-atomic-v1",
            "immutable_source_frame": frame,
            "require_effect": bool(require_effect),
        }, ensure_ascii=False, sort_keys=True, default=str)},
    ]
    response = journal.generate_validated_structured_data(
        "coder", identity_messages,
        data_name=data_name + "_source_member_transaction",
        parameters=_MEMBER_SCHEMA, validate=validate, infer=infer,
    )
    return frame["prefix"] + response["implementation"] + frame["suffix"]
