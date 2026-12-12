"""Choose an actual inspected Java occurrence site, never a fabricated event.

The shortlist is an evidence filter, not an automatic assignment. The model
must select the exact inspected symbol or explicitly decline. A selected
method still requires compilation and a gameplay acceptance test.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import re

from .fixed_template_generation import _validate_native_arguments
from .java_operation_ir import parameter_types
from .source_owned_hook import SourceHookUnavailable
from .source_owned_custom_event import site_satisfies_callback_contract


_STOPWORDS = frozenset({
    "player", "world", "game", "server", "client", "entity",
    "state", "event", "when", "then", "that", "this", "should",
    "have", "with", "from", "into", "requested", "action",
    "effect", "method", "callback", "mod", "minecraft",
})


def _words(text: object) -> set[str]:
    raw = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    # Java occurrence methods include short but meaningful verbs such as
    # use, hit, buy and pay. The old four-character minimum dropped them,
    # making an actual inspected producer invisible to the selection step.
    words = {x for x in re.findall(r"[a-z][a-z0-9]{2,}", raw.lower())
             if x not in _STOPWORDS and x not in {"the", "and", "for", "are"}}
    # Preserve exact inspected spellings, but also match common inflections:
    # an intent saying "buys" must not hide a real method called "buy".
    variants = set(words)
    for word in words:
        if len(word) > 3 and word.endswith("s"):
            variants.add(word[:-1])
        if len(word) > 5 and word.endswith("ing"):
            variants.add(word[:-3])
            variants.add(word[:-3] + "e")
    return variants


def _ranked_admitted_sites(matches, symbols, limit, contract_check):
    # Filter before taking the top N. A large set of similar but uncallable
    # symbols must not crowd a real owner-compatible source out of retrieval.
    if limit <= 0:
        return []
    result = []
    for _, ref, row in sorted(matches, key=lambda item: (-item[0], item[1])):
        if site_satisfies_callback_contract(symbols, ref, contract_check):
            result.append(row)
        if len(result) >= limit:
            break
    return result


def shortlist_verified_sites(behavior: Mapping, symbols: Mapping, *, limit=24,
                            side="COMMON", contract_check=None) -> list[dict]:
    """Include relevant *existing* Java methods, never an invented source owner."""
    words = _words(" ".join(str(behavior.get(key) or "") for key in (
        "trigger", "intent", "source_quote", "effects")))
    for key in ("runtime_state_reads", "runtime_state_writes"):
        for name in behavior.get(key) or ():
            words.update(_words(name))
    if not words:
        return []
    classes = {row.get("owner") for row in symbols.values()
               if isinstance(row, Mapping) and row.get("kind") == "CLASS"}
    matches = []
    for ref, row in symbols.items():
        if not isinstance(row, Mapping) or row.get("kind") != "METHOD":
            continue
        # Source-only client screens cannot become COMMON server Mixins.
        if str(row.get("side") or "COMMON").upper() == "CLIENT" and str(side).upper() != "CLIENT":
            continue
        owner, name = row.get("owner"), row.get("name")
        if (not isinstance(owner, str) or owner not in classes
                or not isinstance(name, str) or not name
                or name.startswith("<")):
            continue
        flags = int(row.get("access") or 0)
        if row.get("static") or flags & (8 | 256 | 1024 | 4096):
            continue
        # A method used to READ an observation is not necessarily the
        # occurrence that produces it. In production, keyword matching
        # selected getAvailableSpaceBelow and LWJGL sampleLocationsEnable as
        # candidate colonization hooks. Restrict occurrence injection to
        # actual target-game/project methods with action-like signatures.
        if re.match(r"^(?:get|is|has|can|read|peek)[A-Z_]", name):
            continue
        source_path = str(row.get("source_path") or row.get("source_file") or "")
        provenance = str(row.get("provenance") or "")
        is_project_method = source_path.startswith(
            ("src/main/java/", "src/client/java/")
        )
        # For custom gameplay, matching a random vanilla/library method name
        # is not evidence of the original occurrence. Autodiscovery is only
        # for code actually authored into this project; an explicitly bound,
        # separately verified vanilla Mixin remains possible through its
        # precise source_site_ref, never via full-classpath keyword search.
        if source_path and not is_project_method:
            continue
        if provenance and provenance != "materialized_source":
            continue
        method_words = _words(name)
        owner_words = _words(owner.rsplit(".", 1)[-1])
        method_matches = method_words & words
        owner_matches = owner_words & words
        if not method_matches:
            # Owner-name overlap alone must not choose arbitrary getters,
            # lifecycle callbacks or world-tick loops as a producer.
            continue
        # Exact method-name evidence is stronger than an owner coincidence.
        score = len(method_matches) * 4 + len(owner_matches)
        if score < 4:
            continue
        source = source_path
        if source.startswith(("src/main/java/", "src/client/java/")):
            score += 3
        matches.append((score, str(ref), {
            "ref": str(ref), "owner": owner, "method": name,
            "parameter_types": list(parameter_types(row)),
            "return_type": row.get("return_type"),
            "source_path": source or None,
        }))
    return _ranked_admitted_sites(matches, symbols, limit, contract_check)



def _single_admitted_tick(entries, symbols, contract_check):
    return (len(entries) == 1 and
            site_satisfies_callback_contract(symbols, entries[0][0], contract_check))


def choose_verified_sampled_tick_site(
    router, behavior: Mapping, symbols: Mapping, *, side="COMMON", contract_check=None,
) -> str | None:
    """Find an inspected lifecycle producer for a sampled *state predicate*.

    The normal event inventory can lack a Fabric tick callback even when the
    actual Minecraft tick implementation is present in the inspected target
    bytecode. In that case, a source-owned Mixin may observe that real tick.
    It does not supply the missing game state: individual runtime observers
    and mutations remain separate required source jobs.

    This is not a fallback for player actions or physical native occurrences.
    Never create an event from a guessed owner or method signature.
    """
    from .source_occurrence_integrity import occurrence_family
    from .host_action_occurrence import select_original_player_action

    if (str(side).upper() != "COMMON"
            or behavior.get("event_binding")
            or occurrence_family(behavior) is not None
            or select_original_player_action(behavior) is not None):
        return None

    tick_owners = {
        "net.minecraft.server.level.ServerLevel": ("world_state", "tick"),
        "net.minecraft.server.MinecraftServer": ("server_state", "tickServer"),
    }
    candidates: dict[str, list[tuple[str, Mapping]]] = {
        "world_state": [], "server_state": [],
    }
    for ref, row in symbols.items():
        if not isinstance(row, Mapping) or row.get("kind") != "METHOD":
            continue
        owner = str(row.get("owner") or "")
        wanted = tick_owners.get(owner)
        if wanted is None or row.get("name") != wanted[1]:
            continue
        parent = symbols.get(owner)
        if (not isinstance(parent, Mapping)
                or parent.get("kind") != "CLASS"
                or parent.get("provenance") == "construction_plan"
                or row.get("provenance") == "construction_plan"
                or str(row.get("side") or "COMMON").upper() == "CLIENT"
                or str(parent.get("side") or "COMMON").upper() == "CLIENT"):
            continue
        flags = int(row.get("access") or 0)
        if (row.get("return_type") != "void" or row.get("static")
                or flags & (8 | 256 | 1024 | 4096)):
            continue
        candidates[wanted[0]].append((str(ref), row))

    # Ambiguous overloads must not be resolved by a model's invented signature.
    inspected = {}
    for mode, entries in candidates.items():
        if not _single_admitted_tick(entries, symbols, contract_check):
            continue
        ref, row = entries[0]
        inspected[mode] = {
            "ref": ref, "owner": str(row["owner"]),
            "method": str(row["name"]),
            "parameter_types": list(parameter_types(row)),
        }
    if not inspected:
        return None

    schema = {
        "type": "object",
        "properties": {"observation": {
            "type": "string", "enum": [*inspected, "SOURCE_REQUIRED"],
        }},
        "required": ["observation"],
        "additionalProperties": False,
    }
    response = router.generate_structured_data(
        "planner", [
            {"role": "system", "content": (
                "Select a REAL inspected Minecraft tick source only for an "
                "automatically sampled state predicate or state transition. "
                "world_state observes each actual ServerLevel; server_state "
                "observes the MinecraftServer. A tick is not an original "
                "interaction, damage, cancellation, dimension travel or UI "
                "action. When the requested original occurrence cannot be "
                "faithfully sampled from these receivers, return SOURCE_REQUIRED. "
                "Selection creates only a source event; runtime values, state "
                "identity and gameplay effects must be implemented independently. "
                "Never invent a Java method or treat event selection as proof."
            )},
            {"role": "user", "content": json.dumps({
                "original_behavior": {
                    key: behavior.get(key) for key in (
                        "behavior_id", "trigger", "intent", "source_quote", "effects",
                        "runtime_state_reads", "runtime_state_writes",
                    )
                },
                "inspected_tick_source_sites": inspected,
            }, ensure_ascii=False)},
        ],
        data_name="select_inspected_sampled_tick_producer",
        parameters=schema,
    )
    mode = _validate_native_arguments(response, schema)["observation"]
    return inspected[mode]["ref"] if mode in inspected else None


def choose_verified_source_site(router, behavior: Mapping, symbols: Mapping, *,
                                side="COMMON", contract_check=None) -> str:
    behavior_id = str(behavior.get("behavior_id") or "")
    candidates = shortlist_verified_sites(behavior, symbols, side=side, contract_check=contract_check)
    if not candidates:
        raise SourceHookUnavailable(
            behavior_id, reason="no_relevant_inspected_source_site", inspected=0)
    valid = {row["ref"] for row in candidates}
    schema = {"type": "object", "properties": {
        "source_site_ref": {"type": "string", "enum": [*sorted(valid), "SOURCE_REQUIRED"]},
    }, "required": ["source_site_ref"], "additionalProperties": False}
    response = router.generate_structured_data(
        "planner", [
            {"role": "system", "content": (
                "Select only an exact inspected Java method that is the ORIGINAL "
                "occurrence source of the requested gameplay behavior. Its "
                "target instance and input arguments must expose the required "
                "runtime observation. Do not choose a similar-looking method "
                "merely because it compiles. If no candidate is the true "
                "occurrence, select SOURCE_REQUIRED. No Java code.")},
            {"role": "user", "content": json.dumps({
                "behavior": {key: behavior.get(key) for key in (
                    "behavior_id", "trigger", "intent", "effects",
                    "source_quote", "runtime_state_reads", "runtime_state_writes")},
                "inspected_source_sites": candidates,
            }, ensure_ascii=False)},
        ],
        data_name="select_inspected_source_producer_site", parameters=schema,
    )
    selected = _validate_native_arguments(response, schema)["source_site_ref"]
    if selected == "SOURCE_REQUIRED":
        raise SourceHookUnavailable(
            behavior_id, reason="custom_source_site_not_resolved",
            inspected=len(candidates))
    return selected
