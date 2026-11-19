"""Source-first admission for vague, model-authored resource bundle worksheets.

A generic asset-bundle worksheet row does not prove that the user requested
independently generated artwork. The user request and a separately authored
behavior/verification contract, not the worksheet's prose, govern whether an
unbacked asset producer is mandatory. Explicit concrete assets are never
reclassified here; they still require their own real producer and artifact proof.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256
import json
import re
from typing import Any

_GENERIC_BUNDLE_KINDS = frozenset({
    "asset", "assets", "asset_bundle", "resource_bundle", "resource_assets",
})


def _independent_asset_source_requirements(
    request_scope: Mapping[str, Any],
) -> dict[str, str]:
    """Only exact verbatim user spans can authorize source-first adjudication."""
    prompt = str(request_scope.get("requested_prompt") or "")
    result: dict[str, str] = {}
    for requirement in request_scope.get("requirements", ()):
        if not isinstance(requirement, Mapping):
            continue
        rid = requirement.get("requirement_id")
        span = requirement.get("source_span")
        if not isinstance(rid, str) or not rid or not isinstance(span, Mapping):
            continue
        start, end, original = span.get("start"), span.get("end"), span.get("text")
        if (
            type(start) is not int or type(end) is not int
            or not (0 <= start < end <= len(prompt))
            or original != prompt[start:end]
            or rid in result
        ):
            continue
        result[rid] = original
    return result


def _is_generic_asset_bundle(row: Mapping[str, Any]) -> bool:
    kind = row.get("kind")
    if not isinstance(kind, str):
        return False
    normalized = re.sub(r"[^a-z0-9]+", "_", kind.casefold()).strip("_")
    return normalized in _GENERIC_BUNDLE_KINDS


def _source_requires_independent_asset_producer(
    router: Any,
    original_excerpt: str,
    complete_original_prompt: str,
) -> bool:
    """Resolve source intent without ever showing the model the suspect row."""
    from jsonschema import Draft202012Validator

    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling

    schema = {
        "type": "object",
        "properties": {
            "independent_asset_required": {"type": "boolean"},
        },
        "required": ["independent_asset_required"],
        "additionalProperties": False,
    }
    response = generate_fixed_template_value(
        router, "planner",
        (
            {"role": "system", "content": (
                "Read only the original user request and the highlighted verbatim "
                "feature excerpt. Determine whether the request explicitly "
                "requires independent custom asset output for that feature "
                "(for example a bespoke texture, image, model, sound, or resource "
                "pack) beyond ordinary functional item/block/UI registration "
                "and default Minecraft asset references. Do not infer a custom "
                "asset requirement solely because the user requests a gameplay "
                "feature. A request for distinct appearance, custom artwork, "
                "or standalone assets DOES require a producer. Respond with the "
                "single schema-required boolean, without guessing any asset "
                "contents or changing the user's feature requirements."
            )},
            {"role": "user", "content": json.dumps(
                {"original_source_excerpt": original_excerpt,
                 "complete_original_prompt": complete_original_prompt},
                ensure_ascii=False,
            )},
        ),
        response_schema=schema,
        enable_tools=False,
        description="Verify an independent custom asset obligation against original user text.",
        output_token_ceiling=effective_structured_output_token_ceiling(schema),
    )
    Draft202012Validator(schema).validate(response)
    return response["independent_asset_required"]


def resolve_auxiliary_asset_bundles(
    router: Any,
    sections: Mapping[str, Any],
    request_scope: Mapping[str, Any],
    *,
    media_paths: tuple[str, ...] = (),
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Do not let model-invented vague asset packages block executable features.

    Concrete texture, model, and sound records are NEVER dropped. Generic
    bundles are removed only if an independently verified original request
    span does not demand a standalone asset AND the same original requirement
    already has an independent behavior outcome and verification contract.
    Keep a full audit record; failure to classify leaves the obligation active.
    """
    result = deepcopy(dict(sections))
    resources = result.get("resources_and_ui")
    spec = resources.get("specification") if isinstance(resources, Mapping) else None
    rows = spec.get("assets") if isinstance(spec, Mapping) else None
    if not isinstance(rows, list) or not rows:
        return result, []

    # Uploaded reference images/files may define exact art requirements not
    # representable by a verbatim text span. Preserve them for a real producer.
    if media_paths:
        return result, []

    original = _independent_asset_source_requirements(request_scope)
    if not original:
        return result, []

    from .persistence_transfer_semantics import _other_authored_obligation

    decisions: dict[str, bool] = {}
    kept = []
    removed = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping) or not _is_generic_asset_bundle(row):
            kept.append(row)
            continue
        owner = row.get("source_requirement_id")
        if not isinstance(owner, str) or owner not in original:
            kept.append(row)
            continue
        if not _other_authored_obligation(result, owner):
            kept.append(row)
            continue
        if owner not in decisions:
            decisions[owner] = _source_requires_independent_asset_producer(
                router, original[owner],
                str(request_scope.get("requested_prompt") or ""),
            )
        if decisions[owner]:
            kept.append(row)
            continue
        # Do not treat a vague visual-asset suggestion as an implemented
        # artifact. Declassify the unsupported suggestion but keep the exact
        # source requirement, gameplay and verification records unchanged.
        removed.append({
            "classification": "auxiliary_bundle_not_source_required",
            "original_index": index,
            "source_requirement_id": owner,
            "source_excerpt_sha256": "sha256:" + sha256(
                original[owner].encode("utf-8")
            ).hexdigest(),
            "record": deepcopy(dict(row)),
            "artifact_produced": False,
        })
    if removed:
        spec["assets"] = kept
    return result, removed
