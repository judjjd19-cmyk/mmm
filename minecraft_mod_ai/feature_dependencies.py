"""Keep the source dependency graph intact across module lowering and batching."""

import re


def feature_module_id(feature_id: str) -> str:
    return "feature_" + re.sub(r"[^a-z0-9_]", "_", feature_id.casefold())


def is_integration(module):
    return (module.kind == "integration" and isinstance(module.config, dict)
            and module.config.get("integration_type") == "artifact_graph_owned")


def feature_prerequisites(content_modules, member_ids):
    """Keep actual resource owners and explicitly referenced transports.

    Standalone channel registrations are started by Fabric. An unrelated
    channel supplies no Java dependency to a gameplay initializer. A consumer
    that declares a channel dependency still orders it transitively.
    """
    members = set(member_ids)
    own = {feature_module_id(member) for member in member_ids}
    for module in content_modules:
        if module.module_id in own:
            continue
        if module.kind == "networking":
            refs = module.config.get("requirement_refs")
            if refs and members.isdisjoint(refs):
                continue
        yield module


def feature_consumers(modules):
    """Do not add undeclared prerequisites by batching unrelated work together."""
    consumers = {m.module_id: set() for m in modules}
    for module in reversed(modules):
        # A separately committed initializer is a boundary. Its own users
        # order it directly, so do not propagate the entire downstream DAG.
        downstream = {module.module_id} if is_integration(module) else consumers[module.module_id]
        for dep in module.depends_on:
            if dep in consumers:
                consumers[dep].update(downstream)
    return {key: frozenset(value) for key, value in consumers.items()}
