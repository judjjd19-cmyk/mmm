"""Typed graph backend for callback expressions and guarded effect receipts.

Only real callback parameters and inspected member IDs can enter a graph.
The synthetic value/void signature is a host-owned validation view; it is
never emitted as a new Java member in the generated mod.
"""
from __future__ import annotations

import json

from .host_typed_member_author import _contract_from_declaration
from .java_region_parser import _parse, _class_body, _text
from .construction_operation_choices import OPERATION_SCOPES
from .construction_source_repair import validate_generated_java_source


def _body(source):
    raw, tree = _parse("class MmmTypedCallback { \n" + source + "\n}")
    members = _class_body(tree).named_children
    if len(members) != 1 or members[0].type != "method_declaration":
        raise ValueError("CALLBACK_TYPED_MEMBER_REQUIRED")
    return raw, members[0].child_by_field_name("body")


def _single_return(source):
    raw, body = _body(source)
    statements = [n for n in body.named_children if n.type not in {"line_comment", "block_comment"}]
    if len(statements) != 1 or statements[0].type != "return_statement":
        raise ValueError("CALLBACK_TYPED_SINGLE_VALUE_REQUIRED")
    values = statements[0].named_children
    if len(values) != 1:
        raise ValueError("CALLBACK_TYPED_SINGLE_VALUE_REQUIRED")
    return _text(raw, values[0])


def _single_value_graph(nodes):
    refs = {ref for n in nodes for ref in n["input_refs"]}
    roots = [n for n in nodes if n["node_id"] not in refs]
    if len(roots) != 1 or roots[0]["op"] != "return" or len(roots[0]["input_refs"]) != 1:
        raise ValueError("CALLBACK_TYPED_SINGLE_VALUE_REQUIRED")
    if any(n["op"] not in OPERATION_SCOPES["single_value"] for n in nodes):
        raise ValueError("CALLBACK_TYPED_VALUE_SIDE_EFFECT")


def _effect_graph(nodes):
    # The host alone returns the runtime effect receipt.
    if any(n["op"] not in OPERATION_SCOPES["callback_effect"] for n in nodes):
        raise ValueError("CALLBACK_TYPED_EFFECT_RETURN_HOST_OWNED")


def _effect_exit_nodes(raw, body):
    """A void early exit is valid control flow, not a model-owned receipt."""
    exits = []
    pending = list(body.named_children)
    while pending:
        node = pending.pop()
        if node.type in {"lambda_expression", "class_declaration",
                         "class_body", "method_declaration"}:
            raise ValueError("CALLBACK_TYPED_EFFECT_RETURN_HOST_OWNED")
        if node.type == "return_statement":
            if any(n.type not in {"line_comment", "block_comment"}
                   for n in node.named_children):
                raise ValueError("CALLBACK_TYPED_EFFECT_RETURN_HOST_OWNED")
            exits.append(node)
        if node.type == "identifier" and _text(raw, node).startswith(
                ("__mmmHostEffectApplied", "__mmmTypedEffectApplied", "__mmmTypedEffectExit")):
            raise ValueError("CALLBACK_EXPRESSION_HOST_OWNED_RECEIPT")
        pending.extend(node.named_children)
    return exits


