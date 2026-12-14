"""Bind a source-owned material port to an existing native inventory producer."""
from __future__ import annotations

import json
from copy import deepcopy

from .material_source_ports import checked_material_source_ports


def source_inventory_items(plan):
    design = getattr(plan, "content_design", {})
    mod_id = design.get("_mod_id")
    if not mod_id:
        return {}
    return {mod_id + ":" + item: entry for item, entry in checked_material_source_ports(design).items()
            if entry["origin"] == "inventory_grant"}


def bind_source_inventory_ports(router, plan, candidates, receipts):
    """Select an actual existing occurrence and correct an omitted grant port.

    A source witness does not authorize creation of an unrelated callback.
    The result only binds actual admitted actors; SOURCE_REQUIRED remains
    unresolved rather than becoming a fabricated inventory producer.
    """
    from .native_inventory_plan import _receipt, _slot_selection, OPERATIONS
    from .fixed_template_generation import generate_fixed_template_value
    from jsonschema import Draft202012Validator

    sources = source_inventory_items(plan)
    if not sources:
        return receipts
    bound, groups = {}, {}
    for item, source in sources.items():
        matches = {bid: row for bid, row in candidates.items()
                   if row["requirement_id"] == source["producer_requirement"]
                   and bid in receipts and not receipts[bid].get("conversion")}
        previous = [bid for bid in matches if receipts[bid].get("material_outputs", {}).get(item)
                    == source["source_sha256"]]
        if len(previous) == 1:
            bound.setdefault(previous[0], {})[item] = source["source_sha256"]
        elif matches:
            key = source["witness_ref"]
            group = groups.setdefault(key, {"items": {}, "matches": matches})
            group["items"][item] = source

    def select(items, matches):
        # Stable item IDs are keys in the host schema, not model-authored IDs.
        fields = {item: {"type": "string", "enum": ["SOURCE_REQUIRED", *matches]}
                  for item in items}
        schema = {"type": "object", "properties": fields, "required": list(fields),
                  "additionalProperties": False}
        from .content_relation_adjudication import _relation_page_requires_split
        first = next(iter(items.values()))
        context = {"source_witness": first["witness"],
                   "materials": {item: {"consumer_requirements": row["consumer_requirements"]}
                                 for item, row in items.items()},
                   "existing_occurrences": matches,
                   "existing_inventory_contracts": {bid: receipts[bid] for bid in matches}}
        if len(items) > 1 and _relation_page_requires_split(router, list(items), context, schema):
            names = list(items)
            mid = len(names) // 2
            return {**select({k: items[k] for k in names[:mid]}, matches),
                    **select({k: items[k] for k in names[mid:]}, matches)}
        answer = generate_fixed_template_value(router, "planner", (
            {"role": "system", "content": (
                "Select the actual existing inventory-grant occurrence for each exact "
                "material and original source record. Do not select planting, input "
                "consumption, passive display, unrelated callbacks, or a different physical "
                "activation. Use SOURCE_REQUIRED if no actual occurrence matches. "
                "Never create a new event or another item identity.")},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ), response_schema=schema, enable_tools=False,
            description="Bind source material outputs to real inventory callbacks")
        Draft202012Validator(schema).validate(answer)
        return answer

    for group in groups.values():
        for item, chosen in select(group["items"], group["matches"]).items():
            if chosen != "SOURCE_REQUIRED":
                bound.setdefault(chosen, {})[item] = sources[item]["source_sha256"]
    result = deepcopy(receipts)
    for bid, items in bound.items():
        prior = result[bid]
        operations = [op for op in OPERATIONS if op in prior["operations"] or op == "grant_inventory"]
        # Without independently authorized overflow, retain the safe
        # inventory-only transaction. Do not mutate inventory directly.
        result[bid] = _receipt(candidates[bid], operations,
            _slot_selection(plan.request_scope, bid, operations),
            prior.get("delivery") or "inventory_only", material_outputs=items)
    return result


MATERIAL_ITEMS = "__mmmRegisteredMaterialItems"
MATERIAL_ITEM_MAP = "java.util.Map<java.lang.String, net.minecraft.world.item.Item>"
STACK_LIST = "java.util.List<net.minecraft.world.item.ItemStack>"


def material_value_inputs(frame):
    # The typed value compiler receives actual Item objects under a
    # host-owned argument, not a second registry-identity authoring task.
    import re
    if re.search(r"\b" + MATERIAL_ITEMS + r"\b", frame.get("prefix", "")):
        raise ValueError("NATIVE_MATERIAL_VALUE_INPUT_COLLISION")
    return [(MATERIAL_ITEMS, MATERIAL_ITEM_MAP)]


def require_material_value_input(expression):
    from .java_region_parser import _parse, _text, _walk_named
    raw, root = _parse("class Probe { Object value() { return " + expression + "; } }")
    if not any(node.type == "identifier" and _text(raw, node) == MATERIAL_ITEMS
               for node in _walk_named(root)):
        raise ValueError("NATIVE_MATERIAL_VALUE_INPUT_REQUIRED")


