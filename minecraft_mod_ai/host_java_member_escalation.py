"""Source effect, immutable frame, and inspected native call admission."""
from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .model_reasoning import repair_reasoning_scope
from .token_budgeted_text import token_budgeted_text

_MEMBER_SCHEMA = {
    "type": "object",
    "properties": {
        "implementation": token_budgeted_text(),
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
    signatures: dict[tuple[str, str], set[str]] = defaultdict(set)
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
        if all(isinstance(parameter, str) for parameter in parameters):
            types = list(parameters)
            if method.get("varargs") is True and types:
                types[-1] = types[-1].removesuffix("[]") + "..."
            signatures[key].add(f"{owner}.{name}({', '.join(types)})")
        aliases[owner.rsplit(".", 1)[-1]].add(owner)
        # A complete target index may have several classes sharing a simple
        # name. A ranked subset is not authority to resolve that ambiguity.
        if method.get("simple_owner_ambiguous") is True:
            aliases[owner.rsplit(".", 1)[-1]].add("")
    if not methods:
        return

    owners = {key[0] for key in methods}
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
                if owner not in owners:
                    matching = aliases.get(owner, ())
                    owner = next(iter(matching)) if len(matching) == 1 else ""
                key = (owner, _text(raw, name))
                allowed = methods.get(key)
                if allowed is not None:
                    actual = sum(child.type not in {"line_comment", "block_comment"}
                                 for child in arguments.named_children) if arguments else 0
                    if actual not in allowed and not any(
                            actual >= minimum for minimum in variable_arity.get(key, ())):
                        overloads = ", ".join(sorted(signatures.get(key, ())))
                        raise ValueError(
                            "SOURCE_NATIVE_API_ARITY_MISMATCH: "
                            + f"{owner}.{key[1]} got {actual}, inspected {sorted(allowed)}"
                            + (f"; callable signatures: {overloads}" if overloads else "")
                        )
        stack.extend(node.named_children)


def recover_complete_source_member(router, messages, *, data_name, frame,
                                   require_effect=True, typed_compiler=None,
                                   owner=None, purpose=None, declarations=(),
                                   class_headers=None, rejected_source=None, **kwargs):
    """Only the typed compiler may recover a complete member."""
    if typed_compiler is None or not owner or not purpose:
        raise ValueError("CONSTRUCTION_TYPED_MEMBER_CONTEXT_REQUIRED")
    return typed_compiler.author(router, messages, data_name=data_name,
        frame=frame, owner=owner, purpose=purpose, require_effect=require_effect,
        declarations=declarations, class_headers=class_headers, rejected_source=rejected_source)


def _complete_missing_punctuation(body, frame):
    """Complete only parser-located punctuation inside the authored member.

    Never supply a missing identifier, operand, block, or control-flow
    branch. Each repair must remove the parser error without changing a
    single existing source byte or the immutable declaration.
    """
    from .java_region_parser import _parser
    prefix = ("class MmmMemberFrame {\n" + frame["prefix"]).encode("utf-8")
    suffix = (frame["suffix"] + "\n}").encode("utf-8")
    original = body.encode("utf-8")
    current = original
    allowed = {";", ")", "]"} if frame.get("kind") == "method" else {")", "]"}
    for _ in range(5):
        tree = _parser().parse(prefix + current + suffix)
        if not tree.root_node.has_error:
            return current.decode("utf-8")
        errors, stack = [], [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type == "ERROR" or node.is_missing:
                errors.append(node)
            elif node.has_error:
                stack.extend(node.children)
        if not errors or len(errors) > 4 or any(
                not node.is_missing or node.type not in allowed for node in errors):
            return body
        edits = []
        for node in errors:
            offset = node.start_byte - len(prefix)
            if not 0 <= offset <= len(current):
                return body
            edits.append((offset, node.type.encode("ascii")))
        # Stable order for different missing tokens at a common offset is
        # ambiguous. Leave those to actual source authoring, not guessing.
        if len({offset for offset, _ in edits}) != len(edits):
            return body
        for offset, value in sorted(edits, reverse=True):
            current = current[:offset] + value + current[offset:]
        if len(current) - len(original) > 4:
            return body
    return body


def _unwrap_exact_source_member(raw: Any, frame: Mapping[str, Any]) -> Any:
    """Canonicalize only an AST-identical host signature emitted as a body.

    Some small coders repeat the supplied method declaration even with a
    body-only response schema. Accept the interior of exactly one method with
    the host-owned signature. Any sibling must correspond to an existing
    host field or helper. Its authored implementation is never used.
    """
    if not isinstance(raw, Mapping) or frame.get("kind") != "method":
        return raw
    body = raw.get("implementation")
    prefix, suffix = frame.get("prefix"), frame.get("suffix")
    if not (isinstance(body, str) and isinstance(prefix, str)
            and isinstance(suffix, str)):
        return raw

    from .java_region_parser import JavaRegionParseError, _parse, _parser, _text
    from .first_pass_java_declarations import validate_source_frame
    import re

    def declaration_block(source):
        parsed, tree = _parse("class MmmMemberFrame {\n" + source + "\n}")
        classes = [node for node in tree.named_children
                   if node.type not in {"line_comment", "block_comment"}]
        if len(classes) != 1 or classes[0].type != "class_declaration":
            return parsed, []
        content = classes[0].child_by_field_name("body")
        return parsed, [node for node in content.named_children
                        if node.type not in {"line_comment", "block_comment"}]

    def method_shape(parsed, node):
        if node.type != "method_declaration":
            return None
        implementation = node.child_by_field_name("body")
        if implementation is None:
            return None
        head = parsed[node.start_byte:implementation.start_byte].decode("utf-8")
        return re.sub(r"\s+", "", head), _text(parsed, implementation)[1:-1]

    def sole_member(source):
        parsed, members = declaration_block(source)
        return method_shape(parsed, members[0]) if len(members) == 1 else None

    try:
        expected = sole_member(prefix + suffix)
    except JavaRegionParseError:
        return raw
    if expected is None:
        return raw
    def fits(candidate):
        try:
            validate_source_frame(prefix + candidate + suffix, frame)
        except ValueError:
            return False
        return True

    if fits(body):
        return raw
    value = body.strip()
    alternatives = [value]
    # A body-only response may copy the host's final brace even when
    # it never emitted the method declaration. Reclaim just that delimiter.
    for delimiter in ('"}', '}'):
        if value.endswith(delimiter):
            trimmed = value[:-len(delimiter)].rstrip()
            if fits(trimmed):
                return {**raw, "implementation": trimmed}
            alternatives.append(trimmed)

    repaired = _complete_missing_punctuation(body, frame)
    if repaired != body and fits(repaired):
        return {**raw, "implementation": repaired}

    known_methods = set()
    known_fields = set()
    for source in frame.get("host_completed_owner_auxiliaries", ()):
        member = sole_member(source)
        if member is not None:
            known_methods.add(member[0])
    for source in frame.get("host_completed_owner_fields", ()):
        parsed, members = declaration_block(source)
        if len(members) == 1 and members[0].type == "field_declaration":
            known_fields.add(_text(parsed, members[0]))

    for candidate in alternatives:
        try:
            parsed, members = declaration_block(candidate)
        except JavaRegionParseError:
            continue
        matched = []
        for node in members:
            member = method_shape(parsed, node)
            if member is not None and member[0] == expected[0]:
                matched.append(member[1])
            elif member is not None and member[0] in known_methods:
                continue
            elif node.type == "field_declaration" and _text(parsed, node) in known_fields:
                continue
            else:
                break
        else:
            if len(matched) == 1:
                return {**raw, "implementation": matched[0]}
    # A decoder can emit valid preparation statements followed by a repeated
    # copy of the current signature. The host already owns that declaration.
    # Remove just the redundant header; keep the original block, order and
    # lexical scopes, and never discard any authored statement.
    header = prefix.rstrip().removesuffix("{").strip()
    tokens = _parser().parse(
        ("class MmmMemberFrame {\n" + prefix + body + suffix + "\n}").encode("utf-8"))
    # The tolerant parser still identifies string/comment ranges even when a
    # nested method is invalid. Do not treat textual examples as declarations.
    encoded_prefix = ("class MmmMemberFrame {\n" + prefix).encode("utf-8")
    encoded_body = body.encode("utf-8")
    protected = []
    stack = [tokens.root_node]
    while stack:
        node = stack.pop()
        if node.type in {"string_literal", "character_literal", "text_block",
                         "line_comment", "block_comment"}:
            protected.append((node.start_byte-len(encoded_prefix),
                              node.end_byte-len(encoded_prefix)))
        else:
            stack.extend(node.children)
    # Match the exact header with whitespace differences only, on its own
    # source line. If the signature differs, normal authoring must correct it.
    # Compare Java tokens rather than whitespace-separated chunks. A model
    # may put spaces around parentheses, commas or generic delimiters while
    # repeating the very same host header. Adjacent identifier tokens still
    # require whitespace, and the candidate header must parse independently.
    header_tokens = re.findall(r"[\w$]+|[^\s\w$]", header)
    pieces = [re.escape(header_tokens[0])] if header_tokens else []
    for left, right in zip(header_tokens, header_tokens[1:]):
        separator = (r"\s+" if re.fullmatch(r"[\w$]+", left)
                     and re.fullmatch(r"[\w$]+", right) else r"\s*")
        pieces.extend((separator, re.escape(right)))
    pattern = re.compile(r"(?m)^[ \t]*" + "".join(pieces) + r"[ \t]*(?=\{)")
    matches = list(pattern.finditer(body))
    if len(matches) == 1:
        match = matches[0]
        start = len(body[:match.start()].encode("utf-8"))
        end = len(body[:match.end()].encode("utf-8"))
        if not any(left < end and right > start for left, right in protected):
            try:
                duplicate = sole_member(match.group(0) + "{}")
            except JavaRegionParseError:
                duplicate = None
            if duplicate is not None and duplicate[0] == expected[0]:
                candidate = (encoded_body[:start] + encoded_body[end:]).decode("utf-8")
                if fits(candidate):
                    return {**raw, "implementation": candidate}
                # Header repetition and missing punctuation can coexist.
                # Only the existing bounded, parser-located insertion
                # policy is allowed; no executable tokens are discarded.
                repaired = _complete_missing_punctuation(candidate, frame)
                if repaired != candidate and fits(repaired):
                    return {**raw, "implementation": repaired}
    return raw


def field_initializer_expression(value, frame):
    """Extract the initializer from a single repeated declaration of the host field."""
    from .java_region_parser import JavaRegionParseError, _parse, _text
    def single_field(source):
        raw, root = _parse("class MmmFieldFrame {\n" + source + "\n}")
        klass = root.named_children[0]
        members = [node for node in klass.child_by_field_name("body").named_children
                   if node.type not in {"line_comment", "block_comment"}]
        if len(members) != 1 or members[0].type != "field_declaration":
            return None
        field = members[0]
        variables = [node for node in field.named_children if node.type == "variable_declarator"]
        if len(variables) != 1:
            return None
        variable = variables[0]
        initializer = variable.child_by_field_name("value")
        name = variable.child_by_field_name("name")
        if initializer is None or name is None:
            return None
        return _text(raw, name), _text(raw, initializer)
    value = value.strip()
    if not value:
        return value
    # The host already owns the final semicolon. Remove only one transport
    # terminator, then try the original expression first.
    candidate = value.removesuffix(";").rstrip()
    # A bare assignment to the current field is another representation of
    # its initializer. Parse it as one statement before inserting it into
    # the fixed declaration; otherwise field = field = value may be invalid
    # or accidentally refer to the not-yet-initialized field.
    try:
        expected = single_field(frame["prefix"] + "null" + frame["suffix"])
        assignment_raw, assignment_root = _parse(
            "class MmmFieldFrame { void initialize() { " + candidate + "; } }")
        method = assignment_root.named_children[0].child_by_field_name("body").named_children[0]
        statements = [node for node in method.child_by_field_name("body").named_children
                      if node.type not in {"line_comment", "block_comment"}]
        if expected is not None and len(statements) == 1 and statements[0].type == "expression_statement":
            expression = statements[0].named_children[0]
            if expression.type == "assignment_expression":
                left = expression.child_by_field_name("left")
                right = expression.child_by_field_name("right")
                operator = expression.child_by_field_name("operator")
                if (left is not None and left.type == "identifier" and right is not None
                        and operator is not None and _text(assignment_raw, operator) == "="
                        and _text(assignment_raw, left) == expected[0]):
                    candidate = _text(assignment_raw, right)
    except (JavaRegionParseError, AttributeError, IndexError):
        pass
    try:
        _parse("class MmmFieldFrame {\n" + frame["prefix"] + candidate + frame["suffix"] + "\n}")
        return candidate
    except JavaRegionParseError:
        repaired = _complete_missing_punctuation(candidate, frame)
        if repaired != candidate:
            return repaired
    try:
        expected = single_field(frame["prefix"] + "null" + frame["suffix"])
        actual = single_field(candidate + ";")
    except JavaRegionParseError:
        return candidate
    if expected is not None and actual is not None and expected[0] == actual[0]:
        # The model cannot change the field type or modifiers: only the
        # expression is returned and the existing host frame checks apply.
        return actual[1]
    return candidate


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
    # Validate exact API and ownership first. An invented dispatch key must
    # produce its actionable ABI error, not just an unhelpful no-effect error.
    if require_effect and frame.get("host_source_sync_callback"):
        from .source_sync_callback import validate_sync_callback_body
        validate_sync_callback_body(body, frame)
    elif require_effect and frame.get("host_source_storage") is None and not _executable_effect(
            body, source_connection=bool(frame.get("host_single_source_record")),
            owned_fields=frame.get("host_source_owner_fields", ()),
            owned_method_effect=frame_source_owner_effect(frame)):
        raise ValueError("JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED")
    return response


def _recover_local_auxiliary_field_call(source, error, frame, declarations):
    """Restore the owner of an exact host-allocated helper in a field value."""
    call = getattr(error, "prerequisite_call", None)
    owner = frame.get("host_source_producer_owner")
    if not frame.get("host_source_auxiliary") or not owner or not call:
        raise error
    name, arity, start, end = call
    signatures = {
        row["signature"] for row in declarations
        if row.get("kind") == "method" and row.get("owner") == owner
        and row.get("name") == name and row.get("source_owner_auxiliary") is True
    }
    if not name.startswith("mmmAux_") or len(signatures) != 1:
        raise error
    from .java_region_parser import class_body_member_contracts
    member, = class_body_member_contracts(next(iter(signatures)) + " {}")
    if not member["static"] or len(member["parameters"]) != arity:
        raise error

    encoded = source.encode("utf-8")
    if not len(frame["prefix"].encode("utf-8")) <= start < end <= (
        len(encoded) - len(frame["suffix"].encode("utf-8"))
    ):
        raise error
    return (encoded[:start] + owner.encode("utf-8") + encoded[end:]).decode("utf-8")


def _source_input_context(frame, prelude):
    input_context = []
    if prelude:
        input_context.append({"role": "user", "content": json.dumps({
            "fixed_source_input_locals": frame["host_source_input_bindings"],
            "instruction": "Use these existing local variables. The host emits their declarations; do not declare them again.",
        }, ensure_ascii=False)})
    if layout := frame.get("host_table_binding"):
        input_context.append({"role": "user", "content": json.dumps({
            "destination": layout["field"], "table_type": layout["table_type"],
            "row_type": layout["row_type"], "text_columns": layout["text"],
            "instruction": (
                "Build rows with the exact inner row type. Keep text in the parallel text table "
                "when present. Preserve other spans. Publish the local table to the declared "
                "destination. Do not invent replacement defaults for verified non-null readers."
            ),
        })})
    return input_context


def _bind_member_inputs(raw, frame, prelude):
    if prelude or frame.get("host_table_binding"):
        raw = _unwrap_exact_source_member(raw, frame)
        body = raw["implementation"].removeprefix(prelude)
        if frame.get("host_table_binding"):
            from .source_table_binding import lower_table_body
            body = lower_table_body(body, frame)
        raw = {**raw, "implementation": prelude + body}
    return raw


def author_scoped_source_body(router, messages, *, data_name, frame, require_effect=True,
                              source_validator=None):
    """Author one real Java body inside an immutable host-owned source member.

    The source-body path uses the existing member validator and project javac
    instead of reconstructing Java from a potentially hundreds-step graph of
    erased JVM descriptors. No model-owned file, declaration or initializer
    wiring is accepted. This is a candidate, not runtime or compile evidence.
    """
    from .construction_journal import JournaledConstructionRouter
    from .construction_java_context import _java_payloads, scoped_java_member_messages
    from .llama_finish_reason_contract import OUTPUT_EXHAUSTED, completion_boundary_kind
    from .model_adapters.base import ModelBackendError
    from .model_adapters.llama_cpp_adapter import _is_degenerate_decode_error
    from .structured_output import StructuredOutputValidationError

    field = frame.get("kind") == "field"
    producer_instruction = ""
    source_producer = require_effect and bool(frame.get("host_source_producer_owner"))
    if source_producer:
        producer_instruction = (
            "Use materialized prerequisite fields as inputs. Implement the current source "
            "obligation by storing or publishing its result through the declared owner. "
            "Use the declared owner and field names. These fields and helper methods are "
            "already defined. Use their values or call the appropriate existing helpers. "
            "Local preparation alone leaves no usable output. "
        )
    instruction = {
        "role": "system",
        "content": (
            "Implement the single Java member body, not its signature or class. "
            "Use actual materialized prerequisite members and declared state accessors "
            "for the feature's data and use ordinary Java collections and local code "
            "where appropriate. Existing member signatures are references. Implement "
            "only the assigned signature's purpose and call other members through their "
            "declared owners. An API shortlist is optional evidence, not a list "
            "of operations you must call. A domain-owned lookup is not necessarily "
            "a Minecraft native registry. Never register unrelated objects merely "
            "to create an apparent effect. Honor Java generic arguments, receiver "
            "types and lifecycle. Preserve other members and the original source duty. "
            + producer_instruction +
            "For a compiler repair, replace the incorrect implementation rather than "
            "repeating the failing call or casting away its type. Return JSON with "
            "exactly one implementation string containing Java body statements."
            if not field else
            "Return exactly one JSON field named implementation containing only the "
            "Java initializer expression for this fixed field. Use its declared "
            "generic type and actual prerequisite interfaces. Owner-qualified calls "
            "must name a method declared on that exact owner. Initialize persistent "
            "collections as usable collections, not null placeholders. For fields "
            "explicitly permitting deferred initialization, an empty expression "
            "means the declaration has no initializer. The value is the expression "
            "to the right of the host-owned equals sign. Do not emit the field name, "
            "an assignment, a declaration, or statements."
        ),
    }
    from .source_consumer_inputs import verified_source_input_prelude
    prelude = verified_source_input_prelude(frame)
    input_context = _source_input_context(frame, prelude)
    # The previous typed path projected the current owner and actual callable
    # prerequisites. Preserve that view instead of dumping every declaration
    # and unrelated retrieval hit into a 9B decoder.
    # This scoped body transport has one authoritative protocol. Retain
    # projected evidence, not older graph/operation-choice system prompts.
    projected = scoped_java_member_messages(messages, frame)
    scoped = [*(row for row in projected if row.get("role") != "system"),
              instruction, *input_context]
    declarations = [
        row for payload in _java_payloads(scoped)
        for row in payload.get("declared_member_api", ()) if isinstance(row, Mapping)
    ] if field and frame.get("host_source_auxiliary") else ()
    # Keep the model request bounded to one existing method. The same schema
    # is validated at the journal boundary and by the existing source checks.
    schema = {**_MEMBER_SCHEMA, "properties": {"implementation": {
        **_MEMBER_SCHEMA["properties"]["implementation"],
        "minLength": 0 if field and "empty_value" in frame else 1}}}

    def validate(raw):
        from .fixed_template_generation import _validate_native_arguments
        raw = _validate_native_arguments(raw, schema)
        if field:
            from .construction_source_repair import validate_generated_java_source
            body = field_initializer_expression(raw["implementation"], frame)
            source = (frame["empty_value"] if not body.strip() and "empty_value" in frame
                      else frame["prefix"] + body + frame["suffix"])
            try:
                return validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
            except ValueError as exc:
                source = _recover_local_auxiliary_field_call(source, exc, frame, declarations)
                return validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
        # Materialize the exact upstream reader ABI in the host, rather than
        # asking the model to reproduce mandatory source declarations.
        raw = _bind_member_inputs(raw, frame, prelude)
        response = validate_complete_source_member(raw, frame, require_effect)
        source = frame["prefix"] + response["implementation"] + frame["suffix"]
        if source_validator is not None:
            source_validator(source)
        return source

    # Preserve the rejected *body* and actual failure separately from
    # accepted inference rows. The same immutable member can resume repair
    # even when the previous journal stopped before publishing an answer.
    failure_path = None
    failure_identity = None
    if isinstance(router, JournaledConstructionRouter):
        from .construction_direct_writer import _digest, _read_checkpoint, _save_checkpoint
        from .construction_journal import _canonical_messages
        failure_identity = _digest({
            "name": data_name, "messages": _canonical_messages(scoped),
            "schema": schema, "prefix": frame["prefix"], "suffix": frame["suffix"],
        })
        failure_path = router.path.parent / "rejected_members" / (failure_identity + ".json")

    def infer(backend):
        def generate(prompt, suffix):
            kwargs = {}
            if getattr(backend, "supports_java_source_frame", False) is True:
                kwargs["java_source_frame"] = frame if suffix == "_body" else {
                    **frame, "correction": True,
                    **({"decode_recovery": True} if retrying_decode else {}),
                }
            return backend.generate_structured_data(
                "coder", prompt, data_name=data_name + suffix, parameters=schema, **kwargs)

        prompt = scoped
        suffix = "_body"
        decode_recovered = False
        retrying_decode = False
        body_repaired = False
        if failure_path is not None:
            rejected = _read_checkpoint(failure_path, failure_identity)
            if rejected:
                prompt = [*scoped, {"role": "user", "content": json.dumps({
                    "diagnostic": rejected["diagnostic"],
                    "previous_implementation": json.loads(rejected["response_json"]),
                    "immutable_signature": frame["prefix"],
                    "instruction": "Correct this exact rejected member; retain the working statements and original responsibility.",
                }, ensure_ascii=False)}]
                suffix = "_body_resume_repair"
        while True:
            raw = None
            try:
                with repair_reasoning_scope(body_repaired):
                    raw = generate(prompt, suffix)
                accepted = validate(raw)
                if failure_path is not None:
                    failure_path.unlink(missing_ok=True)
                return raw, accepted
            except (StructuredOutputValidationError, ModelBackendError, json.JSONDecodeError) as exc:
                if decode_recovered:
                    raise
                if isinstance(exc, StructuredOutputValidationError):
                    # Schema errors can quote the entire rejected response.
                    diagnostic = (
                        "INVALID_MEMBER_ENVELOPE: the previous response did not fit the "
                        "single implementation string required by the source frame."
                    )
                elif isinstance(exc, json.JSONDecodeError):
                    diagnostic = "INVALID_MEMBER_JSON: return a complete JSON object with one implementation string."
                elif completion_boundary_kind(exc) == OUTPUT_EXHAUSTED:
                    diagnostic = (
                        "INCOMPLETE_MEMBER_OUTPUT: the decoder exhausted its output budget. "
                        "Use one compact implementation with the existing fields and methods."
                    )
                elif _is_degenerate_decode_error(exc):
                    diagnostic = (
                        "MEMBER_DECODE_REPEATED: the decoder repeated content without completing this member. "
                        "Write the necessary executable expression or statements once."
                    )
                else:
                    raise
                raw = None
                decode_recovered = True
                retrying_decode = True
                next_suffix = "_body_decode_recovery"
            except ValueError as exc:
                from .java_region_parser import JavaRegionParseError

                if isinstance(exc, JavaRegionParseError) and raw is not None:
                    # This scoped author previously bypassed the declaration
                    # failure artifact writer. Keep the exact rejected parser
                    # input, including the host wrapper, not only its message.
                    from .construction_source_repair import preserve_failed_java
                    exc.failed_response = json.dumps(raw, ensure_ascii=False, default=str)
                    if frame.get("kind") in {"method", "field"}:
                        preserve_failed_java(
                            exc, getattr(exc, "failed_source", None),
                            kind=frame["kind"], name=data_name,
                            owner="MmmSourceFrame", phase=suffix)
                if raw is not None and failure_path is not None:
                    _save_checkpoint(failure_path, failure_identity, {
                        "diagnostic": str(exc) or type(exc).__name__,
                        "response_json": json.dumps(raw, ensure_ascii=False, default=str),
                    })
                if raw is None or body_repaired:
                    raise
                diagnostic = str(exc)
                if isinstance(exc, JavaRegionParseError) and not field:
                    diagnostic += (
                        "; the parser is checking the assembled host method. "
                        "A method declaration is not a Java statement. Do not "
                        "declare the current method or another method inside "
                        "this body. Use existing signatures only as calls, and "
                        "implement the current duty as executable statements "
                        "without dropping its effects."
                    )
                    if source_producer:
                        # Preserve the rejected class in diagnostics. Feeding
                        # it to the coder makes it continue editing that class.
                        raw = None
                        prompt = scoped
                if diagnostic == "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED":
                    diagnostic += (
                        ": publish the result of this member's declared duty through its owned "
                        "state or the verified operation for that duty. A local calculation "
                        "or a return with no publication leaves the duty incomplete."
                    )
                body_repaired = True
                retrying_decode = False
                next_suffix = "_body_validation_correction"

            # A broken decode and a complete but invalid Java body get one
            # attempt each. Only the accepted body becomes a journal entry.
            prompt = [*prompt, {"role": "user", "content": json.dumps({
                "diagnostic": diagnostic,
                "previous_implementation": raw,
                "immutable_signature": frame["prefix"],
                "instruction": (
                    "Implement the original duty with the recorded owners and callable signatures. "
                    + ("Return only the field initializer expression." if field else
                       "Return only executable Java statements inside the fixed member braces.")
                ),
            }, ensure_ascii=False, default=str)}]
            suffix = "_body_correction" if suffix == "_body" else next_suffix

    if isinstance(router, JournaledConstructionRouter):
        return router.generate_validated_structured_data(
            "coder", scoped, data_name=data_name + "_scoped_body",
            parameters=schema, validate=validate, infer=infer)
    return infer(router)[1]


def journaled_source_member_transaction(journal, messages, *, data_name, frame,
                                        require_effect=True, typed_compiler=None,
                                        owner=None, purpose=None, declarations=(), class_headers=None):
    """The typed compiler journals the accepted graph and independently lowers it."""
    return recover_complete_source_member(
        journal, messages, data_name=data_name, frame=frame,
        require_effect=require_effect, typed_compiler=typed_compiler,
        owner=owner, purpose=purpose, declarations=declarations, class_headers=class_headers)
