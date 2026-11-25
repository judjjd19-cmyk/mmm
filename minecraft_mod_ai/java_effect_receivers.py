"""Receiver origin helpers for structural Java effect and source-flow proofs.

This is not Java type inference. The root of a receiver chain lets both
proofs exclude mutations to a local temporary through its fields, array
elements or fluent methods, instead of mistaking them for external effects.
"""
from __future__ import annotations


def receiver_base(node):
    while node is not None:
        if node.type in {"field_access", "method_invocation"}:
            owner = node.child_by_field_name("object")
            if owner is None:
                return node
            node = owner
        elif node.type == "array_access":
            node = node.child_by_field_name("array")
        elif node.type in {"parenthesized_expression", "cast_expression"}:
            if node.type == "cast_expression":
                node = node.child_by_field_name("value")
            else:
                node = node.named_children[0] if len(node.named_children) == 1 else None
        else:
            return node
    return None