def bound_material_value(expression, outputs):
    """The host, not the model, resolves the exact registered Item objects."""
    if not outputs:
        raise ValueError("NATIVE_MATERIAL_OUTPUT_PORT_INVALID")
    registry = "net.minecraft.core.registries.BuiltInRegistries.ITEM"
    locations = {item: "net.minecraft.resources.Identifier.parse(" + json.dumps(item) + ")"
                 for item in sorted(outputs)}
    entries = ", ".join("java.util.Map.entry(" + json.dumps(item) + ", "
                        + registry + ".getValue(" + location + "))"
                        for item, location in locations.items())
    registered = " && ".join(registry + ".containsKey(" + location + ")"
                             for location in locations.values())
    # A missing registry entry must not evaluate Map.entry(null), invoke
    # the model expression, or begin a world/inventory transaction.
    return ("(" + registered + " ? ((java.util.function.Function<"
            + MATERIAL_ITEM_MAP + ", " + STACK_LIST + ">) ("
            + MATERIAL_ITEMS + " -> " + expression + ")).apply(java.util.Map.ofEntries("
            + entries + ")) : java.util.List.<net.minecraft.world.item.ItemStack>of())")


def material_grant_value(expression, outputs):
    """Preserve actual stack count/metadata, but forbid substituting the material.

    At least one source-bound material must be among the produced stacks.
    Valid other byproducts remain intact. The existing transaction rejects
    the empty list, before changing inventory or the physical world.
    """
    ids = ", ".join(json.dumps(item) for item in sorted(outputs))
    return ("java.util.Optional.<java.util.List<net.minecraft.world.item.ItemStack>>ofNullable("
            + expression + ").filter(__mmmMaterialStacks -> "
            "__mmmMaterialStacks.stream().anyMatch(__mmmMaterialStack -> "
            "__mmmMaterialStack != null && !__mmmMaterialStack.isEmpty() && "
            "java.util.Set.of(" + ids + ").contains(net.minecraft.core.registries.BuiltInRegistries.ITEM"
            ".getKey(__mmmMaterialStack.getItem()).toString()))).orElse(java.util.List.of())")


def verify_material_grant(raw, statement, outputs, owner, method):
    """Rebuild the exact host guard around its typed expression on replay."""
    from .java_region_parser import _text, _walk_named, class_body_token_identity
    calls = [n for n in _walk_named(statement) if n.type == "method_invocation"
             and n.child_by_field_name("name") is not None
             and _text(raw, n.child_by_field_name("name")) == method
             and n.child_by_field_name("object") is not None
             and _text(raw, n.child_by_field_name("object")) == owner]
    if len(calls) != 1:
        raise ValueError("NATIVE_MATERIAL_GRANT_GUARD_DRIFT")
    arguments = calls[0].child_by_field_name("arguments").named_children
    if len(arguments) != 1:
        raise ValueError("NATIVE_MATERIAL_GRANT_GUARD_DRIFT")
    outer = arguments[0]
    # Use the nested receiver chain, not arbitrary matches inside the model's
    # returned expression. The outermost Optional is always host-owned.
    chain = []
    node = outer
    for name in ("orElse", "filter", "ofNullable"):
        if (node is None or node.type != "method_invocation"
                or node.child_by_field_name("name") is None
                or _text(raw, node.child_by_field_name("name")) != name):
            raise ValueError("NATIVE_MATERIAL_GRANT_GUARD_DRIFT")
        chain.append(node)
        node = node.child_by_field_name("object")
    value = chain[-1].child_by_field_name("arguments").named_children
    if len(value) != 1:
        raise ValueError("NATIVE_MATERIAL_GRANT_GUARD_DRIFT")
    def identity(expr):
        return class_body_token_identity("void proof() { Object result = " + expr + "; }")
    # The argument itself is also host-owned. Previously a changed inner
    # registry map, lambda parameter or unbound lookup could be accepted
    # because only the Optional filter was reconstructed. Recover the
    # model's expression from the outer host lambda and reconstruct BOTH
    # envelopes; an inner model lambda cannot authorize a different map.
    lambdas = [n for n in _walk_named(value[0]) if n.type == "lambda_expression"]
    if not lambdas:
        raise ValueError("NATIVE_MATERIAL_VALUE_BINDING_DRIFT")
    host_lambda = min(lambdas, key=lambda n: n.start_byte)
    body = host_lambda.child_by_field_name("body")
    if body is None or body.type == "block":
        raise ValueError("NATIVE_MATERIAL_VALUE_BINDING_DRIFT")
    expression = _text(raw, body)
    require_material_value_input(expression)
    binding = bound_material_value(expression, outputs)
    if identity(_text(raw, value[0])) != identity(binding):
        raise ValueError("NATIVE_MATERIAL_VALUE_BINDING_DRIFT")
    expected = material_grant_value(binding, outputs)
    if identity(_text(raw, outer)) != identity(expected):
        raise ValueError("NATIVE_MATERIAL_GRANT_GUARD_DRIFT")
