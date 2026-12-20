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
    r"(?<![a-z])(?:the\s+)?(?:player|user)\s+"
    r"(?:(?:explicitly|manually|actively|deliberately)\s+)*"
    r"(?:(?:can|may|must|will|should)\s+)?"
    r"(?P<verb>[a-z]+)\b", re.IGNORECASE,
)
_KOREAN_ACTOR = re.compile(r"(?:플레이어|사용자)(?:가|는)\s*[^.;!?\n]{1,180}")
_KOREAN_MANUAL = re.compile(r"구매|거래|판매|선택|확인|요청|제작|건설|강화|설치|장착|교환|사용")
_NON_ACTION = frozenset({
    "has", "have", "had", "wants", "want", "needs", "need",
    "is", "are", "was", "were", "can", "could", "should", "must",
    "does", "do", "did", "gets", "get", "receives", "receive",
    "reaches", "reach", "arrives", "arrive", "enters", "enter",
    "travels", "travel", "dies", "die", "takes", "take",
    "falls", "fall", "suffers", "suffer", "spawns", "spawn",
    "owns", "own", "holds", "hold", "possesses", "possess",
    "accumulates", "accumulate", "becomes", "become",
})
_NO_MANUAL = re.compile(
    r"\b(?:automatically|autonomously|without\s+(?:any\s+)?(?:player|user)\s+input)\b"
    r"|자동으로|자동적|입력\s*없이|않(?:는|다)|안\s+", re.IGNORECASE,
)


def _clauses(text):
    return (item.strip() for item in re.split(r"[.;!?\n]+", text) if item.strip())


def select_original_player_action(behavior: Mapping) -> dict | None:
    """Identify an actual player command, not a model-invented UI trigger.

    The selection binds to the exact original field/substring, which is
    revalidated by the existing activation-scope verifier at materialization.
    Any explicit source site/event binding takes precedence elsewhere.
    """
    # Never turn a physical Minecraft callback (mining, damage, death, etc.)
    # into an invented button or server command.
    if occurrence_family(behavior):
        return None
    if named_command(behavior):
        from .named_command_occurrence import command_activation
        return command_activation(behavior)
    return _find_actor_clause(behavior)


def _find_actor_clause(behavior):
    for field in ("trigger", "effects"):
        for clause in _clauses(str(behavior.get(field) or "")):
            for actor in _ACTOR.finditer(clause):
                verb = actor["verb"].casefold()
                if verb in _NON_ACTION:
                    continue
                original = clause[actor.start():].strip()
                # Directly bind a short original action clause, never compose
                # a new sentence, even if the user's request is in Korean.
                if len(original) > 512:
                    continue
                try:
                    scope = assess_player_action_modality(behavior, original)
                except SourceHookUnavailable:
                    continue
                return {"request_field": field, "request_quote": original,
                        "activation_scope": scope}
            # Korean requires the original explicit action marker; unbound
            # nouns/prerequisites are not silently converted into commands.
            for actor in _KOREAN_ACTOR.finditer(clause):
                original = actor.group().strip()
                if (len(original) > 512 or _NO_MANUAL.search(original)
                        or not _KOREAN_MANUAL.search(original)):
                    continue
                try:
                    scope = assess_player_action_modality(behavior, original)
                except SourceHookUnavailable:
                    continue
                return {"request_field": field, "request_quote": original,
                        "activation_scope": scope}
    return None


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
    from .player_action_evidence import _behavior_hash
    from .source_owned_ui_event import plan_typed_ui_occurrence
    from .source_owned_ui_event import _require_target
    _require_target(behavior, symbols, minecraft_version)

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
    if str(side).upper() == "CLIENT":
        return None
    if not project_root or (select_original_player_action(behavior) is None
                            and not (Path(project_root) / ".mmm/typed-ui-producers").is_dir()):
        return None
    import json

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
    if select_original_player_action(behavior) is None:
        return None
    return author_host_owned_player_occurrence(
        router, behavior, symbols=symbols, package=package,
        mod_id=metadata["id"], minecraft_version=minecraft_version,
    )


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


def has_host_manual_occurrence(behavior, *, symbols, context, bindings, side):
    """Only an original, unpinned manual action on the checked UI ABI qualifies."""
    if side == "CLIENT" or behavior.get("event_binding"):
        return False
    if select_original_player_action(behavior) is None:
        return False
    from .source_owned_ui_event import _require_target
    version = (context or {}).get("target", {}).get("minecraft_version") or bindings.get("minecraft_version")
    try:
        _require_target(behavior, symbols, version)
    except SourceHookUnavailable:
        return False
    return bool((context or {}).get("project_root"))


def _project_manual_occurrence(router, behavior, *, context, symbols, package, bindings, side):
    context = context or {}
    return author_project_player_occurrence(
        router, behavior, project_root=context.get("project_root"), symbols=symbols,
        package=package, minecraft_version=context.get("target", {}).get("minecraft_version")
        or bindings.get("minecraft_version"), side=side,
    )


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
    args = {"context": context, "symbols": symbols, "package": package,
            "bindings": bindings, "side": side}
    if has_host_manual_occurrence(behavior, symbols=symbols, context=context,
                                  bindings=bindings, side=side):
        produced = _admit_manual_occurrence(_project_manual_occurrence(router, behavior, **args), contract_check)
        if produced is not None:
            return None, False, produced
    sampled = choose_verified_sampled_tick_site(router, behavior, symbols, side=side, contract_check=contract_check)
    if sampled:
        return sampled, True, None
    try:
        return choose_verified_source_site(router, behavior, symbols, side=side,
                                           contract_check=contract_check), False, None
    except SourceHookUnavailable:
        if occurrence_family(behavior) is not None:
            raise
        produced = _admit_manual_occurrence(_project_manual_occurrence(router, behavior, **args), contract_check)
        if produced is not None:
            return None, False, produced
        raise
