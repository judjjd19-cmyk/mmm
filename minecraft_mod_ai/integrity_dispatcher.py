"""Enforce exact registered identities before execution and before checkpoint reuse."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from .implementation_identity import compute_content_hash
from .registered_leaf_binding import require_registered_leaf_binding


def _canonical_inputs_for_job(job, context):
    supplied = context.get("canonical_inputs", {}).get(job.job_id)
    if isinstance(supplied, dict):
        return supplied
    persisted = getattr(job, "deterministic_inputs", {}).get("_canonical_inputs")
    if isinstance(persisted, dict):
        return persisted
    return None


def canonical_contract(job, resolved, context, authority):
    binding = require_registered_leaf_binding(resolved, job.canonical_leaf)
    if binding.get("state") != "admitted":
        return None, None
    from .task_template_catalog import load_template
    manifest = load_template(job.canonical_leaf)
    inputs = _canonical_inputs_for_job(job, context)
    if not isinstance(inputs, dict):
        raise ValueError("RUNTIME_CANONICAL_INPUTS_REQUIRED")
    authority.types.validate_input(job.canonical_leaf + ":input", inputs)
    spec = inputs[next(p["name"] for p in manifest["inputs"] if p["type"] == "specification")]
    if spec["context_id"] != resolved.context_id:
        raise ValueError("RUNTIME_CANONICAL_CONTEXT_MISMATCH")
    return manifest, spec


def verify_candidate_content(job, resolved, context, spec, source=None):
    from .evidence_store import EvidenceStore
    from .integrity_evidence import _read_blob, contract_hash
    import json

    registered = require_registered_leaf_binding(resolved, job.canonical_leaf)
    if registered.get("state") != "admitted":
        # Candidate generation is how a registered/not-reviewed leaf earns execution
        # evidence. Requiring admitted evidence here creates an impossible cycle.
        return None
    impl = resolved.require_leaf_binding(job.canonical_leaf)["implementation"]
    record = json.loads(_read_blob(EvidenceStore(Path(context["evidence_store"])), impl["evidence_id"]))
    candidate = record.get("candidate")
    if not candidate or candidate["contract_sha256"] != contract_hash(spec):
        raise ValueError("RUNTIME_CANDIDATE_CONTRACT_MISMATCH")
    if candidate["target_path"] != spec["target_path"]:
        raise ValueError("RUNTIME_CANDIDATE_TARGET_MISMATCH")
    if source is not None and compute_content_hash(source.encode()) != candidate["output_sha256"]:
        # A prior admitted candidate proves the original output only. A
        # gameplay-driven correction is a NEW, still-unverified candidate.
        # It must be linked to an actual observed failed wait_for and will
        # undergo fresh source, JDT, Gradle and runtime verification.
        repair_by_owner = context.get("_runtime_repair_feedback_by_owner") or {}
        repair = (repair_by_owner.get(job.owner_module)
                  if isinstance(repair_by_owner, dict) else None)
        observation = (
            repair.get("runtime_observation")
            if isinstance(repair, dict) else None
        )
        if not isinstance(observation, dict):
            raise ValueError("RUNTIME_OUTPUT_NOT_EVIDENCED")
        before, after = observation.get("precondition"), observation.get("result")
        if (not isinstance(before, dict) or not isinstance(after, dict)
                or before.get("matched") is not False
                or after.get("matched") is not False
                or before.get("type") != after.get("type")
                or not isinstance(repair.get("acceptance_test"), str)
                or not repair["acceptance_test"]
                or observation.get("module_id") != job.owner_module
                or observation.get("acceptance_test") != repair["acceptance_test"]):
            raise ValueError("RUNTIME_REPAIR_CANDIDATE_PROVENANCE_INVALID")
        # The original source-hash admission is intentionally not inherited.
        # The new output has no runtime proof until the next observed test.
        return {
            "status": "UNVERIFIED_RUNTIME_REPAIR_CANDIDATE",
            "prior_candidate_sha256": candidate["output_sha256"],
            "new_source_sha256": compute_content_hash(source.encode()),
        }


def validate_canonical_output(job, source, *, resolved, context, authority, target_path, anchor):
    from .implementation_identity import compute_json_schema_hash
    from .integrity_validators import validate_semantic_contract, validate_java_syntax, validate_side
    manifest, spec = canonical_contract(job, resolved, context, authority)
    if manifest is None or spec is None:
        return []
    verify_candidate_content(job, resolved, context, spec, source)
    if target_path != spec["target_path"] or anchor != spec.get("anchor", ""):
        raise ValueError("CANONICAL_OUTPUT_TARGET_MISMATCH")
    receipts = [validate_semantic_contract(source, contract=spec, context_id=resolved.context_id, leaf_id=job.canonical_leaf)]
    if manifest.get("resource_contract"):
        from .canonical_resource_contract import prepare_resource_context, validate_resource_artifact

        resources = prepare_resource_context(
            manifest, spec, java_classpath=context.get("java_classpath", ()),
            project_root=context.get("project_root"),
        )
        receipts.append(validate_resource_artifact(manifest, spec, source, resources))
    elif spec['language'] == 'json':
        from .artifact_validators.json_resource import validate_json_resource

        receipts.append(validate_json_resource(source, resource_kind=job.canonical_leaf))
    if spec["language"] == "java":
        from .canonical_java_target_contract import assert_canonical_java_target

        assert_canonical_java_target(source, spec)
        java_version = str(resolved.to_dict()["target"]["java_version"])
        prefix, suffix = spec.get("java_prefix", ""), spec.get("java_suffix", "")
        receipts.append(validate_java_syntax(source, java_version=java_version,
            filename=spec.get("java_filename", Path(target_path).name), prefix=prefix, suffix=suffix))
        receipts.append(validate_side(prefix+source+suffix, leaf_id=job.canonical_leaf, side=spec["side"],
            classpath=context["java_classpath"], java_version=java_version, classpath_sides=context.get("classpath_sides")))
    output = {p["name"]: source if p["type"] == "code_fragment" else {
        "leaf_id": job.canonical_leaf, "context_id": resolved.context_id,
        "content_sha256": compute_content_hash(source.encode()), "contract_sha256": compute_json_schema_hash(spec)}
        for p in manifest["outputs"]}
    authority.types.validate_output(job.canonical_leaf + ":output", output)
    return receipts


def verify_job_binding(job, resolved, context):
    from .integrity_bootstrap import get_integrity_authority
    from .integrity_evidence import binding_expectations, verify_execution_evidence
    from .evidence_store import EvidenceStore
    authority = get_integrity_authority()
    authority.verify_live()
    leaf = job.canonical_leaf
    registered_binding = require_registered_leaf_binding(resolved, leaf)
    registered_impl = registered_binding["implementation"]
    evidence_required = registered_impl.get("executor_type") not in {
        "deterministic_renderer",
        "deterministic",
        "template",
    }
    binding = (
        resolved.require_leaf_binding(leaf)
        if evidence_required and registered_binding.get("state") == "admitted"
        else registered_binding
    )
    impl = binding["implementation"]
    actual = authority.implementations.get_implementation(impl["implementation_id"])
    # Execution freshness is leaf-scoped.  The authority object validates its own live
    # global provenance above, but that package-wide hash includes unrelated modules and
    # therefore must not invalidate a leaf whose implementation, validator and schemas
    # are unchanged.  Those exact leaf-owned identities remain fail-closed here.
    checks = {
        "implementation_sha256": actual.content_sha256,
        "validator_sha256": authority.implementations.get_validator(impl["validator_profile"]).source_hash,
        "input_schema_sha256": authority.types.get_schema_hash(leaf + ":input"),
        "output_schema_sha256": authority.types.get_schema_hash(leaf + ":output"),
    }
    drift = [key for key, value in checks.items() if impl.get(key) != value]
    if job.implementation_id != actual.implementation_id:
        drift.append("job_implementation_id")
    if drift:
        raise ValueError(
            "RUNTIME_INTEGRITY_BINDING_MISMATCH: "
            f"leaf={leaf} job={job.job_id} "
            f"binding_state={registered_binding.get('state')} "
            f"fields={','.join(drift)} "
            f"registered_impl={actual.implementation_id} "
            f"job_impl={job.implementation_id}"
        )
    from .registered_leaf_binding import registered_template_ids

    if job.template_id and job.template_id not in registered_template_ids(impl):
        raise ValueError("RUNTIME_TEMPLATE_BINDING_MISMATCH")
    registry = authority.implementations
    if not registry.verify_implementation_hash(actual.implementation_id, actual.content_sha256):
        raise ValueError("RUNTIME_EXECUTOR_CHANGED")
    if not registry.verify_validator_hash(impl["validator_profile"], impl["validator_sha256"]):
        raise ValueError("RUNTIME_VALIDATOR_CHANGED")
    if binding.get("state") != "admitted":
        return authority
    store_path = context.get("evidence_store")
    if not store_path:
        raise ValueError("RUNTIME_EVIDENCE_STORE_REQUIRED")
    expected = binding_expectations(leaf, impl, resolved.to_dict()["target"])
    record = verify_execution_evidence(EvidenceStore(Path(store_path)), impl["evidence_id"], expected=expected)
    actual_classpath = {str(Path(p).resolve()): compute_content_hash(Path(p).read_bytes())
                        for p in context.get("java_classpath", ())}
    if record["classpath"] != actual_classpath:
        raise ValueError("RUNTIME_CLASSPATH_EVIDENCE_MISMATCH")
    _, spec = canonical_contract(job, resolved, context, authority)
    verify_candidate_content(job, resolved, context, spec)
    return authority


def _generator_source_context(job, *, spec, context, port_registry, base_dir):
    if base_dir is None or spec.get("language") != "java":
        return ()
    from .request_runtime_records import generated_owner_source_context, verified_graph_java_source_paths

    required_paths = verified_graph_java_source_paths(
        job, context=context, port_registry=port_registry, project_root=base_dir,
    )
    # Shared completion declarations must exist before the original source
    # inventory is built. Publishing them later leaves repair/checkpoint
    # prerequisites without the hash and inspected API of the real producer.
    from .source_behavior_completion import materialize_completion_bridges
    import json
    bindings = spec.get("bindings", {})
    bridges = [*json.loads(bindings.get("source_completion_bridge_exports_json") or "[]"),
               *json.loads(bindings.get("source_completion_bridge_imports_json") or "[]")]
    if bridges:
        paths = materialize_completion_bridges(
            bridges, project_root=base_dir, package=bindings["package_name"])
        required_paths = tuple(dict.fromkeys((*required_paths, *paths)))
    return generated_owner_source_context(base_dir, spec, required_paths=required_paths)


def execute_generator_job(job, *, context, router, port_registry=None, base_dir=None):
    from .resolved_version_context import execution_context
    from .task_template_catalog import load_template
    from .integrity_validators import validate_java_syntax, validate_side
    from .artifact_materializer import materialize_job_output
    resolved = execution_context(context, job)
    if resolved is None:
        raise ValueError("GENERATOR_HOST_CONTEXT_REQUIRED")
    authority = verify_job_binding(job, resolved, context)
    inputs = _canonical_inputs_for_job(job, context)
    if not isinstance(inputs, dict):
        raise ValueError("GENERATOR_CANONICAL_INPUTS_REQUIRED")
    manifest = load_template(job.canonical_leaf)
    spec = inputs[next(p["name"] for p in manifest["inputs"] if p["type"] == "specification")]
    if spec["context_id"] != resolved.context_id:
        raise ValueError("GENERATOR_CONTEXT_MISMATCH")
    if base_dir is not None and spec.get("language") == "java":
        from .canonical_java_target_contract import assert_canonical_client_source_set

        assert_canonical_client_source_set(base_dir, spec)
    if job.produces and len(job.produces) != len(manifest["outputs"]):
        raise ValueError("GENERATOR_OUTPUT_PORT_ARITY")
    if port_registry is not None and any(port_registry.has(name) for name in job.produces):
        raise ValueError("GENERATOR_OUTPUT_PORT_CONFLICT")
    generator = authority.executors[job.implementation_id]
    from .java_source_snapshot import JavaSourceCapture
    source_capture = JavaSourceCapture()
    source_context = _generator_source_context(job, spec=spec, context=context,
        port_registry=port_registry, base_dir=base_dir)
    extra_context = {"source_context": source_context} if source_context else {}
    repair_scopes = context.get("_runtime_repair_feedback_by_owner") or {}
    repair_feedback = None
    if isinstance(repair_scopes, dict):
        repair_feedback = repair_scopes.get(job.owner_module)
        if repair_feedback is not None:
            if not isinstance(repair_feedback, dict):
                raise ValueError("GENERATOR_RUNTIME_REPAIR_FEEDBACK_INVALID")
            extra_context["runtime_repair_feedback"] = repair_feedback
    if manifest.get("resource_contract"):
        from .canonical_resource_contract import prepare_resource_context

        extra_context["resource_context"] = prepare_resource_context(
            manifest, spec, java_classpath=context.get("java_classpath", ()),
            project_root=base_dir,
        )
    if spec["language"] == "java":
        from .construction_classpath import java_job_requires_target_classpath
        if java_job_requires_target_classpath(spec):
            if base_dir is None or not context.get("java_classpath"):
                # Fail before spending hundreds of model calls on invented APIs.
                raise ValueError("CONSTRUCTION_TARGET_CLASSPATH_REQUIRED")
            from .construction_runtime import prepare_construction_context
            extra_context["construction_context"] = prepare_construction_context(
                spec, java_classpath=context["java_classpath"],
                project_root=base_dir, source_context=source_context,
                target_override=resolved.to_dict()["target"],
            )
            extra_context["construction_context"]["_java_source_capture"] = source_capture
            recovery = (context.get("_source_generation_recovery_by_job") or {}).get(job.job_id)
            if recovery is not None:
                extra_context["construction_context"]["source_generation_recovery"] = recovery
            timeout_recovery = context.get("_artifact_timeout_recovery")
            if timeout_recovery is not None:
                if (not isinstance(timeout_recovery, dict)
                        or timeout_recovery.get("job_id") != job.job_id
                        or timeout_recovery.get("owner_module") != job.owner_module
                        or timeout_recovery.get("target_path") != spec["target_path"]
                        or timeout_recovery.get("next_engine") != "host_members"
                        or not spec.get("bindings", {}).get("request_feature_entrypoint")):
                    raise ValueError("ARTIFACT_TIMEOUT_RECOVERY_SCOPE_INVALID")
                extra_context["construction_context"]["artifact_timeout_recovery"] = timeout_recovery
    recovered = context.get("_cross_graph_source_candidate")
    replayed = False
    output = None
    if recovered is not None:
        # Exact artifact input identity was checked under the target lock.
        # Never inherit the old validators, ports, or output receipts.
        try:
            from .integrity_validators import validate_semantic_contract
            from .implementation_identity import compute_json_schema_hash
            from .canonical_java_target_contract import assert_canonical_java_target
            import hashlib
            source = recovered["source"]
            if not spec.get("slots"):
                from .implementation_template_renderer import render_template
                if render_template({"render": spec["render_mold"]}, spec["bindings"]) != source:
                    raise ValueError("RECOVERY_HOST_RENDER_MISMATCH")
            if hashlib.sha256(source.encode("utf-8")).hexdigest() != recovered["sha256"]:
                raise ValueError("RECOVERY_CANDIDATE_HASH_MISMATCH")
            if spec["language"] != "java" or not context.get("java_classpath"):
                raise ValueError("RECOVERY_CURRENT_CLASSPATH_REQUIRED")
            validate_semantic_contract(source, contract=spec, context_id=resolved.context_id,
                                       leaf_id=job.canonical_leaf)
            assert_canonical_java_target(source, spec)
            verify_candidate_content(job, resolved, context, spec, source)
            target = resolved.to_dict()["target"]
            prefix, suffix = spec.get("java_prefix", ""), spec.get("java_suffix", "")
            validate_java_syntax(source, java_version=str(target["java_version"]),
                filename=spec.get("java_filename", Path(spec["target_path"]).name),
                prefix=prefix, suffix=suffix)
            captured = source_capture.source_context(prefix + source + suffix, project_root=base_dir,
                target_path=spec["target_path"], source_context=source_context, include_qualified_sources=not spec.get("slots"))
            validate_side(prefix + source + suffix, leaf_id=job.canonical_leaf,
                side=spec["side"], classpath=context["java_classpath"],
                java_version=str(target["java_version"]), classpath_sides=context.get("classpath_sides"),
                project_root=base_dir, source_context=captured)
            output = {port["name"]: source if port["type"] == "code_fragment" else {
                "leaf_id": job.canonical_leaf, "context_id": resolved.context_id,
                "content_sha256": compute_content_hash(source.encode()),
                "contract_sha256": compute_json_schema_hash(spec)}
                for port in manifest["outputs"]}
            authority.types.validate_output(job.canonical_leaf + ":output", output)
            replayed = True
        except Exception as exc:
            # Preserve cancellation and infrastructure failures. A rejected
            # candidate alone is not a reason to terminate independent work.
            from .model_concurrency import raise_if_model_execution_cancelled
            raise_if_model_execution_cancelled()
            print("CROSS_GRAPH_CANDIDATE_REJECTED:", job.job_id, type(exc).__name__,
                  str(exc)[:500], flush=True)
            output = None
            source_capture = JavaSourceCapture()
            if "construction_context" in extra_context:
                extra_context["construction_context"]["_java_source_capture"] = source_capture
    if output is None:
        output = generator(inputs, leaf_id=job.canonical_leaf, router=router, authority=authority, **extra_context)
    source = output[next(p["name"] for p in manifest["outputs"] if p["type"] == "code_fragment")]
    verify_candidate_content(job, resolved, context, spec, source)
    if base_dir is not None and spec["language"] == "java":
        source_context = source_capture.source_context(
            spec.get("java_prefix", "") + source + spec.get("java_suffix", ""),
            project_root=base_dir, target_path=spec["target_path"], source_context=source_context, include_qualified_sources=not spec.get("slots"),
        )
    validations = []
    if replayed:
        validations.append({"validator": "cross_graph_source_revalidation",
                            "status": "PASS", "source_sha256": recovered["sha256"],
                            "runtime_verified": False})
        print("CROSS_GRAPH_SOURCE_REUSED:", job.job_id, recovered["sha256"], flush=True)
    if repair_feedback is not None:
        from .runtime_gameplay_feedback import _digest as _runtime_evidence_digest
        validations.append({
            "validator": "observed_runtime_repair_origin",
            "status": "CONTEXT",
            "owner_module": job.owner_module,
            "observation_sha256": _runtime_evidence_digest(repair_feedback),
            "runtime_verified": False,
        })
    if manifest.get("resource_contract"):
        from .canonical_resource_contract import validate_resource_artifact

        validations.append(validate_resource_artifact(
            manifest, spec, source, extra_context["resource_context"],
        ))
    if source_context:
        validations.append({
            "validator": "materialized_prerequisite_source", "status": "CONTEXT",
            "sources": [{"path": row["path"], "sha256": row["sha256"]} for row in source_context],
        })
    if spec["language"] == "json" and not manifest.get("resource_contract"):
        from .artifact_validators.json_resource import validate_json_resource, validate_dimension_definition
        validations.append(validate_json_resource(source, resource_kind=job.canonical_leaf))
        if job.canonical_leaf == "minecraft/dimension/registry":
            validations.append(validate_dimension_definition(source, base_dir=base_dir))
    if spec["language"] == "java":
        from .canonical_java_target_contract import assert_canonical_java_target

        assert_canonical_java_target(source, spec)
        target = resolved.to_dict()["target"]
        java_version = str(target["java_version"])
        prefix, suffix = spec.get("java_prefix", ""), spec.get("java_suffix", "")
        validations.append(validate_java_syntax(source, java_version=java_version,
            filename=spec.get("java_filename", Path(spec["target_path"]).name), prefix=prefix, suffix=suffix))
        java_classpath = context.get("java_classpath")
        registered = require_registered_leaf_binding(resolved, job.canonical_leaf)
        if java_classpath:
            validations.append(validate_side(
                prefix + source + suffix,
                leaf_id=job.canonical_leaf,
                side=spec["side"],
                classpath=java_classpath,
                java_version=java_version,
                classpath_sides=context.get("classpath_sides"),
                project_root=base_dir, source_context=source_context,
            ))
        elif registered.get("state") == "admitted":
            raise ValueError("RUNTIME_JAVA_CLASSPATH_REQUIRED")
        else:
            # A registered/not-reviewed implementation is producing a candidate,
            # not claiming admission. Project Gradle/JDT verification after
            # materialization owns full symbol/side proof.
            validations.append({
                "validator": "client_side_only",
                "status": "DEFERRED",
                "reason": "candidate_project_classpath_not_materialized",
            })
    target_job = replace(job, target_path=spec["target_path"], anchor=spec.get("anchor", ""),
                         operation=spec["operation"], expected_sha256=spec.get("expected_sha256", "").removeprefix("sha256:"))
    materialization = None
    if base_dir is not None:
        replacement = context.get('_artifact_owned_replacement')
        if replacement is not None:
            from .artifact_job_checkpoint import _read_job_record, _read_path_hash
            prior = _read_job_record(Path(base_dir).resolve(), job.job_id, spec['target_path'])
            if (not isinstance(replacement, dict) or prior is None
                    or replacement.get('job_id') != job.job_id
                    or replacement.get('target_path') != spec['target_path']
                    or prior.get('target_path') != spec['target_path']
                    or prior.get('input_hash') != replacement.get('input_hash')
                    or prior.get('after_hash') != replacement.get('before_sha256')
                    or _read_path_hash(Path(base_dir).resolve(), spec['target_path']) != replacement.get('before_sha256')
                    or spec['operation'] not in {'CREATE_FILE', 'REPLACE_FILE'}):
                raise ValueError('ARTIFACT_OWNED_REPLACEMENT_INVALID')
            target_job = replace(target_job, operation='REPLACE_FILE',
                                 expected_sha256=replacement['before_sha256'])
        receipt = materialize_job_output(target_job, source, base_dir=base_dir)
        materialization = {"path": receipt.target_path, "status": receipt.status,
                           "operation": receipt.operation,
                           "before_sha256": receipt.before_sha256,
                           "after_sha256": receipt.after_sha256}
        if spec["language"] == "java":
            from .canonical_java_target_contract import retire_owned_legacy_client_candidate

            retired = retire_owned_legacy_client_candidate(base_dir, spec)
            if retired:
                materialization["retired_legacy_client_path"] = retired
    construction_coverage_path = None
    if materialization is not None and replayed and recovered.get("authorship"):
        from .construction_coverage import record_authored_source_calls
        status = recovered["authorship"]["status"]
        record_authored_source_calls(base_dir, spec["target_path"], source,
            source_kind="direct" if status.startswith("DIRECT_") else "typed")
    if materialization is not None and spec.get("bindings", {}).get("construction_behaviors_json"):
        from .construction_coverage import record_constructed_requirement
        construction_coverage_path = record_constructed_requirement(
            base_dir, spec, source,
            materialized_sha256=materialization["after_sha256"],
        )
    if materialization is not None and spec.get("bindings", {}).get("source_presentation_entrypoint"):
        from .construction_coverage import record_constructed_presentation
        record_constructed_presentation(base_dir, spec, source,
            materialized_sha256=materialization["after_sha256"])
    host_screen_mode = str(spec.get("bindings", {}).get("host_screen_capability") or "")
    if host_screen_mode:
        validations.append({
            "validator": "host_screen_capability_scope",
            "status": "PASS",
            "capability": host_screen_mode,
            "scope": "client_display_and_command_only",
            "server_menu_and_gameplay_actions": "NOT_PROVEN",
        })
        if materialization is not None:
            materialization["screen_open_command"] = (
                "/" + str(spec["bindings"]["host_screen_command"])
            )
    if job.produces:
        # Canonical output ports carry the actual validated output values.
        from .artifact_ports import TypedPort, PortKind
        if len(job.produces) != len(manifest["outputs"]):
            raise ValueError("GENERATOR_OUTPUT_PORT_ARITY")
        ports = {name: TypedPort(name, PortKind.GENERIC, p["type"], json.dumps(output[p["name"]], sort_keys=True), context_id=resolved.context_id)
                 for name, p in zip(job.produces, manifest["outputs"], strict=True)}
    else:
        ports = {}
    if port_registry is not None:
        for port in ports.values():
            port_registry.publish(port)
    job.rendered_output = source
    job.validation_receipts = validations
    job.status = "SUCCESS"
    return {"status": "PASS", "job_id": job.job_id, "context_id": resolved.context_id,
            "rendered_output": source, "canonical_output": output, "validations": validations,
            "materialization": materialization,
            "construction_coverage_path": construction_coverage_path,
            "ports_published": {k: v.to_dict() for k, v in ports.items()}}
