"""Exact activation clauses for independent native and client-receive work.

These functions read the approved worksheet, never the original user prompt.
A projection owns disjoint source slices; it cannot manufacture a trigger,
transfer a transaction to a different callback, or invent client operands.
"""
from __future__ import annotations

import re

_CONFIRM_RECEIVE = re.compile(
    r"^\s*(?P<activation>(?:on|upon|after)\s+"
    r"(?P<control>[^,;.!?\n]{1,160}),\s*(?:the\s+)?server\s+"
    r"(?:receives?|accepts?)\s+(?P<operands>[^,;.!?\n]{1,200}?)\s+"
    r"from\s+(?:the\s+)?client(?:\s+(?:(?:payload|request|submission)\s+)?"
    r"(?:packet|message|payload))?)(?=\s*(?:[.;:]|$))", re.I)
_CONTROL = re.compile(r"\b(?:screen|menu|gui|ui|interface|dialog|button|control)\b", re.I)
_SUBMISSION = re.compile(r"\b(?:press(?:es|ed|ing)?|click(?:s|ed|ing)?|"
                         r"confirm(?:s|ed|ing)?|submit(?:s|ted|ting)?)\b"
                         r"|\b(?:confirmation|submission)\s*$", re.I)
_NEGATION = re.compile(r"\b(?:not|never|without|unless|before|example|hypothetical)\b", re.I)
_OPEN = re.compile(r"\b(?:opens?|opening|displays?|shows?)\b", re.I)
_CLIENT_OPEN_REQUEST = re.compile(
    r"\b(?:sends?|transmits?|dispatches?)\b[^.;\n]{0,100}"
    r"\b(?:payload|packet|message)\b[^.;\n]{0,100}\bto\s+(?:the\s+)?client"
    r"(?:\s+(?:instructing|telling|requesting)\s+(?:it|the\s+client))?"
    r"\s+to\s+(?:open|display|show)\b", re.I)
_SERVER = re.compile(r"\bserver\b", re.I)
_MUTATION = re.compile(r"\b(?:consum\w*|deduct\w*|remov\w*|award\w*|grant\w*|"
                       r"increment\w*|decrement\w*|mutat\w*|destroy\w*|teleport\w*|"
                       r"spawn\w*|set(?:s|ting)?|writ(?:e|es|ing|ten)|updat\w*|"
                       r"transfer\w*|exchang\w*|giv(?:e|es|ing)|creat\w*)\b", re.I)
_SENTENCE_START = re.compile(r"(?:^|(?<=[.!?])\s+|\n+)")
_HEADING = re.compile(r"(?P<trigger>On\s+[^:.;!?\n]{1,100})\s*:\s*", re.I)
_PHYSICAL_HEADING = re.compile(
    r"(?P<label>[A-Za-z][A-Za-z0-9_ -]{0,63}?)\s*"
    r"\((?P<trigger>[^()\n]{1,160})\)\s+(?=\S)")
_ACTION_LABEL = re.compile(r"(?:\b[A-Za-z]+ing|\b(?:action|interaction|operation))$", re.I)


def _words(text):
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)


def confirmed_client_receive(text):
    """Read an explicit UI activation and the same clause's client operands."""
    match = _CONFIRM_RECEIVE.match(str(text or ""))
    if match is None:
        return None
    control = _words(match["control"])
    if not _CONTROL.search(control) or not _SUBMISSION.search(control) or _NEGATION.search(control):
        return None
    remainder = str(text)[match.end():].lstrip()
    if remainder and remainder[0] not in ".;:":
        return None
    remaining = remainder[1:].strip() if remainder else ""
    # Do not collapse two independent receipt transactions into one.
    if any(_CONFIRM_RECEIVE.match(remaining[cut.end():])
           or re.match(r"(?:on|upon|after)\s+(?:receiving|receipt\s+of)\b"
                       r"[^.;\n]{1,240}\bfrom\s+(?:the\s+)?client\b",
                       remaining[cut.end():], re.I)
           for cut in _SENTENCE_START.finditer(remaining)):
        return None
    return {"activation": match["activation"].strip(),
            "operands": match["operands"].strip(), "remaining": remaining}


def payload_open_boundary(trigger, occurrence_family):
    """Split only a native action followed by an explicit client-open transport."""
    before, separator, after = str(trigger or "").partition(";")
    before, after = before.strip(), after.strip()
    if (not separator or not occurrence_family(before)
            or not _OPEN.search(after) or not _CONTROL.search(_words(after))
            or not _CLIENT_OPEN_REQUEST.search(after)
            or not _SERVER.search(after) or _MUTATION.search(before + " " + after)):
        return None
    return before, after


def _native_activation_cuts(intent, occurrence_family, clock_unit):
    cuts = []
    for boundary in _SENTENCE_START.finditer(intent):
        start = boundary.end()
        if start == 0 or not intent[:start].strip():
            continue
        text = intent[start:]
        clock = _HEADING.match(text)
        if clock and clock_unit(clock["trigger"]):
            cuts.append((start, clock["trigger"]))
            continue
        physical = _PHYSICAL_HEADING.match(text)
        if (physical and _ACTION_LABEL.search(physical["label"].strip())
                and not _NEGATION.search(physical["label"])
                and occurrence_family(physical["trigger"])):
            cuts.append((start, physical["trigger"]))
    return cuts


def embedded_native_slices(intent, occurrence_family, clock_unit):
    """Project explicit independent effect headings from a labelled action.

    Returns None when no exact split is proven. The first effect belongs to
    the primary native trigger; each later slice carries its own literal
    clock/physical activation. All effect text stays in exactly one slice.
    """
    if not isinstance(intent, str) or not _HEADING.match(intent.lstrip()):
        return None
    cuts = _native_activation_cuts(intent, occurrence_family, clock_unit)
    if not cuts:
        return None
    result = [(None, intent[:cuts[0][0]].strip())]
    for i, (start, trigger) in enumerate(cuts):
        stop = cuts[i + 1][0] if i + 1 < len(cuts) else len(intent)
        result.append((trigger.strip(), intent[start:stop].strip()))
    if any(not effect for _, effect in result) or len({trigger for trigger, _ in result}) != len(result):
        return None
    return result
