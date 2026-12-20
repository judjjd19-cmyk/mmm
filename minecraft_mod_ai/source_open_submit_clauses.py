"""Pure source-bound split of physical screen opening and later submission."""
from __future__ import annotations

import re
from collections.abc import Mapping

from .source_activation_boundaries import confirmed_client_receive, payload_open_boundary

_OPEN_BOUNDARY = re.compile(
    r"(?:[,;]\s*|\s+and\s+)(?=(?:(?:the\s+)?server\s+)?(?:open(?:s|ing)?|display(?:s|ing)?|show(?:s|ing)?)\b)", re.I)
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


def explicit_selection_operand(activation, *, opened=False):
    """Name the host-owned input port for an explicitly confirmed selection.

    This is an input identity, not a registry entry or a trusted client value.
    The server must still resolve it against the selected record's real data.
    """
    if not opened and not _surface(activation):
        return None
    return _selection_name(activation)


def _selection_name(activation):
    matches = _SELECTION.findall(activation)
    # A packet name proves a distinct submission, not a scalar input ID.
    # Without an explicit UI selection, author the actual submitted inputs
    # from the original source rather than manufacturing a single ID.
    if len(matches) != 1:
        return None
    noun = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", matches[0])
    noun = re.sub(r"\s+", "_", noun).casefold()
    if len(noun) > 40 or noun in {"a", "an", "the", "current", "previous"}:
        return None
    return "selected_" + noun + "_id"


# A receive boundary is an independent client submission even when the
# worksheet describes the player's confirmation only on the server side.
# Require the literal client source and a leading receive clause; no
# guessing from feedback text or an incidental reference to a packet.
_CLIENT_RECEIVE = re.compile(
    r"^\s*(?P<activation>(?:on|upon|after)\s+(?:receiving|receipt\s+of)\s+"
    r"(?P<operands>[^,;.!?\n]{1,200})\s+from\s+(?:the\s+)?client)\s*[,;:]\s+", re.I)
_CLIENT_RECEIVE_ONLY = re.compile(
    r"^\s*(?:on|upon|after)\s+(?:receiving|receipt\s+of)\s+"
    r"(?P<operands>[^,;.!?\n]{1,200})\s+from\s+(?:the\s+)?client\s*$", re.I)
_OPEN_ALTERNATIVE = re.compile(
    r",\s*(?=(?:or|and)\s+(?:executes?|runs?|uses?)\b)", re.I)


def _parse_client_operand(part):
    name = re.sub(r"^(?:(?:the|a|an|selected|chosen)\s+)+", "", part.strip(), flags=re.I)
    collection = bool(re.search(r"(?:\[\]|\b(?:array|list))$", name, re.I))
    if collection:
        name = re.sub(r"\[\]$", "_array", name)
        name = re.sub(r"\s+", "_", name)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name):
        return None
    # Plain prose cannot invent a scalar identity. Require an explicit
    # identifier, or a named collection whose words define its port.
    if not collection and "_" not in name and not any(c.isupper() for c in name[1:]):
        return None
    return {"name": name, "collection": collection}


def client_receive_operands(activation):
    """Recover exact named scalar/collection operands of a client receipt.

    Only explicit identifiers and explicitly named arrays/lists qualify.
    An array keeps its own input port. It cannot be silently replaced by
    the first selected identifier or by a scalar supplied by the server.
    """
    match = _CLIENT_RECEIVE_ONLY.fullmatch(str(activation or ""))
    if match is None:
        received = confirmed_client_receive(activation)
        if received is None or received["remaining"]:
            return []
        operands = received["operands"]
    else:
        operands = match["operands"]
    parts = re.split(r"\s+and\s+", operands, flags=re.I)
    result = []
    for part in parts:
        parsed = _parse_client_operand(part)
        if parsed is None:
            return []
        result.append(parsed)
    if not result or len({row["name"] for row in result}) != len(result):
        return []
    return result


