"""Lower grounded feature effects against the materialized server API.

The model owns the event, predicates and values. The host owns the inventory
transaction, its operand types, ordering, overflow policy and final decision.
"""
from __future__ import annotations

import json

from .native_inventory_transaction import HOST_METHODS
from .native_inventory_views import inventory_writes


def _action(row):
    keys = ("trigger", "effects", "state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes")
    action = {k: row[k] for k in keys if row.get(k)}
    if not action.get("effects") and row.get("intent"):
        action["effects"] = row["intent"]
    return action


def feature_state_api(context):
    api = [(unit["owner"], unit["name"])
           for units in context.get("source_pages", {}).values() for unit in units
           if unit.get("kind") == "method" and unit.get("public") and unit.get("static")
           and unit["owner"].endswith(".AuthoredStateModel")]
    owners = {owner for owner, _ in api}
    if len(owners) != 1:
        return None, set()
    return owners.pop(), {name for _, name in api}


def grounded_actions(bindings):
    return [row for row in json.loads(bindings.get("construction_behaviors_json") or "[]")
            if row.get("source_status", "grounded") == "grounded" and (row.get("effects") or row.get("intent"))]


def bind_feature_operations(payload, bindings, project, rows, owner, ports, transfers):
    actions = [{**_action(row), **transfers.get(row.get("behavior_id"), {})} for row in rows]
    payload["gameplay_actions"] = actions
    if ports:
        payload["shared_state"] = {"owner": owner, "fields": ports}
    if transfers:
        payload["transfer_api"] = (
            "Call the supplied private method for each bound action. Pass positive counts and nonempty "
            "lists only. The host stages the transfer once, then invokes finish. Put canonical state "
            "changes there and return the final world operation's boolean. Use () -> true if none. "
            "False rolls back inventory and canonical state. Avoid irreversible effects before success.")
        runtime = json.loads(bindings.get("runtime_state_bindings_json") or "{}")
        if all("call" in action or not inventory_writes(row, runtime)
               for row, action in zip(rows, actions, strict=True)):
            payload.pop("inventory_exchange", None)
            payload.pop("inventory_staging", None)
    return _visible_api(project, owner, ports, payload)


def _visible_api(project, owner, ports, payload):
    if not owner or not (ports or payload.get("transfer_api")):
        return project
    names = {"readState_" + port["name"] for port in ports}
    names.update("writeState_" + port["name"] for port in ports if port["access"] == "read/write")
    if "inventory_exchange" in payload:
        names.add("exchangeInventory")
    if "inventory_staging" in payload:
        names.update(HOST_METHODS)
    return [row for row in project if not row.startswith(owner + " :: ")
            or row.split("(", 1)[0].split()[-1] in names]


def scoped_evidence(records, payload):
    # The inspected classpath contains the whole host. The scoped method
    # declarations already travel with every repair, including javac failures.
    if "shared_state" not in payload and "transfer_api" not in payload:
        return records
    return [item for item in records if not item["verified_class"].endswith(".AuthoredStateModel")]


def assemble_feature(source, helpers):
    # Keep generated bodies outside all model edit ranges. The existing
    # java file assembler emits the final class brace after all model text.
    if not helpers:
        return source
    head, _, tail = source.rpartition("}")
    return head + "\n".join(helpers) + "\n}" + tail
