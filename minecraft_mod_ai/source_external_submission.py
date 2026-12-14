"""Recover a later explicit client submission from the original integration boundary.

The exact source records remain the authority. A transport witness is not
an inferred action from feedback, a packet name alone, or a replacement
transaction. This path requires a unique same-owner physical screen open
and a separate, literal client-to-server submission in the integration row.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

_CLIENT_SEND = re.compile(
    r"^(?P<activation>(?:the\s+)?client\s+(?:sends?|submits?|transmits?)\s+"
    r"(?P<operands>[^.;:!?\n]{1,200}?)\s+(?:back\s+)?to\s+(?:the\s+)?server)"
    r"(?=\s*(?:[,.;:]|$))", re.I)
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
_CONTROL = re.compile(r"\b(?:screen|menu|gui|ui|interface|panel|dialog)\b", re.I)
_OPEN = re.compile(r"\b(?:open(?:s|ed|ing)?|display(?:s|ed|ing)?|show(?:s|ed|ing)?)\b", re.I)
_SEND = re.compile(r"\b(?:sends?|transmits?|dispatches?)\b", re.I)
_PAYLOAD = re.compile(r"\b(?:payload|packet|message)\b", re.I)
_SERVER = re.compile(r"\bserver\b", re.I)
_SELECTED = re.compile(r"\b(?:submitted|selected|chosen|confirmed)\b", re.I)
_MUTATION = re.compile(
    r"\b(?:consum\w*|deduct\w*|remov\w*|grant\w*|award\w*|mutat\w*|"
    r"destroy\w*|teleport\w*|spawn\w*|writ\w*|updat\w*|transfer\w*|"
    r"exchang\w*|creat\w*|increment\w*|decrement\w*|set(?:s|ting)?)\b", re.I)
_NEGATION = re.compile(r"\b(?:not|never|without|unless|hypothetical|example)\b", re.I)
_TARGET = re.compile(
    r"\b(?:right[\s-]*click(?:s|ed|ing)?|interact(?:s|ed|ing)?\s+with|"
    r"use(?:s|d|ing)?\s+(?:on|against))\s+(?:(?:on|the|a|an|placed|registered|valid|targeted)\s+)*"
    r"(?P<target>[A-Za-z][A-Za-z0-9_ -]{0,100}?)(?=\s*\(|\s+while\b|\s+with\b|[,;.!?\n]|$)",
    re.I)
_INVENTORY_SOURCE = re.compile(
    r"\b(?:populated|filled|loaded|lists?|displays?|shows?)\b[^.;]{0,120}"
    r"\b(?:from|in)\s+(?:(?:the\s+)?player(?:'s)?\s+|the\s+)?inventory\b", re.I)
_INVENTORY_DEBIT = re.compile(
    r"\b(?:consum\w*|remov\w*|deduct\w*)\b[^.;]{0,100}\binventory\b", re.I)


def _words(value):
    return re.sub(r"[_-]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value or "")))


def sent_client_operands(activation):
    """Exact selected logical operands; host names their transport ports.

    The grammar identifies collections and selected row identifiers, not
    concrete item IDs, trusted client quantities or arbitrary objects.
    """
    match = _CLIENT_SEND.fullmatch(str(activation or "").strip())
    if match is None or _NEGATION.search(match["operands"]):
        return []
    result = []
    for term in re.split(r"\s+and\s+", match["operands"], flags=re.I):
        name = re.sub(r"^(?:(?:the|a|an|selected|chosen)\s+)+", "", term.strip(), flags=re.I)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\s+[A-Za-z][A-Za-z0-9_]*){0,2}", name):
            return []
        collection = bool(re.search(r"(?:\b|_)(?:set|list|array|slots)$", name, re.I))
        name = re.sub(r"\s+", "_", name)
        if not collection:
            if name.lower().endswith("_selection"):
                name += "_id"
            elif not (name.lower().endswith("_id") or name.endswith("Id")):
                return []
        if len(name) > 64:
            return []
        result.append({"name": name, "collection": collection})
    if not result or len({row["name"] for row in result}) != len(result):
        return []
    return result


def native_open_transport(record, occurrence_family):
    """Read the actual native trigger and its explicit server open transport."""
    trigger = str(record.get("trigger") or "")
    native, separator, opening = trigger.partition(";")
    native, opening = native.strip(), opening.strip()
    words = _words(opening)
    if (not separator or occurrence_family(native) != "block_use"
            or not (_SERVER.search(words) and _SEND.search(words)
                    and _PAYLOAD.search(words) and _OPEN.search(words) and _CONTROL.search(words))
            or _MUTATION.search(native + " " + words) or _NEGATION.search(words)):
        return None
    target = _TARGET.search(native)
    if target is None:
        return None
    target_name = " ".join(_words(target["target"]).casefold().split())
    if len(target_name.split()) < 2:
        return None
    return native, opening, target_name


def cross_record_split(record, witness, occurrence_family):
    """Project one unique, corroborated external submit; retain original effects."""
    if (not isinstance(witness, Mapping)
            or not record.get("source_requirement_id")
            or witness.get("source_requirement_id") != record.get("source_requirement_id")):
        return None
    native = native_open_transport(record, occurrence_family)
    if native is None:
        return None
    activation, opening, target = native
    boundary = witness.get("boundary")
    if not isinstance(boundary, str):
        return None
    sentences = [v.strip() for v in _SENTENCES.split(boundary) if v.strip()]
    sends = [(i, match) for i, sentence in enumerate(sentences)
             if (match := _CLIENT_SEND.match(sentence))]
    if len(sends) != 1:
        return None
    index, match = sends[0]
    before = [sentence for sentence in sentences[:index]
              if _SERVER.search(_words(sentence)) and _OPEN.search(_words(sentence))
              and _CONTROL.search(_words(sentence))
              and re.search(r"(?<!\w)" + re.escape(target) + r"(?!\w)",
                            " ".join(_words(sentence).casefold().split()))
              and not _MUTATION.search(sentence) and not _NEGATION.search(sentence)]
    if len(before) != 1:
        return None
    submission = match["activation"]
    operands = sent_client_operands(submission)
    if not operands or occurrence_family(submission) is not None:
        return None
    after = sentences[index][match.end():]
    if not _MUTATION.search(after) or _NEGATION.search(match["operands"]):
        return None
    action = record.get("server_action")
    intent = action.get("intent") if isinstance(action, Mapping) else action
    # The original interaction already owns the submitted effect. Do not
    # move an independently mutating/opening effect to the submitted action.
    if (not isinstance(intent, str) or not _SELECTED.search(intent)
            or not _MUTATION.search(intent)
            or (_OPEN.search(intent.split(".", 1)[0]) and _CONTROL.search(intent.split(".", 1)[0]))
            or not re.match(r"^\s*(?:the\s+)?server\b", intent, re.I)):
        return None
    # A real inventory-populated selection is encoded by native slot
    # identities, not by arbitrary client copies of ItemStack objects.
    # Other named collections stay selection-token collections.
    collections = [entry["name"] for entry in operands if entry["collection"]]
    inventory = collections[0] if (len(collections) == 1
        and _INVENTORY_SOURCE.search(before[0])
        and _INVENTORY_DEBIT.search(intent)) else None
    return {"clauses": {"0": activation, "1": opening, "2": submission},
            "opening_effect": str(record["trigger"]),
            "submission_effect": intent, "received_operands": operands,
            "inventory_collection": inventory}


def external_witness_for(record, sections, occurrence_family):
    """Select only a unique same-owner native opener and integration receipt."""
    if "source_interaction_partition" in record:
        return None
    owner = record.get("source_requirement_id")
    rows = sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", ())
    native = [row for row in rows if row.get("source_requirement_id") == owner
              and "source_interaction_partition" not in row
              and native_open_transport(row, occurrence_family) is not None]
    if len(native) != 1 or native[0] != record:
        return None
    entries = sections.get("integration", {}).get("specification", {}).get("entry_points", ())
    candidates = [row for row in entries if cross_record_split(record, row, occurrence_family)]
    return candidates[0] if len(candidates) == 1 else None
