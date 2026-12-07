"""Deterministic executable artifact-template runtime."""
from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .artifact_job import ArtifactJob


def _bind_job_dependencies(
    job: ArtifactJob,
    values: dict[str, Any],
    port_registry: Any,
) -> None:
    dependencies = job.requires
    if not dependencies:
        return
    if port_registry is None:
        raise ValueError(
            "TEMPLATE_PORT_REGISTRY_REQUIRED: job declares dependencies but no port registry was supplied"
        )
    required_types = {port["name"]: port for port in job.required_ports}
    aliases = [dependency.rsplit(".", 1)[-1] for dependency in dependencies]
    values["dependency_ports"] = dict(values.get("dependency_ports", {}))
    for dep_name in dependencies:
        port = port_registry.get(dep_name)
        if port is None:
            raise ValueError(
                f"TEMPLATE_JOB_DEPENDENCY_MISSING: required scoped port {dep_name!r} is unavailable"
            )
        expected = required_types.get(dep_name)
        if expected is not None:
            port_registry.resolve(
                dep_name,
                expected["kind"],
                expected["target_type"],
            )
        alias = dep_name.rsplit(".", 1)[-1]
        values["dependency_ports"][dep_name] = port.value
        if aliases.count(alias) > 1:
            continue
        existing = values.get(alias)
        if existing is not None and str(existing) != port.value:
            raise ValueError(
                f"TEMPLATE_JOB_DEPENDENCY_CONFLICT: {dep_name!r} resolves to {port.value!r} "
                f"but input {alias!r} already has {existing!r}"
            )
        values[alias] = port.value


def _validate_loot_target_ports(job: ArtifactJob, values: Mapping[str, Any], port_registry: Any) -> None:
    """A persisted or repaired job must not inject a drop without its actual item port."""
    from .implementation_template_renderer import loot_items_for_render

    items = loot_items_for_render(values)
    for item in items:
        name = f"{item}.registry_id"
        if name not in job.requires or port_registry is None:
            raise ValueError(f"TEMPLATE_LOOT_ITEM_DEPENDENCY_REQUIRED: {name}")
        port = port_registry.resolve(name, "REGISTRY_ID", "Item")
        if port.value != f"{values['mod_id']}:{item}":
            raise ValueError(f"TEMPLATE_LOOT_ITEM_ID_MISMATCH: {name} -> {port.value}")


def _logical_port(
    logical_name: Mapping[str, Any],
    published_name: str,
    values: dict[str, Any],
    template_id: str,
):
    from .artifact_ports import PortKind, TypedPort
    from .implementation_template_renderer import render_template

    if not isinstance(logical_name, Mapping):
        raise ValueError(
            f"TEMPLATE_PORT_DECLARATION: {template_id!r} must declare port kind, target and value"
        )
    for key in ("name", "kind", "target_type", "value"):
        if not isinstance(logical_name.get(key), str) or not logical_name[key].strip():
            raise ValueError(f"TEMPLATE_PORT_DECLARATION: {template_id!r} missing {key}")
    kind = PortKind(logical_name["kind"])
    raw_value = logical_name["value"]
    rendered = (
        render_template({"render": raw_value}, values)
        if "{{" in raw_value else raw_value
    )
    return TypedPort(published_name, kind, logical_name["target_type"], rendered)


def template_approval_inputs(job, template, context):
    """Select contextual values declared as inputs to this deterministic template."""
    from .template_contract_validation import placeholders

    names = set(template.get("requires") or ()) | set(template.get("inputs") or ())
    names.update(slot.get("id") or slot.get("slot_id") for slot in template.get("ai_slots", ())
                 if isinstance(slot, dict))
    for field in ("render", "target", "produces"):
        names.update(placeholders(template.get(field)))
    return {name: context[name] for name in names if name in context and name not in job.deterministic_inputs}


