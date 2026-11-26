"""Shared atomic checkpoint storage and inspected construction evidence."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .construction_retrieval import ConstructionEvidenceIndex
from .first_pass_java_declarations import declaration_frame, render_declaration
from .java_region_parser import _parse
from .model_concurrency import model_execution_publication

_CLAIM_MUTEX = threading.Lock()
_CLAIM_LOCKS = {}


@contextmanager
def _claim_checkpoint(path):
    """One notebook/kernel owns inference and publication for this feature."""
    from .runner_lock_contract import _acquire, _release

    lock_path = path.with_suffix(".lock")
    with _CLAIM_MUTEX:
        mutex = _CLAIM_LOCKS.setdefault(str(lock_path), threading.RLock())
    with mutex:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        acquired = False
        deadline = time.monotonic() + 1800
        try:
            while not acquired:
                try:
                    _acquire(descriptor)
                    acquired = True
                except (BlockingIOError, OSError) as error:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("CONSTRUCTION_DIRECT_CHECKPOINT_LOCK_TIMEOUT") from error
                    time.sleep(0.2)
            yield
        finally:
            if acquired:
                _release(descriptor)
            os.close(descriptor)


def _digest(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str).encode("utf-8")).hexdigest()


def eligible(bindings, context, behaviors):
    """The retired independent raw-source author is never selectable."""
    return False


def _read_checkpoint(path, identity):
    if not path.is_file():
        return {}
    envelope = json.loads(path.read_text(encoding="utf-8"))
    if envelope.get("identity") != identity:
        raise ValueError("CONSTRUCTION_DIRECT_CHECKPOINT_BINDING_MISMATCH")
    records = envelope.get("members")
    if not isinstance(records, dict) or envelope.get("digest") != _digest(records):
        raise ValueError("CONSTRUCTION_DIRECT_CHECKPOINT_CORRUPT")
    for value in records.values():
        if not isinstance(value, str) or not value:
            raise ValueError("CONSTRUCTION_DIRECT_CHECKPOINT_MEMBER_INVALID")
    return records


def _save_checkpoint(path, identity, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    envelope = {"schema_version": "mmm/construction-direct-v1",
                "identity": identity, "members": members,
                "digest": _digest(members)}
    temp = path.with_name("." + path.name + "." + uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(envelope, ensure_ascii=False, sort_keys=True),
                        encoding="utf-8")
        with model_execution_publication():
            temp.replace(path)
    finally:
        if temp.exists():
            temp.unlink()


def _evidence(index, intent, source_pages, *, source_effect=False):
    """Expose only ranked, inspected target symbols and actual installed source."""
    goal = index.prepare(intent, kinds=("METHOD", "CONSTRUCTOR", "FIELD", "CLASS"))
    page = index.page(goal, 0)
    # Direct Java source bypassed the typed operation binder, allowing the 9B
    # model to pick FabricEntityDataRegistry or EntityRenderers for entity
    # *type* registration. Apply the same functional admission gate before
    # a candidate is ever shown to the direct source generator.
    from .construction_api_admission import api_semantic_admissible, root_action_stems
    action_required = bool(root_action_stems(intent))
    target_api = []
    rejected = 0
    # The Minecraft gameplay author must not receive Vulkan/graphics SDK
    # symbols merely because an intent mentions "space" or "world".
    # Real client rendering tasks are the exception, never server gameplay.
    path_lower = str(getattr(index, "target_path", "")).casefold()
    client_rendering = ("render" in path_lower or "src/client/" in path_lower)
    def ranked_candidates():
        # A source-effect query must not stop at a page of incidental
        # classpath infrastructure. Continue on the existing indexed frontier
        # with a bounded search, preserving exact symbol identities.
        current = page
        maximum_pages = 8 if source_effect else 1
        for page_number in range(maximum_pages):
            yield from current["matches"]
            offset = current.get("next_offset")
            if page_number + 1 == maximum_pages or type(offset) is not int:
                break
            current = index.page(goal, offset)

    for candidate in ranked_candidates():
        row = index.symbols.get(candidate.get("symbol_id"), {})
        owner_name = str(row.get("owner", ""))
        # Desktop widgets, logging presentation and CLI rendering do not
        # supply an authoritative Minecraft source-effect endpoint. They
        # remain on the installed classpath for ordinary Java authoring.
        if source_effect and owner_name.startswith((
                "java.awt.", "javax.swing.", "javafx.",
                "org.apache.logging.", "org.slf4j.", "ch.qos.logback.",
                "joptsimple.", "picocli.", "org.apache.commons.cli.")):
            rejected += 1
            continue
        if owner_name.startswith(("org.lwjgl.", "org.joml.")) and not client_rendering:
            rejected += 1
            continue
        if (row.get("kind") == "METHOD"
                and row.get("owner") == getattr(index, "owner", None)):
            # A planned declaration of the very class being authored is not
            # a target API implementation. Accepted siblings remain available
            # as actual source below, rather than inviting recursive self-calls.
            rejected += 1
            continue
        if (action_required and row.get("kind") == "METHOD"
                and not api_semantic_admissible("call", intent, row)):
            rejected += 1
            continue
        if (not str(getattr(index, "target_path", "")).startswith("src/client/")
                and row.get("side") == "CLIENT"):
            rejected += 1
            continue
        target_api.append(candidate)
        if len(target_api) >= 8:
            break
    # CONSTRUCTION_ENTITY_TYPE_CLASS_ANCHORS: exact installed classes only.
    # Concrete entity source needs a real inherited constructor contract,
    # which a free-text "implement entity" method search cannot guarantee.
    if (getattr(index, "contract", {}) or {}).get("canonical_leaf") == "minecraft/entity/type":
        from .construction_state import symbol_record
        anchors = (
            "net.minecraft.world.entity.Entity",
            "net.minecraft.world.entity.Mob",
            "net.minecraft.world.entity.monster.Monster",
            "net.minecraft.world.level.Level",
            "net.minecraft.world.entity.EntityType",
        )
        grounded = []
        for anchor in anchors:
            for key in index.by_owner.get(anchor, ()):
                row = index.symbols.get(key, {})
                if row.get("kind") == "CLASS":
                    grounded.append(symbol_record(key, row))
                    break
        known = {row.get("symbol_id") for row in grounded}
        target_api = (grounded + [
            row for row in target_api if row.get("symbol_id") not in known
        ])[:8]
    # A ranked free-text search can return only irrelevant classes. For
    # recognizable gameplay kinds, recover a small set of *actual indexed*
    # official/Fabric symbols instead of sending ungrounded suggestions.
    hints = (intent + " " + path_lower).casefold()
    anchors = {
        "entity": ("net.minecraft.world.entity.EntityType",
                   "net.minecraft.world.entity.MobCategory",
                   "net.minecraft.core.Registry",
                   "net.minecraft.core.registries.BuiltInRegistries"),
        "block": ("net.minecraft.world.level.block.Block",
                  "net.minecraft.world.level.block.state.BlockBehaviour",
                  "net.minecraft.core.registries.BuiltInRegistries"),
        "item": ("net.minecraft.world.item.Item",
                 "net.minecraft.core.registries.BuiltInRegistries"),
        "command": ("net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback",
                    "net.minecraft.commands.Commands"),
    }
    from .construction_state import symbol_record
    known_keys = {item.get("symbol_id") for item in target_api}
    for cue, owners in anchors.items():
        if cue not in hints:
            continue
        for owner_name in owners:
            # Never fabricate a symbol from a guessed API name: it must exist
            # as a CLASS record in the exact selected target symbol index.
            for key in index.by_owner.get(owner_name, ()):
                row = index.symbols.get(key, {})
                if row.get("kind") != "CLASS" or key in known_keys:
                    continue
                target_api.append(symbol_record(key, row))
                known_keys.add(key)
                break
            if len(target_api) >= 8:
                break
        if len(target_api) >= 8:
            break
    result = {"target_api": target_api, "source": [],
              "typed_input_producers": [], "rejected_unrelated_api_count": rejected}
    # A correct registration API is not actionable if the small model must
    # discover every receiver and argument by blind paging. Resolve short,
    # exact-type producer evidence from the *already indexed* target bytecode.
    # The absence of a producer is only missing evidence, not proof that an
    # object cannot be built by composing a constructor or builder.
    from .java_operation_ir import parameter_types
    from .construction_state import symbol_record
    from .construction_api_admission import _words
    goal_words = set(_words(intent))
    input_types = []
    for candidate in result["target_api"][:3]:
        key = candidate.get("symbol_id")
        api = index.symbols.get(key, {})
        for type_ in parameter_types(api)[:5]:
            base = type_.split("[", 1)[0]
            if base in index.symbols and base not in input_types:
                input_types.append(base)
            if len(input_types) >= 6:
                break
        if len(input_types) >= 6:
            break
    for type_ in input_types:
        producers = []
        for key in sorted(
            index.member_result_keys.get(type_, ()),
            key=lambda name: (
                {"CONSTRUCTOR": 0, "METHOD": 1, "FIELD": 2}.get(
                    index.symbols.get(name, {}).get("kind"), 3),
                name,
            ),
        ):
            row = index.symbols.get(key, {})
            if row.get("kind") not in {"METHOD", "CONSTRUCTOR", "FIELD"}:
                continue
            if row.get("kind") != "CONSTRUCTOR" and not (
                row.get("static") or row.get("access", 0) & 8
            ):
                continue
            # A static EntityType.ARROW is type-correct but cannot create
            # the requested alien. Fields must be relevant to this feature,
            # not merely share the return type.
            if row.get("kind") == "FIELD" and not (
                set(_words(row.get("name", ""))) & goal_words
            ):
                continue
            if not index.accessible(key, constructor=row.get("kind") == "CONSTRUCTOR"):
                continue
            producers.append(symbol_record(key, row))
            if len(producers) >= 2:
                break
        result["typed_input_producers"].append({
            "required_type": type_, "verified_producers": producers,
        })
    for candidate in page["source_candidates"][:4]:
        ref, offset = candidate["source_ref"], candidate["offset"]
        units = source_pages.get(ref, ())
        if not units or offset >= len(units):
            continue
        unit = units[offset]
        if unit.get("authority") in {
            "reference_only_port_required", "reference_only_requires_target_adaptation"
        }:
            continue
        result["source"].append({
            "path": ref, "authority": unit.get("authority", "inspected_materialized_source"),
            "signature": unit.get("signature", ""),
            "source_sha256": unit.get("source_sha256", ""),
            "code": unit.get("code", "")[:8000],
        })
    return result


def compose_feature(router, spec, context, behaviors, *, package, name, owner, source_context=()):
    """Historical import name; never author independent raw Java bodies."""
    from .construction_host_source import compose_host_java_source
    return compose_host_java_source(
        router, spec, context, package=package, name=name, owner=owner,
        behaviors=behaviors, source_context=source_context,
    )