def _received_submission_partition(trigger, intent, occurrence_family):
    boundary = _CLIENT_RECEIVE.match(intent)
    if boundary is None or not client_receive_operands(boundary["activation"]):
        return None
    if re.search(r"(?:^|(?<=[.!?;])\s+)(?:on|upon|after)\s+"
                 r"(?:receiving|receipt\s+of)\b", intent[boundary.end():], re.I):
        return None
    # A command alternative may describe the screen explicitly when the
    # physical activation is the first clause. Keep the entire original
    # opening/alternative/refresh text as source evidence, not a second
    # copy of the submitted mutation.
    cut = _OPEN_BOUNDARY.search(trigger) or _OPEN_ALTERNATIVE.search(trigger)
    if cut is None:
        return None
    native = trigger[:cut.start()].strip()
    presentation = trigger[cut.end():].strip()
    after = intent[boundary.end():].strip()
    if (not occurrence_family(native) or not _surface(presentation)
            or not _OPEN.search(presentation) or not after
            or _MUTATION.search(native)):
        return None
    return {"clauses": {"0": native, "1": presentation, "2": boundary["activation"]},
            "opening_effect": (
                "The following opening, alternate activation and presentation clauses "
                "are original source obligations. Execute only the physical opening at "
                "this native callback; independent command/refresh clauses retain their "
                "own activation and must not execute the submitted transaction.\n" + trigger),
            "submission_effect": after,
            "received_operands": client_receive_operands(boundary["activation"])}


def _confirmed_payload_partition(trigger, intent, occurrence_family):
    # A server receive may be expressed as a nominal UI confirmation
    # followed by an explicit client payload, rather than "On receiving".
    # The original opening clause is separate and still owns its guards.
    confirmation = confirmed_client_receive(intent)
    if confirmation is not None and confirmation["remaining"]:
        operands = client_receive_operands(confirmation["activation"])
        opening = payload_open_boundary(trigger, occurrence_family)
        if opening is not None and operands and not occurrence_family(confirmation["activation"]):
            native, presentation = opening
            return {"clauses": {"0": native, "1": presentation,
                                "2": confirmation["activation"]},
                    "opening_effect": trigger,
                    "submission_effect": confirmation["remaining"],
                    "received_operands": operands}
    return None


# A confirmation heading is an actual authored submission even if the server
# reads the existing menu slots rather than receiving a separately named payload.
# Limit this projection to exact, leading control-confirmation syntax and a
# separate screen-opening sentence. Never infer a submission from feedback.
_CONTROL_CONFIRMATION = re.compile(
    r"^\s*(?P<activation>(?:on|upon|after)\s+"
    r"[^,;.!?\n]{0,100}\b(?:button|control|screen|menu|dialog)\s+"
    r"(?:confirmation|submission|press|click))\s*,\s*"
    r"(?=(?:the\s+)?server\b)", re.I)
_OPEN_SENTENCE = re.compile(
    r"(?<=[.!?])\s+(?=(?:the\s+)?(?:interaction|action|player|user|server)\s+"
    r"(?:opens?|displays?|shows?)\b)", re.I)
_UNSAFE_CONFIRMATION = re.compile(
    r"\b(?:not|never|without|unless|before|example|hypothetical|automatic(?:ally)?)\b", re.I)
_ADDITIONAL_ACTIVATION = re.compile(
    r"(?:^|(?<=[.!?;])\s+)(?:on|upon|after|when|once)\s+"
    r"[^,;.!?\n]{0,160}\b(?:confirmation|submission|button\s+press|button\s+click|"
    r"receiving|receipt\s+of)\b[^,;.!?\n]{0,100}[,:]", re.I)
# Reading an existing menu's inputs is not a request to invent a scalar ID.
# The original validated server action metadata still owns its input ABI.
def _control_confirmation_partition(trigger, intent, occurrence_family):
    confirmation = _CONTROL_CONFIRMATION.match(intent)
    openings = list(_OPEN_SENTENCE.finditer(trigger))
    if confirmation is None or len(openings) != 1:
        return None
    opening = openings[0]
    native = trigger[:opening.start()].strip()
    presentation = trigger[opening.end():].strip()
    activation = confirmation["activation"]
    after = intent[confirmation.end():].strip()
    if (not occurrence_family(native) or not _surface(presentation)
            or not _OPEN.search(presentation) or _MUTATION.search(native)
            or _UNSAFE_CONFIRMATION.search(activation)
            or occurrence_family(activation) is not None
            or not after or _ADDITIONAL_ACTIVATION.search(after)):
        return None
    # The open sentence can describe display, eligibility, and preview;
    # it must not itself execute any gameplay mutation. Do not treat
    # display descriptions of a future output as an actual server effect.
    if _MUTATION.search(presentation):
        return None
    return {"clauses": {"0": native, "1": presentation, "2": activation},
            "opening_effect": presentation, "submission_effect": after}