def execute_artifact_template(
    job: ArtifactJob,
    context: dict[str, Any] | None = None,
    *,
    router: Any = None,
    port_registry: Any = None,
    base_dir: Path | str | None = None,
) -> dict[str, Any]:
    from .implementation_identity import ExecutorType

    context = dict(context or {})
    if job.executor_type is ExecutorType.PYTHON_GENERATOR:
        from .integrity_dispatcher import execute_generator_job

        return execute_generator_job(job, context=context, router=router,
                                     port_registry=port_registry, base_dir=base_dir)

    receipt = prepare_artifact_template(job, context=context, port_registry=port_registry)
    effective_base_dir = base_dir or context.get("project_root") or context.get("base_dir")
    if effective_base_dir:
        from dataclasses import replace
        from .artifact_materializer import materialize_job_output
        from .task_template_catalog import load_template

        target_file = receipt["target_file"]
        anchor = receipt["anchor"]
        target_spec = load_template(job.template_id).get("target") or {}
        if job.target_path != target_file or job.anchor != anchor:
            raise ValueError(
                "TEMPLATE_JOB_TARGET_DRIFT: re-expand the job against the current template"
            )
        materialize_job = replace(job, target_path=target_file, anchor=anchor,
                                  operation=target_spec.get("operation", job.operation))
        mat_receipt = materialize_job_output(materialize_job, receipt["rendered_output"],
                                             base_dir=effective_base_dir)
        receipt["materialization"] = {
            "status": mat_receipt.status,
            "path": mat_receipt.target_path,
            "target_path": mat_receipt.target_path,
            "operation": mat_receipt.operation,
            "before_sha256": mat_receipt.before_sha256,
            "after_sha256": mat_receipt.after_sha256,
            "details": mat_receipt.details,
        }
        if not Path(mat_receipt.target_path).exists():
            raise ValueError(f"TEMPLATE_POST_WRITE_FAILED: Target file {mat_receipt.target_path} was not written")

    if port_registry is not None:
        from .artifact_ports import TypedPort

        for port in receipt["ports_published"].values():
            port_registry.publish(TypedPort.from_dict(port))
    job.status = "SUCCESS"
    job.rendered_output = receipt["rendered_output"]
    job.validation_receipts = receipt["validations"]
    return receipt


