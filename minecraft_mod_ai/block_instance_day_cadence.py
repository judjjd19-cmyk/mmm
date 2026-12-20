"""Host-enforced daily evaluation of a materialized placed-instance occurrence.

Use the same persisted overworld elapsed-tick clock as save-clock phase
states. An instance's first observation establishes a baseline; subsequent
observations consume at most one new day, before any producer or effect.
A skipped guard, failed effect, reload or clock rewind cannot reapply that day.
No catch-up mutations are synthesized for unobserved days.
"""
from __future__ import annotations

import hashlib
import json
import re

from .block_instance_history import instance_access
from .block_instance_tick_abi import is_block_instance_tick
from .clock_owned_state import CONSTANTS, LEVEL, SERVER, _read_member

# This grammar only admits an explicit recurring time boundary, not a date
# mentioned in a condition, duration, transition, cooldown or negative clause.
_DAILY = re.compile(
    r"^(?:(?:on|at)\s+)?(?:(?:each|every|once\s+per)\s+(?:eligible\s+)?"
    r"(?:(?:in[- ]game|game|world)\s+day(?:[ -]+(?:cycle|boundary|tick|transition))?"
    r"|day[ -]+(?:boundary|transition))"
    r"|(?:each\s+)?daily\s+(?:tick|boundary|cycle|transition))\b",
    re.I,
)
_MODE = "host_instance_daily_attempt"
DAY = "__mmmInstanceDay"
PREVIOUS = "__mmmPreviousInstanceDay"
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def daily_evidence(behavior):
    """Return source coordinates for a positive, independent daily recurrence."""
    from .source_occurrence_integrity import occurrence_family
    if (behavior.get("source_status", "grounded") != "grounded"
            or behavior.get("event_binding") or behavior.get("source_site_ref")
            or occurrence_family(behavior) is not None):
        return None
    for field in ("trigger", "effects"):
        text = str(behavior.get(field) or "").strip()
        # Only the opening operation clause can own cadence. Later conditions
        # may describe the same calendar without introducing an activation.
        match = _DAILY.match(text)
        if match:
            return {"field": field, "quote": match.group(0), "start": 0, "end": match.end()}
    return None


def daily_mode(behavior, event):
    from .player_day_cadence import MODE, player_day
    if player_day(behavior, event):
        return MODE
    return _instance_mode(behavior, event)


def _instance_mode(behavior, event):
    return _MODE if is_block_instance_tick(event) and daily_evidence(behavior) else None


def require_activation_clock(symbols, mode):
    from .player_day_cadence import MODE, verified_tick
    if mode == MODE:
        return verified_tick(symbols, None, "player_daily")
    return require_daily_clock(symbols)


def require_daily_clock(symbols):
    """Resolve the actual callback -> server -> overworld -> clock ABI."""
    refs = [
        _read_member(symbols, LEVEL, "getServer", SERVER),
        _read_member(symbols, SERVER, "overworld", LEVEL),
        _read_member(symbols, LEVEL, "getGameTime", "long"),
        _read_member(symbols, CONSTANTS, "TICKS_PER_GAME_DAY", "int", static=True, field=True),
    ]
    if not all(refs):
        raise ValueError("BLOCK_INSTANCE_DAILY_CLOCK_ABI_REQUIRED")
    return refs


def day_history(behavior, event):
    if daily_mode(behavior, event) != _MODE:
        raise ValueError("BLOCK_INSTANCE_DAILY_OCCURRENCE_REQUIRED")
    # This key depends on stable operation and physical owner identities, not
    # source wording, code generation, predicate choice or resource revision.
    # A code repair must not repeat an already attempted day.
    identity = ["mmm/block-instance-daily-attempt-v1", behavior["behavior_id"],
                behavior["requirement_id"], event["event_id"],
                event.get("block_ids") or [event.get("block_id")]]
    key = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()
    return {"registry": event["event_owner"], "key": key}


