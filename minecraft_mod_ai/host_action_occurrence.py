"""Compile explicitly requested player actions into a host-owned occurrence contract.

This is source planning, not a recovery of a failed model decision. The event
owner is determined from the ORIGINAL behavior before choosing an unrelated
Fabric callback or asking a 9B model whether an unseen Java method exists.
No command may be created from a world condition or an implicit player wish.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from collections.abc import Mapping

from .named_command_occurrence import named_command
from .player_action_modality import assess_player_action_modality
from .source_occurrence_integrity import occurrence_family
from .source_occurrence_error import SourceHookUnavailable

# This grammar admits a *stated actor and verb*, not a synthesized request.
_ACTOR = re.compile(
    r"(?:(?:when|once)\s+)?(?:(?:the|a)\s+)?(?:player|user)\s+"
    r"(?:(?:explicitly|manually|actively|deliberately)\s+)*"
    r"(?:(?:can|may|must|will|should)\s+)?"
    r"(?P<verb>[a-z]+)\b", re.IGNORECASE,
)
_KOREAN_ACTOR = re.compile(r"(?:플레이어|사용자)(?:가|는)\s*[^.;!?\n]{1,180}")
_KOREAN_MANUAL = re.compile(r"구매|거래|판매|선택|확인|요청|제작|건설|강화|설치|장착|교환|사용")
_PLAYER_PREREQUISITE = frozenset({
    "has", "have", "had", "wants", "want", "needs", "need",
    "owns", "own", "holds", "hold", "possesses", "possess",
})
_NON_ACTION = _PLAYER_PREREQUISITE | frozenset({
    "is", "are", "was", "were", "can", "could", "should", "must",
    "does", "do", "did", "gets", "get", "receives", "receive",
    "reaches", "reach", "arrives", "arrive", "enters", "enter",
    "travels", "travel", "dies", "die", "takes", "take",
    "falls", "fall", "suffers", "suffer", "spawns", "spawn",
    "accumulates", "accumulate", "becomes", "become",
})
_NO_MANUAL = re.compile(
    r"\b(?:automatically|autonomously|without\s+(?:any\s+)?(?:player|user)\s+input)\b"
    r"|자동으로|자동적|입력\s*없이|않(?:는|다)|안\s+", re.IGNORECASE,
)


def _actor_request(behavior, field, clause):
    actor = _ACTOR.match(clause)
    if actor:
        if actor["verb"].casefold() in _NON_ACTION:
            return None
    elif not (_KOREAN_ACTOR.match(clause) and _KOREAN_MANUAL.search(clause)
              and not _NO_MANUAL.search(clause)):
        return None
    if len(clause) > 512:
        return None
    try:
        scope = assess_player_action_modality(behavior, clause)
    except SourceHookUnavailable:
        return None
    return {"request_field": field, "request_quote": clause, "activation_scope": scope}


def _first_clause(behavior, field):
    return re.split(r"[;!?\n]|\.(?=\s|$)", str(behavior.get(field) or ""), maxsplit=1)[0].strip()


def select_original_player_action(behavior: Mapping) -> dict | None:
    """Only a player-led trigger can introduce a new manual dispatcher.

    Older plans put a player's prerequisite in trigger and the corresponding
    action in effects. An effect cannot change the initiating actor.
    """
    return None if occurrence_family(behavior) else _manual_request(behavior)


def _manual_request(behavior):
    if behavior.get("event_binding") or behavior.get("source_site_ref"):
        return None
    if named_command(behavior):
        from .named_command_occurrence import command_activation
        return command_activation(behavior)
    trigger = _first_clause(behavior, "trigger")
    actor = _ACTOR.match(trigger)
    if actor and actor["verb"].casefold() in _PLAYER_PREREQUISITE:
        return _actor_request(behavior, "effects", _first_clause(behavior, "effects"))
    return _actor_request(behavior, "trigger", trigger)


def activation_family(behavior):
    """One routing decision for native events, manual input and unbound observations."""
    return occurrence_family(behavior) or ("manual" if _manual_request(behavior) else None)


def _action_inputs(router, behavior, evidence):
    from .typed_action_authoring import author_action_metadata

    record = {"trigger": str(behavior.get("trigger") or ""),
              "server_action": str(behavior.get("intent") or ""),
              "original_behavior": dict(behavior), "activation_evidence": evidence}
    command = named_command(behavior)
    return command[1] if command else author_action_metadata(
        router, record, requested_prompt=str(behavior.get("source_quote") or ""))


def author_host_owned_player_occurrence(router, behavior, *, symbols,
                                        package, mod_id, minecraft_version):
    """Emit the host's typed event; MiMo may define bounded INPUTS, not its owner."""
    selected = select_original_player_action(behavior)
    if selected is None:
        return None
    from .source_owned_ui_event import _require_target
    _require_target(behavior, symbols, minecraft_version)
    return _render_action(router, behavior, selected, symbols, package, mod_id, minecraft_version)


