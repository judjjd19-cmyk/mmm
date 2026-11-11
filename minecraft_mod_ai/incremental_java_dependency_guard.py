"""Generated Java call graph admissibility and effect dependency validation."""
from __future__ import annotations

from .incremental_java_history import walk_nodes


def _parameters(row):
    metadata = row.get("metadata") or row
    return tuple(
        str(p.get("type", "") if isinstance(p, dict) else p)
        .strip().replace("...", "[]")
        for p in metadata.get("parameters", ())
    )


def _owner_matches(actual, expected):
    actual = str(actual or "").replace("$", ".")
    expected = str(expected or "").replace("$", ".")
    return actual == expected or ("." not in actual and actual == expected.rsplit(".", 1)[-1]) or (
        "." not in expected and expected == actual.rsplit(".", 1)[-1]
    )


def _resolved_target(node, members):
    by_id = {member["id"]: member for member in members}
    identity = node.get("target_member_id")
    if identity in by_id:
        return identity
    if node.get("op") != "call":
        return None
    contract = node.get("call_contract") or {}
    receiver = str(node.get("receiver") or "")
    if receiver not in {"", "this"} and not receiver.endswith(".this"):
        return None
    candidates = [m["id"] for m in members
                  if m.get("kind") == "method"
                  and m.get("name") == node.get("method")
                  and _owner_matches(m.get("owner"), contract.get("owner", m.get("owner")))
                  and (not contract or _parameters(m) == _parameters(contract))]
    return candidates[0] if len(candidates) == 1 else None


def _record_generated_call(builder, identifier):
    """Retain generated helper calls embedded in Java value expressions."""
    ids = {row["id"] for row in (builder.program or {}).get("members", ())}
    if identifier not in ids or not getattr(builder, "drafts", ()):
        return
    node = builder.drafts[-1]
    used = node.setdefault("invoked_generated_member_ids", [])
    if identifier not in used:
        used.append(identifier)


def _targets(node, members):
    valid = {row["id"] for row in members}
    explicit = node.get("target_member_id")
    result = [explicit] if explicit in valid else []
    for identity in node.get("invoked_generated_member_ids") or ():
        if identity in valid and identity not in result:
            result.append(identity)
    if node.get("op") == "call":
        inferred = _resolved_target(node, members)
        if inferred and inferred not in result:
            result.append(inferred)
    return result


def _reaches(members, start, destination):
    by_id = {member["id"]: member for member in members}
    pending, seen = [start], set()
    while pending:
        current = pending.pop()
        if current == destination:
            return True
        if current in seen or current not in by_id:
            continue
        seen.add(current)
        for node in walk_nodes(by_id[current].get("body") or ()):
            for target in _targets(node, members):
                if target not in seen:
                    pending.append(target)
    return False


def selectable_generated_call(builder, row, *, require_effect=False):
    """Do not delegate to active callbacks or create generated recursion cycles."""
    if row.get("kind") != "METHOD":
        return True
    members = (builder.program or {}).get("members") or ()
    current = builder.member or {}
    by_id = {member["id"]: member for member in members}
    target = by_id.get(row.get("id"))
    if target is None:
        # A generated method may also appear via the indexed API without its
        # host member_id. Resolve the exact signature before treating it as an
        # unrelated platform call; otherwise inert helpers bypass effect checks.
        aliases = [member for member in members
                   if member.get("kind") == "method"
                   and member.get("name") == row.get("name")
                   and _owner_matches(member.get("owner"), row.get("owner"))
                   and _parameters(member) == _parameters(row)]
        if len(aliases) == 1:
            target = aliases[0]
        else:
            # Indexed API can alias the declaration currently being authored.
            if (current.get("kind") == "method"
                    and current.get("name") == row.get("name")
                    and _owner_matches(current.get("owner"), row.get("owner"))
                    and _parameters(current) == _parameters(row)):
                return False
            return True
    if target.get("registrar") or target.get("event"):
        return False
    if target["id"] == current.get("id") or target.get("implementation_status") == "authoring":
        return False
    # The host must never publish a completed, bodyless non-void helper as a
    # callable implementation. It cannot compile or satisfy the caller, even
    # though its declaration exists in the generated-method catalog.
    if (target.get("implementation_status") == "complete"
            and not target.get("body")
            and target.get("metadata", {}).get("return_type", "void") != "void"):
        return False
    if current.get("id") in by_id and _reaches(members, target["id"], current["id"]):
        return False
    if require_effect:
        # A statement call must contribute a reachable effect, not merely
        # invoke a completed void stub or discard a calculated return value.
        # Pending forward declarations are allowed but do not prove an effect until implemented.
        if target.get("implementation_status") == "complete":
            from .incremental_java_author import _member_has_potential_effect
            if not _member_has_potential_effect(target, program=builder.program):
                return False
    return True