def render_daily_guard(behavior, event, names):
    """Render the first statements of the void listener, before any game work."""
    from .player_day_cadence import day_guard, player_day
    if player_day(behavior, event):
        if len(names) != 1 or not _IDENT.fullmatch(names[0]):
            raise ValueError("PLAYER_DAILY_RECEIVER_ABI_DRIFT")
        return day_guard(behavior, names[0])
    return _instance_guard(behavior, event, names)


def _instance_guard(behavior, event, names):
    if (len(names) != len(event.get("parameters", ())) or len(names) != 4
            or len(set(names)) != len(names)
            or any(not isinstance(x, str) or not _IDENT.fullmatch(x) for x in names)
            or {DAY, PREVIOUS}.intersection(names)):
        raise ValueError("BLOCK_INSTANCE_DAILY_RECEIVER_ABI_DRIFT")
    entity, level = names[:2]
    read, write, _ = instance_access(day_history(behavior, event), entity)
    expression = (f"java.lang.Math.floorDiv({level}.getServer().overworld().getGameTime(), "
                  f"(long) {CONSTANTS}.TICKS_PER_GAME_DAY)")
    snapshot = f'"D" + java.lang.Long.toString({DAY})'
    # Malformed history fails closed. The first sample never awards progress;
    # consume a later day before evaluation so false conditions and failure
    # cannot trigger additional attempts later in that same in-game day.
    return "\n".join([
        f"final long {DAY} = {expression};",
        f"final String {PREVIOUS} = {read};",
        f"if ({PREVIOUS} == null) {{ {write}{snapshot}); return; }}",
        f'if (!{PREVIOUS}.matches("D-?[0-9]+")) throw new java.lang.IllegalStateException("Invalid instance day history");',
        f"if (java.lang.Long.parseLong({PREVIOUS}.substring(1)) >= {DAY}) return;",
        f"{write}{snapshot});",
    ]) + "\n"


def verify_daily_guard(source, behavior, event, handler):
    """Require the exact host guard as the first executable handler statements.

    AST-based comparison rejects comments, strings, dead branches, duplicate
    overloads and a guard moved after an effect. No model reauthoring of timing.
    """
    if daily_mode(behavior, event) is None:
        return
    from .java_region_parser import _parse, _text, _walk_named
    raw, root = _parse(source)
    methods = [node for node in _walk_named(root) if node.type == "method_declaration"
               and node.child_by_field_name("name") is not None
               and _text(raw, node.child_by_field_name("name")) == handler]
    if len(methods) != 1:
        raise ValueError("BLOCK_INSTANCE_DAILY_HANDLER_DRIFT")
    method = methods[0]
    params = method.child_by_field_name("parameters")
    body = method.child_by_field_name("body")
    if params is None or body is None:
        raise ValueError("BLOCK_INSTANCE_DAILY_HANDLER_DRIFT")
    actual_params = [n for n in params.named_children if n.type not in {"line_comment", "block_comment"}]
    if any(n.type != "formal_parameter" or n.child_by_field_name("name") is None
           for n in actual_params):
        raise ValueError("BLOCK_INSTANCE_DAILY_HANDLER_DRIFT")
    names = [_text(raw, n.child_by_field_name("name")) for n in actual_params]
    expected = render_daily_guard(behavior, event, names)
    probe_raw, probe_root = _parse("class Probe { void run() {" + expected + "} }")
    probe = next(n for n in _walk_named(probe_root) if n.type == "method_declaration")
    def statements(tree):
        return [n for n in tree.named_children if n.type not in {"line_comment", "block_comment"}]
    def tokens(data, node):
        if node.type in {"line_comment", "block_comment"}:
            return ()
        if node.child_count == 0:
            return (node.type, _text(data, node))
        return (node.type, tuple(x for child in node.children if (x := tokens(data, child))))
    prefix = statements(probe.child_by_field_name("body"))
    actual = statements(body)
    if len(actual) <= len(prefix) or [tokens(raw, n) for n in actual[:len(prefix)]] != [
            tokens(probe_raw, n) for n in prefix]:
        raise ValueError("BLOCK_INSTANCE_DAILY_GUARD_DRIFT: " + behavior["behavior_id"])
