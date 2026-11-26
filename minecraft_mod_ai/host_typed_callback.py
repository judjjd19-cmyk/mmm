"""Typed graph backend for callback expressions and guarded effect receipts.

Only real callback parameters and inspected member IDs can enter a graph.
The synthetic value/void signature is a host-owned validation view; it is
never emitted as a new Java member in the generated mod.
"""
from __future__ import annotations

import hashlib
import json

from .host_typed_member_author import _contract_from_declaration
from .java_region_parser import _parse, _class_body, _text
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
    if any(n["op"] in {"assign", "declare", "lambda", "constructor_call",
                       "block", "if", "while", "do_while", "for", "foreach",
                       "switch", "throw", "try", "synchronized", "break", "continue"}
           for n in nodes):
        raise ValueError("CALLBACK_TYPED_VALUE_SIDE_EFFECT")


def _effect_graph(nodes):
    # The host alone returns the runtime effect receipt.
    if any(n["op"] in {"return", "lambda"} for n in nodes):
        raise ValueError("CALLBACK_TYPED_EFFECT_RETURN_HOST_OWNED")


def _render_effect_receipt(source, actual_frame, *, receipt):
    from .host_callback_body import _effect_operation, _validate_state
    raw, body = _body(source)
    inserts = []
    pending = list(body.named_children)
    while pending:
        node = pending.pop()
        if node.type in {"lambda_expression", "class_body"}:
            continue
        if node.type == "expression_statement" and node.named_children:
            expr = node.named_children[0]
            action = {"method_invocation": "call", "assignment_expression": "assign"}.get(expr.type)
            if action and _effect_operation(action, _text(raw, node)):
                # Renderer always braces control-flow bodies. Never append a
                # receipt to a for-header or another unbraced expression.
                if node.parent.type != "block":
                    raise ValueError("CALLBACK_TYPED_EFFECT_STATEMENT_SCOPE")
                inserts.append(node.end_byte)
        pending.extend(node.named_children)
    if not inserts:
        raise ValueError("CALLBACK_TYPED_EFFECT_REQUIRED")
    start, end = body.start_byte + 1, body.end_byte - 1
    content = raw[start:end]
    if receipt:
        name = "__mmmTypedEffectApplied"
        while name.encode() in raw:
            name += "_"
        for offset in sorted(inserts, reverse=True):
            at = offset - start
            content = content[:at] + ("\n" + name + " = true;").encode() + content[at:]
        content = ("boolean " + name + " = false;\n").encode() + content + ("\nreturn " + name + ";").encode()
    result = actual_frame["prefix"] + content.decode() + actual_frame["suffix"]
    _validate_state(result, actual_frame)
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
        result.update(kind="method", prefix=header + " {\n", suffix="\n}")
        return result

    def value(self, router, messages, *, data_name, frame, java_type, purpose, extra=(), validate=None):
        view = self._view(frame, java_type, extra=extra)
        def check(source):
            expr = _single_return(source)
            if validate is not None:
                validate(expr)
        source = self.compiler.author(
            router, messages, data_name=data_name, frame=view, owner=self.owner,
            purpose=purpose, declarations=self.declarations, class_headers=self.headers,
            graph_validator=_single_value_graph, source_validator=check,
            validation_identity="callback-value-v1:" + java_type)
        return _single_return(source)

    def predicate(self, router, messages, *, data_name, frame, rejected=None):
        from .host_callback_body import _validate_state, _same_compiled_member, validate_runtime_observation_predicate
        from .host_source_callback_values import verify_callback_trigger_value_uses
        from .host_callback_state_context import render_callback_state_context
        behavior = frame.get("host_behavior_contract") or {}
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
        view = self._view(frame, "void")
        def lower(source):
            result = _render_effect_receipt(source, frame, receipt=receipt)
            if rejected is not None and _same_compiled_member(result, rejected):
                raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
            return result
        source = self.compiler.author(router, messages, data_name=data_name + "_typed_effect",
            frame=view, owner=self.owner, purpose=str(behavior.get("effects") or behavior.get("intent") or "Implement the original callback effect"),
            declarations=self.declarations, class_headers=self.headers, require_effect=True,
            graph_validator=_effect_graph, source_validator=lower,
            validation_identity="callback-effect-v1:" + str(receipt))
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