def _explicit_submission_partition(trigger, intent, occurrence_family):
    """Try the exact confirmed payload form before a received submission."""
    confirmed = _confirmed_payload_partition(trigger, intent, occurrence_family)
    if confirmed is not None:
        return confirmed
    received = _received_submission_partition(trigger, intent, occurrence_family)
    if received is not None:
        return received
    # A malformed/ambiguous client-receive contract must not downgrade to
    # a no-payload control confirmation.
    if re.search(r"\b(?:receives?|accepts?)\b[^.;\n]{0,240}\bfrom\s+(?:the\s+)?client\b", intent, re.I):
        return None
    return _control_confirmation_partition(trigger, intent, occurrence_family)


# A server can publish a list of selectable IDs and open its matching client
# screen before a later nominal client confirmation. Both sides must name
# the same payload; the effect must explicitly consume the selected operand.
_NOMINAL_SUBMISSION = re.compile(
    r"(?:^|(?<=[.!?;])\s+)(?P<activation>(?:on|upon|after)\s+"
    r"(?:the\s+)?client\s+(?P<noun>[A-Za-z][A-Za-z0-9_]{0,40})"
    r"[- ]selection\s+(?:confirmation|submission))\s*,\s*"
    r"(?=(?:the\s+)?server\b)", re.I)
_NOMINAL_ONLY = re.compile(
    r"^(?:on|upon|after)\s+(?:the\s+)?client\s+"
    r"(?P<noun>[A-Za-z][A-Za-z0-9_]{0,40})[- ]selection\s+"
    r"(?:confirmation|submission)$", re.I)
_OUTBOUND_LIST = re.compile(
    r"\bserver\s+(?:sends?|transmits?)\s+(?:a\s+|an\s+|the\s+)?"
    r"(?P<payload>[A-Za-z_][A-Za-z0-9_]*(?:Payload|Packet|Message))\b"
    r"[^.;\n]*\b(?:identifiers?|IDs?)\b[^.;\n]*\bto\s+"
    r"(?:the\s+)?(?:interacting\s+)?client\b", re.I)


def nominal_selection_operand(activation):
    match = _NOMINAL_ONLY.fullmatch(str(activation or "").strip())
    if match is None or _UNSAFE_CONFIRMATION.search(match["noun"]):
        return None
    noun = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", match["noun"]).casefold()
    return "selected_" + noun + "_id"


def _outbound_selection_partition(record, trigger, intent, occurrence_family):
    boundaries = list(_NOMINAL_SUBMISSION.finditer(intent))
    if len(boundaries) != 1:
        return None
    boundary = boundaries[0]
    before = intent[:boundary.start()].strip()
    after = intent[boundary.end():].strip()
    activation = boundary["activation"]
    operand = nominal_selection_operand(activation)
    if (not before or not after or not operand or _MUTATION.search(before)
            or _ADDITIONAL_ACTIVATION.search(after)):
        return None
    payloads = list(_OUTBOUND_LIST.finditer(before))
    if len(payloads) != 1:
        return None
    payload = payloads[0]["payload"]
    noun = boundary["noun"]
    # An identifier list alone is not authority to invent a submitted value:
    # require the same named selected argument in the server effect.
    selected = r"\bselected_?" + re.escape(noun.replace("_", "")) + r"(?:_?id)?\b"
    if not re.search(selected, after, re.I) or not re.search(
            r"\b" + re.escape(noun) + r"\s+(?:identifiers?|IDs?)\b",
            payloads[0].group(), re.I):
        return None
    feedback = str(record.get("client_feedback") or "")
    openings = [sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", feedback)
                if re.search(r"\bclient\s+(?:opens?|displays?|shows?)\b", sentence, re.I)
                and _surface(sentence) and re.search(r"\b" + re.escape(payload) + r"\b", sentence)]
    if len(openings) != 1 or not occurrence_family(trigger):
        return None
    # Preserve all explicitly authored opening alternatives in the trigger.
    # The native opening owner must not execute the alternate command itself.
    return {"clauses": {"0": trigger, "1": openings[0], "2": activation},
            "opening_effect": before, "submission_effect": after,
            "selection_operand": operand}


# Pair a server-published list with exactly one later incoming message.
# The message name alone cannot establish the submitted field. Require the
# same ID in the list and a per-card control bound to that exact operation.
_MESSAGE = re.compile(
    r"(?:;|(?<=[.!?]))\s*(?P<activation>(?i:on|upon|after)\s+receiving\s+(?:(?:a|an|the)\s+)?"
    r"(?P<verb>[A-Z][a-z]+)(?P<noun>[A-Z][a-z]+)Server(?:Message|Packet))\s*,?\s*"
    r"(?=(?i:(?:the )?server)\b)")
