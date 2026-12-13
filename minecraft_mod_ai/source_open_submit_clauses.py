"""Pure source-bound split of physical screen opening and later submission."""
from __future__ import annotations

import re
from collections.abc import Mapping

_OPEN_BOUNDARY = re.compile(
    r"(?:,\s*|\s+and\s+)(?=(?:open(?:s|ing)?|display(?:s|ing)?|show(?:s|ing)?)\b)", re.I)
_SUBMISSION_BOUNDARY = re.compile(
    r"(?:^|(?<=[.!?])\s+|;\s*)"
    r"(?P<activation>(?:when|once|upon|after)\s+(?:the\s+)?(?:player|user)\s+"
    r"(?:confirm(?:s)?|submit(?:s)?|press(?:es)?|click(?:s)?)\b[^,;.!?\n]{1,200})[,:]\s+", re.I)
_SURFACE = re.compile(r"\b(?:screen|menu|gui|ui|interface|panel|dialog)\b", re.I)
_OPEN = re.compile(r"\b(?:open(?:s|ed|ing)?|display(?:s|ed|ing)?|show(?:s|ed|ing)?)\b", re.I)
# Before the separate submit action, an opening may validate conditions but
# must not carry an independent gameplay transaction. Refuse uncertain splits.
_MUTATION = re.compile(
    r"\b(?:consum\w*|deduct\w*|remov\w*|award\w*|grant\w*|increment\w*|decrement\w*|"
    r"mutat\w*|destroy\w*|teleport\w*|spawn\w*|set(?:s|ting)?|writ(?:e|es|ing|ten)|"
    r"updat\w*|transfer\w*|exchang\w*)\b", re.I)
_SELECTION = re.compile(
    r"\b(?:confirm(?:s)?|submit(?:s)?)\s+(?:the\s+|a\s+|an\s+)?"
    r"([A-Za-z][A-Za-z0-9_]*(?:\s+[A-Za-z][A-Za-z0-9_]*){0,2})\s+selection\b", re.I)


# A later player-confirmation clause can reference the already-open interface
# by its explicitly named client submission packet instead of repeating the
# screen name. A generic "confirm" without either witness remains ambiguous.
_SUBMIT_PACKET = re.compile(
    r"\(\s*(?:submit|confirm|request)_[A-Za-z0-9_]+_packet\s*\)", re.I)


def _submission_surface(text):
    return _surface(text) or bool(_SUBMIT_PACKET.search(text))


def _surface(text):
    return bool(_SURFACE.search(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)))


def explicit_selection_operand(activation):
    """Name the host-owned input port for an explicitly confirmed selection.

    This is an input identity, not a registry entry or a trusted client value.
    The server must still resolve it against the selected record's real data.
    """
    matches = _SELECTION.findall(activation)
    # A packet name proves a distinct submission, not a scalar input ID.
    # Without an explicit UI selection, author the actual submitted inputs
    # from the original source rather than manufacturing a single ID.
    if len(matches) != 1 or not _surface(activation):
        return None
    noun = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", matches[0])
    noun = re.sub(r"\s+", "_", noun).casefold()
    if len(noun) > 40 or noun in {"a", "an", "the", "current", "previous"}:
        return None
    return "selected_" + noun + "_id"


def effect_partition(record, occurrence_family):
    """Admit an exact source boundary across trigger and effect records.

    The opening and submission clauses and both effect slices are preserved.
    This backend never invents a second operation from screen decorations.
    """
    action = record.get("server_action")
    intent = action.get("intent") if isinstance(action, Mapping) else action
    trigger = str(record.get("trigger") or "").strip()
    if not isinstance(intent, str) or not occurrence_family(trigger):
        return None
    opening = _OPEN_BOUNDARY.search(trigger)
    if opening is None:
        return None
    native, presentation = trigger[:opening.start()].strip(), trigger[opening.end():].strip()
    if (not occurrence_family(native) or not _OPEN.match(presentation)
            or not _surface(presentation)):
        return None
    # The later independent activation must appear in executable effect text,
    # not merely in a screen description or feedback message.
    boundaries = list(_SUBMISSION_BOUNDARY.finditer(intent))
    if len(boundaries) != 1:
        return None
    boundary = boundaries[0]
    activation = boundary["activation"].strip()
    before, after = intent[:boundary.start()].strip(), intent[boundary.end():].strip()
    if (not before or not after or not _submission_surface(activation)
            or occurrence_family(activation) is not None
            or not (_OPEN.search(before) and _surface(before))
            or _MUTATION.search(before)):
        return None
    return {"clauses": {"0": native, "1": presentation, "2": activation},
            "opening_effect": before, "submission_effect": after}