def _render_action(router, behavior, selected, symbols, package, mod_id, minecraft_version):
    from .player_action_evidence import _behavior_hash
    from .source_owned_ui_event import plan_typed_ui_occurrence

    evidence = {"schema": "mmm/player-action-evidence-v1",
                "behavior_sha256": _behavior_hash(behavior), **selected}
    metadata = _action_inputs(router, behavior, evidence)
    return plan_typed_ui_occurrence(
        behavior=behavior, action_metadata=metadata, activation_evidence=evidence,
        package=package, mod_id=mod_id, minecraft_version=minecraft_version,
        symbols=symbols,
    )


def author_project_player_occurrence(router, behavior, *, project_root,
                                     symbols, package, minecraft_version, side):
    """Reuse or create an original manual action when native sources are unavailable."""
    selected = _project_request(behavior, symbols, project_root, minecraft_version, side)
    if selected is None:
        return None
    manifest = Path(project_root) / "src/main/resources/fabric.mod.json"
    if not manifest.is_file():
        raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_REQUIRED")
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict) or not isinstance(metadata.get("id"), str):
        raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_INVALID")
    from .source_owned_ui_event import existing_occurrence_plan
    existing = existing_occurrence_plan(
        project_root=project_root, symbols=symbols, behavior=behavior,
        package=package, mod_id=metadata["id"], minecraft_version=minecraft_version)
    if existing is not None:
        return existing
    return _render_action(router, behavior, selected, symbols, package, metadata["id"], minecraft_version)


def daily_request(row, bindings, side):
    """Only a grounded cadence with actual player writes can fan out per player."""
    if side != "COMMON" or row.get("event_binding") or row.get("source_site_ref"):
        return False
    from .host_callback_state_context import state_owners
    from .player_day_cadence import player_daily
    owners = state_owners(json.loads(bindings.get("shared_state_contract_json") or "{}"))
    return player_daily(row, owners)


def has_host_occurrence(behavior, *, symbols, context, bindings, side):
    return daily_request(behavior, bindings, side) or has_host_manual_occurrence(
        behavior, symbols=symbols, context=context, bindings=bindings, side=side)


def _project_request(behavior, symbols, project_root, minecraft_version, side):
    if not project_root or str(side).upper() == "CLIENT":
        return None
    selected = select_original_player_action(behavior)
    if selected is None:
        return None
    from .source_owned_ui_event import _require_target
    try:
        _require_target(behavior, symbols, minecraft_version)
    except SourceHookUnavailable:
        return None
    return selected


def _project_target(context, bindings):
    context = context or {}
    return (context.get("project_root"),
            context.get("target", {}).get("minecraft_version") or bindings.get("minecraft_version"))


def has_host_manual_occurrence(behavior, *, symbols, context, bindings, side):
    root, version = _project_target(context, bindings)
    return _project_request(behavior, symbols, root, version, side) is not None


def _require_site_contract(behavior, source_ref, symbols, contract_check):
    from .source_owned_custom_event import site_satisfies_callback_contract
    if not site_satisfies_callback_contract(symbols, source_ref, contract_check):
        raise SourceHookUnavailable(str(behavior.get("behavior_id") or ""),
                                    reason="source_site_missing_required_runtime_identity", inspected=1)


def _admit_manual_occurrence(produced, contract_check):
    if produced is None or contract_check is None:
        return produced
    return produced if contract_check(produced["callback"]) else None


def _pinned_occurrence(behavior, source_ref, symbols, contract_check):
    if source_ref:
        _require_site_contract(behavior, source_ref, symbols, contract_check)
        return source_ref, False, None
    if behavior.get("event_binding"):
        raise SourceHookUnavailable(str(behavior.get("behavior_id") or ""),
                                    reason="pinned_occurrence_not_bound", inspected=0)
    return None


def resolve_unbound_source_occurrence(router, behavior, *, source_ref, context,
                                      symbols, package, bindings, side, contract_check=None):
    """Resolve a pinned site or the exact native/manual producer contract."""
    from .compound_runtime_interactions import _compound_native_activation
    if _compound_native_activation(behavior.get("trigger")):
        raise SourceHookUnavailable(str(behavior.get("behavior_id") or ""),
                                    reason="compound_occurrence_requires_atomic_owner_plan", inspected=0)
    pinned = _pinned_occurrence(behavior, source_ref, symbols, contract_check)
    if pinned:
        return pinned
    from .source_owned_site_choice import (
        choose_verified_sampled_tick_site, choose_verified_source_site,
    )
    from .player_day_cadence import verified_tick
    if daily_request(behavior, bindings, side):
        return verified_tick(symbols, contract_check, behavior["behavior_id"])
    root, version = _project_target(context, bindings)
    produced = author_project_player_occurrence(
        router, behavior, project_root=root, symbols=symbols, package=package,
        minecraft_version=version, side=side)
    if _admit_manual_occurrence(produced, contract_check) is not None:
        return None, False, produced
    sampled = choose_verified_sampled_tick_site(router, behavior, symbols, side=side, contract_check=contract_check)
    if sampled:
        return sampled, True, None
    return choose_verified_source_site(router, behavior, symbols, side=side,
                                       contract_check=contract_check), False, None
