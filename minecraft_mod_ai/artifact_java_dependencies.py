"""Java source visibility shared by feature lowering, graph admission and dispatch."""
from __future__ import annotations

import json
from collections import defaultdict

from . import task_template_catalog
from .side_enforcement import get_allowed_sides_for_leaf


class JavaSourceSideMismatch(ValueError):
    """A source dependency cannot be read by the declared consumer."""

    def __init__(self, side, required_side, consumer, path):
        self.consumer = consumer
        super().__init__(f"RUNTIME_OWNER_{side.upper()}_{required_side.upper()}_DEPENDENCY: "
                         f"{consumer} requires {path}")


def producer_java_source(job):
    """Canonical generators own their specification target. Templates own their patch target."""
    inputs = job.deterministic_inputs.get("_canonical_inputs")
    if inputs is not None:
        spec = task_template_catalog.canonical_specification_input(job.canonical_leaf, inputs)
        if spec.get("language") != "java":
            return None
        path = spec.get("target_path")
    else:
        path = getattr(job, "target_path", "")
        spec = {}
    return (path, spec) if isinstance(path, str) and path.endswith(".java") else None


def source_visible(side, path, producer_side=None):
    # A legacy client generator can live in main. Both its declared side and
    # its physical source set must be accessible to the consumer.
    allowed = get_allowed_sides_for_leaf(side)
    return ((producer_side or "COMMON").upper() in allowed
            and ("CLIENT" in allowed or not path.replace("\\", "/").startswith("src/client/java/")))


def assert_source_visible(side, path, *, consumer, producer_side=None):
    if not source_visible(side, path, producer_side):
        required_side = ("CLIENT" if path.replace("\\", "/").startswith("src/client/java/")
                         else producer_side or "COMMON")
        raise JavaSourceSideMismatch(side, required_side, consumer, path)


def java_code_port_paths(job, spec):
    """Only a manifest code fragment transports source. A receipt can enforce order across sides."""
    if not job.produces:
        return {}
    outputs = task_template_catalog.load_template(job.canonical_leaf)["outputs"]
    if len(job.produces) != len(outputs):
        raise ValueError(f"ARTIFACT_GENERATOR_OUTPUT_PORT_ARITY: {job.job_id} "
                         f"expected={len(outputs)} actual={len(job.produces)}")
    if spec.get("language") != "java":
        return {}
    path = spec.get("target_path")
    if not isinstance(path, str) or not path.endswith(".java"):
        raise ValueError("ARTIFACT_JAVA_SOURCE_PATH_MISSING: " + job.job_id)
    return {port: path for port, output in zip(job.produces, outputs, strict=True)
            if output["type"] == "code_fragment"}


def validate_java_dependency_sides(jobs):
    """Check path and code-fragment edges, including unpublished producers and host files."""
    by_path = defaultdict(set)
    source_ports = {}
    consumers = []
    for job in jobs:
        source = producer_java_source(job)
        if source is None:
            continue
        path, spec = source
        path = path.replace("\\", "/")
        side = spec.get("side") or ("CLIENT" if path.startswith("src/client/java/") else "COMMON")
        by_path[path].add(side)
        if spec:
            consumers.append((job, spec, side))
            source_ports.update(java_code_port_paths(job, spec))

    for job, spec, side in consumers:
        bindings = spec.get("bindings") or {}
        required = json.loads(bindings.get("required_content_source_paths_json", "[]"))
        if not isinstance(required, list) or any(not isinstance(path, str) for path in required):
            raise ValueError("SOURCE_RECOVERY_REQUIRED_PATHS_INVALID")
        paths = dict.fromkeys([*required, *(source_ports[p] for p in job.requires if p in source_ports)])
        for raw in paths:
            path = raw.replace("\\", "/")
            for producer_side in by_path.get(path, (None,)):
                assert_source_visible(side, path, consumer=job.job_id, producer_side=producer_side)