def _render_effect_receipt(source, actual_frame, *, receipt, state_prelude=()):
    from .host_callback_body import _require_canonical_state_effects, _validate_state
    from .host_java_statement_author import reachable_effect_spans
    from .source_owned_producers import frame_source_owner_effect
    raw, body = _body(source)
    start, end = body.start_byte + 1, body.end_byte - 1
    content = raw[start:end]
    spans = reachable_effect_spans(
        content.decode(), source_connection=bool(actual_frame.get("host_single_source_record")),
        owned_fields=actual_frame.get("host_source_owner_fields", ()),
        owned_method_effect=frame_source_owner_effect(actual_frame),
    )
    exits = _effect_exit_nodes(raw, body)
    inserts = []
    pending = list(body.named_children)
    while pending:
        node = pending.pop()
        if node.type in {"lambda_expression", "class_body"}:
            continue
        if node.type == "identifier" and _text(raw, node).startswith(
                ("__mmmHostEffectApplied", "__mmmTypedEffectApplied")):
            raise ValueError("CALLBACK_EXPRESSION_HOST_OWNED_RECEIPT")
        if (node.start_byte - start, node.end_byte - start) in spans:
            # Do not insert a receipt in a for-header or unbraced branch.
            if node.type != "expression_statement" or node.parent.type != "block":
                raise ValueError("CALLBACK_TYPED_EFFECT_STATEMENT_SCOPE")
            inserts.append(node.end_byte)
        pending.extend(node.named_children)
    if not inserts:
        raise ValueError("CALLBACK_TYPED_EFFECT_REQUIRED")
    if receipt:
        name = "__mmmTypedEffectApplied"
        while name.encode() in raw:
            name += "_"
        # Keep one host-owned return, even for an early exit after a
        # mutation. A labelled block preserves Java finally execution before
        # returning the receipt; returning the flag at each exit would not.
        label = "__mmmTypedEffectExit"
        while label.encode() in raw:
            label += "_"
        edits = [(offset - start, offset - start, ("\n" + name + " = true;").encode())
                 for offset in inserts]
        edits.extend((node.start_byte - start, node.end_byte - start,
                      ("break " + label + ";").encode()) for node in exits)
        for lo, hi, replacement in sorted(edits, reverse=True):
            content = content[:lo] + replacement + content[hi:]
        if exits:
            content = (label + ": {\n").encode() + content + b"\n}\n"
        content = ("boolean " + name + " = false;\n").encode() + content + ("\nreturn " + name + ";").encode()
    result = actual_frame["prefix"] + "\n".join(state_prelude) + "\n" + content.decode() + actual_frame["suffix"]
    _validate_state(result, actual_frame)
    if receipt:
        # Scoped source and typed callbacks share the same mandatory state
        # coverage contract. An unrelated side effect cannot discharge it.
        _require_canonical_state_effects(result, actual_frame)
    return validate_generated_java_source(result, actual_frame, actual_frame["prefix"], actual_frame["suffix"])