_LIST = re.compile(r"\b(?:sends?|transmits?) (?:a |an |the )?([A-Z][a-z]+)List(?:Packet|Message)\b"
                   r"([^;.\n]+?)\bto (?:the )?client\b")


def _message_partition(record, native, presentation, intent):
    boundaries = list(_MESSAGE.finditer(intent))
    if (len(boundaries) != 1 or _SUBMISSION_BOUNDARY.search(intent)
            or len(re.findall(r"\b(?:receiv(?:es?|ing)|receipt of)\b", intent, re.IGNORECASE)) != 1):
        return None
    cut = boundaries[0]
    before, after = intent[:cut.start()].strip(), intent[cut.end():].strip()
    noun = _message_list_name(cut, before, after, intent, native, presentation)
    if not noun:
        return None
    verb = cut["verb"]
    feedback = str(record.get("client_feedback") or "")
    controls = re.findall(
        rf"\b{verb} button (?:activates|is enabled) only (?:on|for) (?:hovered|selected) {noun} (?:cards?|rows?|entries)\b",
        feedback, re.IGNORECASE)
    if len(controls) != 1 or len(re.findall(r"\bbutton\b", feedback, re.I)) != 1:
        return None
    return {"clauses": {"0": native, "1": presentation, "2": cut["activation"]},
            "opening_effect": before, "submission_effect": after,
            "selection_operand": "selected_" + noun.lower() + "_id"}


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
    explicit = _explicit_submission_partition(trigger, intent, occurrence_family)
    if explicit is not None:
        return explicit
    outbound = _outbound_selection_partition(record, trigger, intent, occurrence_family)
    if outbound is not None:
        return outbound
    opening = _OPEN_BOUNDARY.search(trigger)
    if opening is None:
        return None
    native, presentation = trigger[:opening.start()].strip(), trigger[opening.end():].strip()
    if not _is_screen_open(native, presentation, occurrence_family):
        return None
    # The later independent activation must appear in executable effect text,
    # not merely in a screen description or feedback message.
    if _MESSAGE.search(intent):
        return _message_partition(record, native, presentation, intent)
    return _screen_submission(native, presentation, intent, occurrence_family)


def _screen_submission(native, presentation, intent, occurrence_family):
    boundaries = list(_SUBMISSION_BOUNDARY.finditer(intent))
    if len(boundaries) != 1:
        return None
    boundary = boundaries[0]
    activation = boundary["activation"].strip()
    before, after = intent[:boundary.start()].strip(), intent[boundary.end():].strip()
    # The screen belongs to the opening stage. A following explicit
    # selection can refer to that same screen without repeating its name.
    operand = explicit_selection_operand(activation, opened=True)
    if (not before or not after or not (operand or _submission_surface(activation))
            or _MUTATION.search(presentation)
            or _UNSAFE_CONFIRMATION.search(activation)
            or occurrence_family(activation) is not None
            or not (_OPEN.search(before) and _surface(before))
            or _MUTATION.search(before)):
        return None
    return {"clauses": {"0": native, "1": presentation, "2": activation},
            "opening_effect": before, "submission_effect": after,
            "selection_operand": operand}


def _message_list_name(cut, before, after, intent, native, presentation):
    lists = list(_LIST.finditer(before))
    noun = cut["noun"]
    if (len(lists) != 1 or lists[0][1] != noun or _ADDITIONAL_ACTIVATION.search(after)
            or not re.search(r"\bserver\b", before, re.IGNORECASE)
            or not _MUTATION.search(after)
            or len(re.findall(r"\b(?:ID|identifier)\b", lists[0][2], re.IGNORECASE)) != 1
            or not re.search(rf"\b{noun} (?:ID|identifier)\b", lists[0][2], re.I)
            or _UNSAFE_CONFIRMATION.search(intent)
            or _MUTATION.search(before[:lists[0].start()] + " " + before[lists[0].end():])
            or _MUTATION.search(re.sub(r"\bconsumed counts\b", "", lists[0][2], flags=re.IGNORECASE))
            or _MUTATION.search(native + " " + presentation)):
        return None
    return noun


def _is_screen_open(native, presentation, occurrence_family):
    return (occurrence_family(native) and _OPEN.match(
        re.sub(r"^(?:the\s+)?server\s+", "", presentation, flags=re.I))
        and _surface(presentation))