def prepare_artifact_template(job: ArtifactJob, *, context, port_registry, authority=None) -> dict[str, Any]:
    """Render and validate a template without writing its target or publishing ports."""
    from .artifact_validators import (
        validate_java_fragment,
        validate_json_resource,
        validate_registry_identifier,
    )
    from .implementation_template_renderer import render_template
    from .task_template_catalog import load_template

    template_id = job.template_id
    if not template_id:
        raise ValueError("TEMPLATE_JOB_ID: artifact job has no template_id")
    template = load_template(template_id)
    if "render" not in template:
        raise ValueError(
            f"TEMPLATE_NOT_EXECUTABLE: {template_id!r} has no deterministic render mold"
        )

    context_map = dict(context or {})
    from .resolved_version_context import execution_context
    from .version_template_context import (
        resolved_template_values,
        validate_resolved_template_overrides,
    )

    resolved = execution_context(context_map, job)
    from .integrity_dispatcher import verify_job_binding

    resolved.admit_template(template)
    if port_registry is not None:
        port_registry.bind_context(resolved.context_id)
    det_inputs = dict(job.deterministic_inputs)
    validate_resolved_template_overrides(resolved, context_map, det_inputs)
    values: dict[str, Any] = resolved_template_values(
        {
            **template_approval_inputs(job, template, context_map),
            **det_inputs,
            "resolved_version_context": resolved,
        }
    )
    if authority is None:
        authority = verify_job_binding(job, resolved, context_map)
    from .integrity_dispatcher import canonical_contract

    canonical_contract(job, resolved, context_map, authority)

    from .artifact_target_contract import validate_artifact_target

    validate_artifact_target(template, values.get("minecraft_version", ""))
    _bind_job_dependencies(job, values, port_registry)
    if template_id in {"fabric/loot/block_drop", "fabric/loot/entity_drop"}:
        _validate_loot_target_ports(job, values, port_registry)
    for required in tuple(template.get("requires", ()) or ()):
        if required not in values:
            raise ValueError(
                f"TEMPLATE_MISSING_REQUIREMENT: required input {required!r} "
                f"is missing for {template_id!r}"
            )

    for slot in tuple(template.get("ai_slots", ()) or ()):
        if not isinstance(slot, dict):
            raise ValueError(
                f"TEMPLATE_AI_SLOT_INVALID: {template_id!r} has a non-object slot"
            )
        slot_id = slot.get("id") or slot.get("slot_id")
        if not slot_id:
            raise ValueError(
                f"TEMPLATE_AI_SLOT_ID: {template_id!r} has an unnamed slot"
            )
        if slot_id not in values:
            raise ValueError(
                f"TEMPLATE_AI_SLOT_UNRESOLVED: {template_id!r} requires value for {slot_id!r}"
            )

    rendered_output = render_template(template, values)
    if template_id == "fabric/block/register_basic" and "bound_block_factory" in det_inputs:
        from .block_entity_owner_binding import lower_bound_block_factory
        rendered_output = lower_bound_block_factory(rendered_output, values["java_constant"],
                                                   det_inputs["bound_block_factory"])
    if template_id == "fabric/block/register_basic" and "authored_block_strength" in det_inputs:
        from .block_strength_lowering import lower_block_strength

        strength = det_inputs["authored_block_strength"]
        if (
            not isinstance(strength, (tuple, list))
            or len(strength) != 2
            or any(isinstance(x, bool) or not isinstance(x, (float, int)) for x in strength)
        ):
            raise ValueError("BLOCK_PROPERTIES_TYPED_INPUT_INVALID")
        rendered_output = lower_block_strength(
            rendered_output,
            str(values["registry_path"]),
            (float(strength[0]), float(strength[1])),
        )
    target_spec = template.get("target") or {}
    target_file = job.target_path
    anchor = job.anchor
    if isinstance(target_spec, dict):
        if target_spec.get("file"):
            target_file = render_template({"render": target_spec["file"]}, values)
        if target_spec.get("anchor"):
            anchor = render_template({"render": target_spec["anchor"]}, values)

    validation_receipts = []
    from .integrity_dispatcher import validate_canonical_output

    validation_receipts.extend(
        validate_canonical_output(
            job,
            rendered_output,
            resolved=resolved,
            context=context_map,
            authority=authority,
            target_path=target_file,
            anchor=anchor,
        )
    )
    validation_receipts.append(
        resolved.validate_artifact(template, rendered_output)
    )
    supported_validators = {
        "java_parse",
        "registry_identifier_unique",
        "registry_identifier",
        "json_parse",
        "json_schema",
        "resource_references",
        "semantic_contract",
        "mod_integration_test",
        "client_side_only",
    }
    declared_validators = tuple(template.get("validators", ()) or ())
    unknown = [name for name in declared_validators if name not in supported_validators]
    if unknown:
        raise ValueError(
            f"TEMPLATE_VALIDATOR_UNKNOWN: {template_id!r} declares unsupported validators {unknown}"
        )
    validation_values = {**context_map, **values}
    for validator_name in declared_validators:
        if validator_name == "java_parse":
            validation_receipts.append(
                validate_java_fragment(rendered_output, anchor=anchor)
            )
        elif validator_name in {"registry_identifier_unique", "registry_identifier"}:
            validation_receipts.append(
                validate_registry_identifier(
                    f"{validation_values.get('mod_id', '')}:{validation_values.get('registry_path', '')}"
                )
            )
        elif validator_name == "resource_references":
            from .artifact_validators.resource_links import validate_resource_links

            validation_receipts.append(
                validate_resource_links(rendered_output, validation_values, port_registry)
            )
        elif validator_name == "json_parse":
            validation_receipts.append(validate_json_resource(rendered_output))
        elif validator_name == "json_schema":
            from .integrity_validators import validate_json_schema

            schema = template.get("output_schema") or validation_values.get("output_schema")
            if schema is None:
                schema = resolved.require_fact("schemas", template_id)
            if schema is None:
                raise ValueError("JSON_SCHEMA_REQUIRED")
            validation_receipts.append(
                validate_json_schema(json.loads(rendered_output), schema)
            )
        elif validator_name == "semantic_contract":
            from .integrity_validators import validate_semantic_contract

            validation_receipts.append(
                validate_semantic_contract(
                    rendered_output,
                    contract=validation_values["semantic_contract"],
                    context_id=resolved.context_id,
                    leaf_id=job.canonical_leaf,
                )
            )
        elif validator_name == "client_side_only":
            from .integrity_validators import validate_side

            validation_receipts.append(
                validate_side(
                    rendered_output,
                    leaf_id=job.canonical_leaf,
                    side=validation_values["side"],
                    classpath=validation_values["java_classpath"],
                    java_version=str(validation_values["java_version"]),
                )
            )
        elif validator_name == "mod_integration_test":
            from .evidence_store import EvidenceStore
            from .integrity_validators import validate_mod_integration

            validation_receipts.append(
                validate_mod_integration(
                    store=EvidenceStore(Path(validation_values["evidence_store"])),
                    evidence_id=validation_values["evidence_id"],
                    expected=validation_values["evidence_expected"],
                )
            )

    canonical_leaf = job.canonical_leaf
    impl_id = job.implementation_id
    exec_type = job.executor_type.value
    if canonical_leaf or impl_id or exec_type:
        for receipt in validation_receipts:
            if isinstance(receipt, dict):
                if canonical_leaf and "canonical_leaf" not in receipt:
                    receipt["canonical_leaf"] = canonical_leaf
                if impl_id and "implementation_id" not in receipt:
                    receipt["implementation_id"] = impl_id
                if exec_type and "executor_type" not in receipt:
                    receipt["executor_type"] = exec_type

    logical_outputs = tuple(template.get("produces", ()) or ())
    scoped_outputs = job.produces
    if scoped_outputs and len(scoped_outputs) != len(logical_outputs):
        raise ValueError(
            f"TEMPLATE_PORT_ARITY: job {job.job_id!r} declares "
            f"{len(scoped_outputs)} scoped outputs for {len(logical_outputs)} template outputs"
        )
    published_names = scoped_outputs or tuple(
        port["name"] if isinstance(port, Mapping) else port
        for port in logical_outputs
    )

    ports_published: dict[str, Any] = {}
    for logical_name, published_name in zip(
        logical_outputs,
        published_names,
        strict=True,
    ):
        port_obj = _logical_port(logical_name, published_name, values, template_id)
        from dataclasses import replace

        port_obj = replace(port_obj, context_id=resolved.context_id)
        if published_name in ports_published:
            raise ValueError(f"TEMPLATE_PORT_DUPLICATE: {published_name}")
        if port_registry is not None:
            existing_port = port_registry.get(published_name)
            if existing_port is not None and existing_port != port_obj:
                raise ValueError(f"TEMPLATE_PORT_CONFLICT: {published_name}")
        ports_published[published_name] = port_obj

    return {
        "status": "PASS",
        "job_id": job.job_id,
        "template_id": template_id,
        "target_file": target_file,
        "context_id": resolved.context_id,
        "anchor": anchor,
        "rendered_output": rendered_output,
        "validations": validation_receipts,
        "materialization": None,
        "ports_published": {
            name: port.to_dict() for name, port in ports_published.items()
        },
    }


__all__ = [
    "_bind_job_dependencies",
    "_logical_port",
    "execute_artifact_template",
]