class CallbackTypedBackend:
    def __init__(self, compiler, *, owner, declarations=(), class_headers=None):
        self.compiler, self.owner = compiler, owner
        self.declarations, self.headers = list(declarations), class_headers or {}

    def _view(self, frame, java_type, *, extra=()):
        # Do not put mutable collectors or API index object addresses into
        # the graph checkpoint identity. The compiler separately hashes ABI.
        result = {k: v for k, v in frame.items()
                  if k not in {"host_callback_api", "host_runtime_mutation_receipts",
                               "host_verified_runtime_mutation_candidates"}}
        contract = _contract_from_declaration("", self.owner, "method", frame=frame)
        params = list(contract["parameters"])
        used = {p["name"] for p in params}
        for name, kind in extra:
            if name in used:
                raise ValueError("CALLBACK_TYPED_INPUT_COLLISION: " + name)
            params.append({"name": name, "type": kind})
            used.add(name)
        header = "private " + ("static " if contract["static"] else "") + java_type
        name = "mmmTypedCallbackSlot"
        reserved = {row.get("name") for row in self.declarations}
        while name in reserved:
            name += "_"
        header += " " + name + "(" + ", ".join(p["type"] + " " + p["name"] for p in params) + ")"
        if contract["throws"]:
            header += " throws " + ", ".join(contract["throws"])
        if "host_callback_state_owners" in frame:
            from .host_callback_state_context import render_callback_state_context
            code, context = render_callback_state_context(frame)
            result["host_typed_state_context"] = context if code and context in dict(extra) else None
        result.update(kind="method", prefix=header + " {\n", suffix="\n}")
        return result

    def value(self, router, messages, *, data_name, frame, java_type, purpose, extra=(), validate=None):
        view = self._view(frame, java_type, extra=extra)
        from .host_callback_body import parse_expression
        from .host_java_member_escalation import author_scoped_source_body
        def checked(source):
            expr = parse_expression(_single_return(source), predicate=java_type == "boolean")
            if validate is not None:
                validate(expr)
        # The host still owns the signature and enforces a single expression.
        # Compose the whole expression once rather than generating each
        # receiver, operator and argument in a separate model turn.
        # This backend authors one Java return statement, not the old
        # operation-choice JSON. Preserve the authoritative user payloads.
        scoped = [*(row for row in messages if row.get("role") != "system"),
                  {"role": "user", "content": json.dumps({
            "current_unit_purpose": purpose,
            "declared_member_api": self.declarations,
            "host_scoped_body_directive": "Return exactly one Java return statement with the requested typed value. Do not mutate state or dispatch events.",
        }, ensure_ascii=False, default=str)}]
        source = author_scoped_source_body(router, scoped, data_name=data_name + "_scoped_value",
            frame=view, require_effect=False, source_validator=checked)
        return _single_return(source)

    def predicate(self, router, messages, *, data_name, frame, rejected=None):
        from .host_callback_body import _validate_state, _same_compiled_member, validate_runtime_observation_predicate
        from .host_source_callback_values import verify_callback_trigger_value_uses
        from .host_callback_state_context import render_callback_state_context
        behavior = frame.get("host_behavior_contract") or {}
        # A predicate may read state it guards, but cannot mutate it.
        frame = {**frame, "host_behavior_contract": {**behavior,
            "state_reads": list(dict.fromkeys([*(behavior.get("state_reads") or ()),
                                              *(behavior.get("state_writes") or ())])),
            "state_writes": [], "runtime_state_writes": []}}
        context_code, context_name = render_callback_state_context(frame)
        extra = [(context_name, "java.util.Map<java.lang.String, java.lang.Object>")] if context_code else []
        def lower(expr):
            setup = "\n".join(context_code) + "\n" if context_code and context_name in expr else ""
            source = frame["prefix"] + setup + "return " + expr + ";" + frame["suffix"]
            if rejected is not None and _same_compiled_member(source, rejected):
                raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
            if not frame.get("host_runtime_value_inputs"):
                validate_runtime_observation_predicate(messages, expr)
            _validate_state(source, frame)
            verify_callback_trigger_value_uses(behavior, frame.get("host_runtime_value_inputs") or (), source)
            return validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
        expr = self.value(router, messages, data_name=data_name + "_typed_condition",
                          frame=frame, java_type="boolean", extra=extra,
                          purpose=str(behavior.get("trigger") or behavior.get("intent") or "Evaluate the original callback condition"),
                          validate=lower)
        return lower(expr)

    def effect(self, router, messages, *, data_name, frame, receipt, rejected=None):
        from .host_callback_body import _same_compiled_member
        behavior = frame.get("host_behavior_contract") or {}
        from .host_callback_state_context import render_callback_state_context
        context_code, context_name = render_callback_state_context(frame, failure_return="return false;" if receipt else "return;")
        extra = [(context_name, "java.util.Map<java.lang.String, java.lang.Object>")] if context_code else []
        view = self._view(frame, "void", extra=extra)
        def lower(source):
            result = _render_effect_receipt(source, frame, receipt=receipt, state_prelude=context_code)
            if rejected is not None and _same_compiled_member(result, rejected):
                raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
            return result
        from .host_java_member_escalation import author_scoped_source_body
        def checked(source):
            raw, body = _body(source)
            _effect_exit_nodes(raw, body)
            lower(source)
        scoped = [*(row for row in messages if row.get("role") != "system"),
                  {"role": "user", "content": json.dumps({
            "current_unit_purpose": str(behavior.get("effects") or behavior.get("intent") or "Implement the original callback effect"),
            "declared_member_api": self.declarations,
            "host_scoped_body_directive": "Write the complete callback effect body. The host owns the return receipt. Use braces for every control-flow body. A bare return; may exit early; the host lowers it to the correct receipt path. Never return a value, write the receipt flag, or declare a lambda or nested type.",
            "previous_implementation": rejected,
        }, ensure_ascii=False, default=str)}]
        source = author_scoped_source_body(router, scoped, data_name=data_name + "_scoped_effect",
            frame=view, require_effect=True, source_validator=checked)
        return lower(source)

def compile_standalone_value(router, messages, *, symbols, parameters, java_type,
                             data_name, purpose, validate=None, target_path=None):
    """Compile a static typed value view of the real callback ABI.

    No synthetic receiver is usable in the emitted expression. The actual
    consumer supplies exactly the inspected parameters and return type.
    """
    from .host_typed_member_author import HostTypedMemberCompiler
    from .java_operation_ir import identifier
    params = [{"name": identifier(p["name"]), "type": p["type"]}
              for p in parameters]
    if not target_path:
        client = any((symbols.get(p["type"], {}).get("side") == "CLIENT"
                      or p["type"].startswith("net.minecraft.client.")) for p in params)
        target_path = "src/" + ("client" if client else "main") + "/java/MmmTypedValue.java"
    owner = "mmm.synthetic.MmmTypedValue"
    compiler = HostTypedMemberCompiler(symbols, outer_owner=owner, target_path=target_path)
    frame = {"kind": "method",
             "prefix": "private static " + java_type + " mmmValue("
                       + ", ".join(p["type"] + " " + p["name"] for p in params) + ") {\n",
             "suffix": "\n}"}
    return CallbackTypedBackend(compiler, owner="MmmTypedValue").value(
        router, messages, data_name=data_name, frame=frame,
        java_type=java_type, purpose=purpose, validate=validate)
