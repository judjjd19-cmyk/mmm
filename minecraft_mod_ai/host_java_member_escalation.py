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
    variable_arity: dict[tuple[str, str], set[int]] = defaultdict(set)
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
        key = (owner, name)
        methods[key].add(len(parameters))
        if method.get("varargs") is True and parameters:
            variable_arity[key].add(len(parameters) - 1)
        aliases[owner.rsplit(".", 1)[-1]].add(owner)
        # A complete target index may have several classes sharing a simple
        # name. A ranked subset is not authority to resolve that ambiguity.
        if method.get("simple_owner_ambiguous") is True:
            aliases[owner.rsplit(".", 1)[-1]].add("")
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
                key = (owner, _text(raw, name))
                allowed = methods.get(key)
                if allowed is not None:
                    actual = len(arguments.named_children) if arguments else 0
                    if actual not in allowed and not any(
                            actual >= minimum for minimum in variable_arity.get(key, ())):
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
    from .construction_java_context import scoped_java_member_messages
    from .construction_journal import JournaledConstructionRouter
    from .structured_output import StructuredOutputValidationError
    from .model_adapters.base import ModelBackendError
    from .model_adapters.llama_cpp_adapter import _is_degenerate_decode_error
    from .source_consumer_inputs import bind_source_member_frame

    bound_frame, prelude = bind_source_member_frame(frame)
    # Recovery is still a host-owned member, even when the original feature
    # used host_java_authoring=False. java_body_messages returns the ENTIRE
    # project inventory in that mode. Production logs showed a 64K-character
    # unrelated declaration payload that overwhelmed the one-record recovery.
    # Use the same exact one-member projection as the atomic author instead.
    prompt = [
        *scoped_java_member_messages(messages, bound_frame),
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
                key: bound_frame.get(key) for key in ("kind", "prefix", "suffix")},
            "source_record_ref": frame.get("host_single_source_record"),
            # Original record and inspected/materialized API declarations are
            # already present in scoped_java_member_messages above. Sending
            # them a second time doubled the source-member prompt and forced
            # the 9B coder to attend to unrelated declarations rather than
            # the exact owned source responsibility.
            # These partial statements did not complete the assigned source
            # work. Echoing them as 'accepted' made the small coder repeat
            # unconnected program actions rather than author the producer.
            "incomplete_atomic_statement_count": len(accepted_statements),
            "rejected_atomic_diagnostic": diagnostic,
            "requires_external_effect": require_effect,
            "host_bound_source_inputs": list(frame.get("host_source_input_bindings", ())),
            "host_input_contract": (
                "Use the already initialized final locals in the immutable prefix. "
                "Do not reconstruct upstream data or redeclare the reader inputs."
            ) if prelude else "",
        }, ensure_ascii=False, default=str)},
    ]

    def validate(raw):
        return validate_complete_source_member(raw, frame, require_effect)

    def infer(base_router):
        # A failed whole-member body must not end the entire artifact graph
        # when the same exact source obligation can be corrected. Corrections
        # are bounded and evaluated against the original immutable source
        # record, inspected native ABI and source-state ownership every time.
        # No intermediate candidate enters the construction journal.
        rejected = set()
        correction = None
        for attempt in range(3):
            focused = list(prompt)
            if correction is not None:
                focused += [
                    {"role": "system", "content": (
                        "The previous COMPLETE body failed an independent "
                        "source/ABI/effect validator. Replace that body with "
                        "a new implementation for the SAME source record, "
                        "not a wrapper around the rejected code. An unverified "
                        "producer or API is still missing source work, not "
                        "permission to emit a no-op. All prior contracts remain."
                    )},
                    {"role": "user", "content": json.dumps(
                        correction, ensure_ascii=False, sort_keys=True)},
                ]
            raw = None
            try:
                action = data_name + "_complete_member_recovery_" + str(attempt)
                native = getattr(base_router, "generate_source_member_candidate", None)
                if callable(native):
                    source = native("coder", focused, data_name=action,
                                    source_frame=bound_frame)
                    prefix, suffix = bound_frame["prefix"], bound_frame["suffix"]
                    if not (isinstance(source, str) and source.startswith(prefix)
                            and source.endswith(suffix)):
                        raise ValueError("SOURCE_MEMBER_NATIVE_FRAME_DRIFT")
                    raw = {"implementation": prelude + source[len(prefix):-len(suffix)]}
                else:
                    raw = base_router.generate_structured_data(
                        "coder", focused, data_name=action, parameters=_MEMBER_SCHEMA)
                    if prelude and isinstance(raw, Mapping) and isinstance(raw.get("implementation"), str):
                        raw = {**raw, "implementation": prelude + raw["implementation"]}
                value = validate(raw)
            except (ValueError, StructuredOutputValidationError, ModelBackendError) as exc:
                if isinstance(exc, ModelBackendError) and not _is_degenerate_decode_error(exc):
                    raise
                # A real decoder stall must reach the approved member recovery
                # graph rather than escape as an unrelated node-level error.
                previous = (raw.get("implementation")
                            if isinstance(raw, Mapping) else getattr(exc, "failed_response", None))
                if not isinstance(previous, str):
                    previous = ""
                # No body was returned on a decoder stall. A second stall
                # is not an identical Java candidate; keep the bounded native
                # correction frontier, but never publish a partial response.
                if previous and previous in rejected:
                    from .generation_source_recovery import SourceDependencyFailure
                    raise SourceDependencyFailure(
                        "SOURCE_MEMBER_RECOVERY_NO_PROGRESS",
                        atomic_ref=frame.get("host_single_source_record"),
                        detail=str(exc)) from exc
                rejected.add(previous)
                correction = {
                    "validation_error": str(exc),
                    "rejected_complete_body": previous[:4000],
                    "source_record_ref": frame.get("host_single_source_record"),
                    "attempt": attempt + 1,
                }
                if attempt == 2:
                    from .generation_source_recovery import SourceDependencyFailure
                    raise SourceDependencyFailure(
                        "SOURCE_MEMBER_PRODUCER_UNRESOLVED",
                        atomic_ref=frame.get("host_single_source_record"),
                        detail="last_validator=" + str(exc)) from exc
                continue
            return raw, value
        raise AssertionError("unreachable: bounded member inference")

    if isinstance(router, JournaledConstructionRouter):
        response = router.generate_validated_structured_data(
            "coder", prompt, data_name=data_name + "_complete_member_recovery",
            parameters=_MEMBER_SCHEMA, validate=validate, infer=infer)
    else:
        _raw, response = infer(router)
    return frame["prefix"] + response["implementation"] + frame["suffix"]


