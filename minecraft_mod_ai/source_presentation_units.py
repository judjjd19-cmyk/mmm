"""Host-owned declaration identities for synchronized presentation recipients."""
import json
import re
from collections import defaultdict


def required_presentation_recipient_units(spec):
    bindings = spec.get("bindings") or {}
    endpoints = json.loads(bindings.get("source_presentation_delivery_json") or "[]")
    if not endpoints:
        return []
    if str(spec.get("side") or "").upper() != "CLIENT" or not bindings.get("source_presentation_entrypoint"):
        raise ValueError("SOURCE_PRESENTATION_RECIPIENT_SIDE_INVALID")
    records = {row["record_ref"]: row["record"] for row in json.loads(
        bindings.get("source_platform_records_json") or "[]")}
    package, _, outer = bindings["source_presentation_entrypoint"].rpartition(".")
    groups = defaultdict(list)
    identities = {}
    for endpoint in endpoints:
        name = endpoint["class_name"]
        ref = endpoint["presentation_ref"]
        identity = (ref, endpoint["recipient"])
        if (not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name)
                or name == outer or ref not in records
                or endpoint["owner"] != package + ".AuthoredNetworkClient"
                or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", endpoint["getter"])):
            raise ValueError("SOURCE_PRESENTATION_RECIPIENT_CONTRACT_INVALID")
        if name in identities and identities[name] != identity:
            raise ValueError("SOURCE_PRESENTATION_RECIPIENT_OWNER_COLLISION")
        identities[name] = identity
        if endpoint not in groups[name]:
            groups[name].append(endpoint)
    result = []
    for name, rows in sorted(groups.items()):
        ref, recipient = identities[name]
        readers = "; ".join(
            row["state"] + " = " + row["owner"] + "." + row["getter"] + "()"
            for row in rows)
        result.append({
            "kind": "class", "name": name,
            "purpose": ("Implement the real client presentation recipient " + recipient
                        + ". Render the original assigned record: "
                        + json.dumps(records[ref], ensure_ascii=False)
                        + ". Read every current value in reachable rendering code: " + readers
                        + ". Treat null as pending. Provide the actual inspected screen or "
                          "rendering interface, constructor and override methods. "
                          "The source-record registration must activate this exact class."),
            "host_presentation_recipient": {"presentation_ref": ref,
                                             "recipient": recipient,
                                             "endpoints": rows},
        })
    return result
