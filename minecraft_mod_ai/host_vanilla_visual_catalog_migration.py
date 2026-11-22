"""Pinned HOST migration for removing custom item/block texture generation.

Only the exact checked-in published HOST catalog may move its two reviewed
model templates from mod-owned PNG paths to real vanilla asset references.
The immutable version-context IDs are recomputed after the change. Unknown
catalogs and unknown template edits are not silently reapproved.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256

from .resolved_version_context import ResolvedVersionContext, _encode

_REVIEWED = {
    "minecraft/resource/item/model_generated": (
        "minecraft/item/model",
        "sha256:dfdadebbf685b841ea0b5e145eb82122121a00d01899123f0b4e210cad0dc166",
        "sha256:5a714a97ca63d1911ea839df05695ff5c5fd8fbdcb429fe9421e4ccf7817cb78",
    ),
    "minecraft/resource/block/model_cube_all": (
        "minecraft/block/model",
        "sha256:c9afd77381da5988702982a64d33c2b46b6471d9b87ff1412481e1a7dac5aa95",
        "sha256:ab18fc9f49044f9a8808d0e7ee807619dfbc55466ef5a82278862e66d6aff93c",
    ),
}

# SHA-256 of the actual YAML bytes registered by ImplementationRegistry.
# Distinct from the parsed-template fingerprints in _REVIEWED.
_IMPLEMENTATION_HASHES = {
    "minecraft/resource/item/model_generated": (
        "sha256:be3a61616d9e90e347b27822974b5931075610781bd1741d97aa2276c72761d7",
        "sha256:cdb35b8166690ae52101235c75485d32f12707c66458c770ebf250a23e2587b7",
    ),
    "minecraft/resource/block/model_cube_all": (
        "sha256:2fe331d152fa373377155cf061d71034b0726bd6cc983c8723b3f8cc3f642ea9",
        "sha256:3a84c55550cb7a89a31892f9fc024851aac79643b83e179c10aa2c35ba6a92e9",
    ),
}


def migrate_published_vanilla_visual_authority(
    catalog: dict, *, published_catalog_sha256: str,
) -> dict:
    from .host_generator_catalog_migration import _PUBLISHED_CATALOG_SHA256
    from .task_template_catalog import RUNTIME_TEMPLATE_ROOT, load_template

    # Do not accept a stale model file simply because its path looks familiar.
    # The new canonical templates are pinned to these reviewed exact bytes.
    for template_id, (_leaf, _old, new) in _REVIEWED.items():
        actual = "sha256:" + sha256(
            _encode(load_template(template_id)).encode("utf-8")
        ).hexdigest()
        if actual != new:
            raise ValueError(
                "VANILLA_VISUAL_TEMPLATE_REVISION_UNREVIEWED: " + template_id
            )
        live_implementation = "sha256:" + sha256(
            (RUNTIME_TEMPLATE_ROOT / (template_id + ".yaml")).read_bytes()
        ).hexdigest()
        if live_implementation != _IMPLEMENTATION_HASHES[template_id][1]:
            raise ValueError(
                "VANILLA_VISUAL_IMPLEMENTATION_REVISION_UNREVIEWED: " + template_id
            )
    if published_catalog_sha256 != _PUBLISHED_CATALOG_SHA256:
        return catalog
    result = deepcopy(catalog)
    auto_before = result["auto_context_id"]
    remap: dict[str, str] = {}
    if len(result.get("bundles", [])) != 43:
        raise ValueError("VANILLA_VISUAL_CATALOG_SCOPE_UNRECOGNIZED")
    for bundle in result["bundles"]:
        version = str(bundle["target"]["minecraft_version"])
        facts = bundle["host_facts"]
        rules = facts["artifact_rules"]
        bindings = facts["leaf_bindings"]
        changed = False
        # Retire the historical texture responsibility leaves from the
        # resolved HOST authority. Their old catalog rows were model-generator
        # candidates, not approved pixel assets; they must not be discoverable
        # in an active target after the feature has been removed.
        retired = {
            "minecraft/item/texture",
            "minecraft/block/texture",
            "minecraft/texture/dimensions",
            "minecraft/texture/encoding",
            "minecraft/texture/frames",
            "minecraft/texture/generation",
            "minecraft/texture/integration",
            "minecraft/texture/palette",
            "minecraft/texture/requirement",
            "minecraft/texture/resource_path",
            "minecraft/texture/transparency",
            "minecraft/texture/validation",
        }
        for leaf in retired:
            if leaf in bindings:
                del bindings[leaf]
                changed = True
        for template_id, (leaf, old, new) in _REVIEWED.items():
            rule = rules.get(template_id)
            binding = bindings.get(leaf)
            impl = binding.get("implementation") if isinstance(binding, dict) else None
            if not isinstance(rule, dict) or not isinstance(impl, dict):
                raise ValueError("VANILLA_VISUAL_BINDING_MISSING: " + version)
            if (impl.get("template") != template_id
                    or impl.get("implementation_id") != template_id
                    or impl.get("executor_type") != "deterministic_renderer"):
                raise ValueError("VANILLA_VISUAL_BINDING_UNRECOGNIZED: " + version)
            recorded = rule.get("template_sha256")
            if recorded == old:
                rule["template_sha256"] = new
                changed = True
            elif recorded != new:
                raise ValueError(
                    "VANILLA_VISUAL_TEMPLATE_HASH_UNRECOGNIZED: " + version
                )
            old_impl_hash, new_impl_hash = _IMPLEMENTATION_HASHES[template_id]
            recorded_impl_hash = impl.get("implementation_sha256")
            if recorded_impl_hash == old_impl_hash:
                impl["implementation_sha256"] = new_impl_hash
                changed = True
            elif recorded_impl_hash != new_impl_hash:
                raise ValueError(
                    "VANILLA_VISUAL_IMPLEMENTATION_HASH_UNRECOGNIZED: "
                    + version + "/" + leaf
                )
        previous = bundle["context_id"]
        if changed:
            snapshot = {
                "target": bundle["target"],
                "host_facts": facts,
                "source": bundle["source"],
            }
            bundle["context_id"] = ResolvedVersionContext(
                _encode(snapshot)
            ).context_id
        remap[previous] = bundle["context_id"]
    if auto_before not in remap:
        raise ValueError("VANILLA_VISUAL_AUTO_CONTEXT_MISSING")
    result["auto_context_id"] = remap[auto_before]
    return result