def _unwrap_exact_source_member(raw: Any, frame: Mapping[str, Any]) -> Any:
    """Canonicalize only an AST-identical host signature emitted as a body.

    Some small coders repeat the supplied method declaration even with a
    body-only response schema. Accept the *interior* only if the one declared
    Java method has the exact host-owned signature and no sibling declarations
    or other tokens. A single stray closing brace may also be removed, but
    only when the resulting AST proves the same exact signature. Never guess
    or repair the semantics of the implementation itself.
    """
    if not isinstance(raw, Mapping) or frame.get("kind") != "method":
        return raw
    body = raw.get("implementation")
    prefix, suffix = frame.get("prefix"), frame.get("suffix")
    if not (isinstance(body, str) and isinstance(prefix, str)
            and isinstance(suffix, str)):
        return raw

    from .java_region_parser import JavaRegionParseError, _parse, _text
    import re

    def sole_member(source):
        parsed, tree = _parse("class MmmMemberFrame {\n" + source + "\n}")
        classes = [node for node in tree.named_children
                   if node.type == "class_declaration"]
        if len(classes) != 1:
            return None
        content = classes[0].child_by_field_name("body")
        members = [node for node in content.named_children
                   if node.type not in {"line_comment", "block_comment"}]
        if len(members) != 1 or members[0].type != "method_declaration":
            return None
        implementation = members[0].child_by_field_name("body")
        if implementation is None:
            return None
        head = parsed[members[0].start_byte:implementation.start_byte].decode("utf-8")
        return re.sub(r"\s+", "", head), _text(parsed, implementation)[1:-1]

    try:
        expected = sole_member(prefix + suffix)
    except JavaRegionParseError:
        return raw
    if expected is None:
        return raw
    value = body.strip()
    alternatives = [value]
    if value.endswith("}"):
        alternatives.append(value[:-1].rstrip())
    for candidate in alternatives:
        try:
            member = sole_member(candidate)
        except JavaRegionParseError:
            continue
        if member is not None and member[0] == expected[0]:
            return {**raw, "implementation": member[1]}
    return raw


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

    from .source_owned_producers import frame_source_owner_effect
    response = _validate_native_arguments(raw, _MEMBER_SCHEMA)
    response = _unwrap_exact_source_member(response, frame)
    body = response["implementation"]
    from .source_consumer_inputs import verify_source_input_body
    verify_source_input_body(body, frame)
    source = frame["prefix"] + body + frame["suffix"]
    validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
    if require_effect and frame.get("host_source_sync_callback"):
        from .source_sync_callback import validate_sync_callback_body
        validate_sync_callback_body(body, frame)
    elif require_effect and not _executable_effect(
            body, source_connection=bool(frame.get("host_single_source_record")),
            owned_method_effect=frame_source_owner_effect(frame)):
        raise ValueError("JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED")
    if frame.get("host_source_storage") is not None:
        from .source_producer_abi import verify_storage_write
        verify_storage_write(body, frame["host_source_storage"],
                             frame["host_source_producer_owner"])
    # Deferred synchronization already validates actual value transfer,
    # including its host-owned producer prelude. The initializer-only gate
    # cannot see those fixed locals and must not reclassify the same body.
    if not frame.get("host_source_sync_callback"):
        from .source_producer_abi import verify_required_source_reads
        verify_required_source_reads(body, frame)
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
