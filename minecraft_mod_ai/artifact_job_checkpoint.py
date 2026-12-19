"""Per-job receipts bound to templates, inputs, dependencies and current file hashes."""

import json
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .artifact_ports import TypedPort
from .model_concurrency import (
    model_execution_publication,
    raise_if_model_execution_cancelled,
)
from .task_template_catalog import load_template

_LOCK = RLock()
_JOB_LOCKS = {}
_TARGET_LOCKS = {}
_INPUT_SCHEMA = 'mmm/artifact-job-input-v2'


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()



def _record_path(root, namespace, key):
    filename = sha256(str(key).encode("utf-8")).hexdigest() + ".json"
    path = root / ".mmm/artifact_jobs" / namespace / filename
    # No model-controlled symlink may redirect durable evidence storage away
    # from the project, even when the generated artifact path is safe.
    if any(node.is_symlink() for node in (path, *path.parents)
           if node != root and node.is_relative_to(root)):
        raise ValueError("ARTIFACT_CHECKPOINT_PATH_SYMLINK")
    return path


def _read_record(root, namespace, key):
    path = _record_path(root, namespace, key)
    if not path.exists():
        return None
    envelope = json.loads(path.read_text(encoding="utf-8"))
    payload = {"key": envelope.get("key"), "value": envelope.get("value")}
    if payload["key"] != key or envelope.get("sha256") != digest(payload):
        raise ValueError("ARTIFACT_CHECKPOINT_CORRUPT")
    return payload["value"]


def _write_record(root, namespace, key, value):
    path = _record_path(root, namespace, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"key": key, "value": value}
    envelope = {**payload, "sha256": digest(payload)}
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_text(
            json.dumps(envelope, sort_keys=True, default=str),
            encoding="utf-8",
        )
        with model_execution_publication():
            temp.replace(path)
    finally:
        if temp.exists():
            temp.unlink()


def _read_job_record(root, job_id, target_relative=None):
    indexed = _read_record(root, "jobs", job_id)
    relative = target_relative or (indexed or {}).get('target_path')
    if relative:
        path_record = _read_record(root, 'paths', relative)
        if isinstance(path_record, dict) and path_record.get('job_id') == job_id:
            checkpoint = path_record.get('job_checkpoint')
            if (not isinstance(checkpoint, dict) or checkpoint.get('target_path') != relative
                    or checkpoint.get('after_hash') != path_record.get('sha256')):
                raise ValueError('ARTIFACT_CHECKPOINT_CORRUPT')
            return checkpoint
    return indexed


def _read_path_hash(root, relative):
    value = _read_record(root, "paths", relative)
    return value.get('sha256') if isinstance(value, dict) else value


def _locks_for(root, job_id, relative):
    project_key = str(root)
    job_key = (project_key, str(job_id))
    target_key = (project_key, relative)
    with _LOCK:
        job_lock = _JOB_LOCKS.setdefault(job_key, RLock())
        target_lock = _TARGET_LOCKS.setdefault(target_key, RLock())
    return job_lock, target_lock


def _current_sha256(target):
    return sha256(target.read_bytes()).hexdigest() if target.is_file() else None


@lru_cache(maxsize=256)
def _classpath_file_hash(path, _stat):
    hasher = sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            hasher.update(block)
    return hasher.hexdigest()


def _binary_hash(path):
    stat = path.stat()
    return _classpath_file_hash(path, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))


def _generator_target_inputs(template, spec, context):
    if spec['language'] != 'java' and not template.get('resource_contract'):
        return {}
    sides = (context.get('classpath_sides') or {}) if spec['language'] == 'java' else {}
    entries = []
    for raw in context.get('java_classpath', ()):
        path = Path(raw)
        if path.is_dir():
            content = [(p.relative_to(path).as_posix(), _binary_hash(p))
                       for p in sorted(path.rglob('*.class'))]
        else:
            content = _binary_hash(path) if path.is_file() else None
        entries.append((str(path), content, sides.get(str(path), 'COMMON')))
    return {'classpath': entries}


def _legacy_approved_inputs(job, definition, template, template_inputs, context, *, is_generator):
    """Recover the legacy hash only from reproducible execution contexts."""
    legacy = {k: v for k, v in context.items() if k != '_verified_prerequisite_source_hashes'}
    contexts = [legacy]
    if '_artifact_java_source_ports' in legacy:
        ports = legacy['_artifact_java_source_ports']
        contexts.append({**legacy, '_artifact_java_source_ports': {
            name: ports[name] for name in job.requires if name in ports
        }})
    if not is_generator:
        # Previously a pure template shard did not have the classpath supplied
        # to its later mixed-shard replay. Any live validations still run below.
        runtime_keys = {'java_classpath', 'classpath_sides'} - template_inputs.keys()
        contexts.extend([{k: v for k, v in item.items() if k not in runtime_keys}
                         for item in contexts])
    return {digest({'job': definition, 'template': template, 'context': item}): item for item in contexts}


def _captured_source_hashes(receipt):
    return {
        row['path']: row['sha256']
        for validation in receipt['validations']
        if validation.get('validator') == 'materialized_prerequisite_source'
        for row in validation['sources']
    }


def _input_record(approved_binding, dependencies, source_hashes, target_inputs):
    inputs = {
        'approved_input_hash': approved_binding,
        'dependency_hashes': dependencies,
        'materialized_source_hashes': source_hashes,
    }
    return {
        **inputs,
        'input_schema': _INPUT_SCHEMA,
        'input_hash': digest({**inputs, 'target_inputs': target_inputs}),
    }


def _reused_java_source_context(source, spec, root, source_hashes):
    base = tuple(
        {'path': path, 'sha256': value, 'authority': 'materialized_prerequisite_source'}
        for path, value in source_hashes.items() if value is not None
    )
    if spec.get('slots'):
        return base
    from .java_source_snapshot import materialized_java_source_context
    return materialized_java_source_context(
        source, project_root=root, target_path=spec['target_path'],
        source_context=base, include_qualified_sources=True,
    )


def _validate_reused_java(receipt, job, spec, resolved, context, root, source_hashes):
    from .integrity_validators import validate_side

    classpath = context.get('java_classpath')
    if not classpath:
        return receipt
    source = spec.get('java_prefix', '') + receipt['rendered_output'] + spec.get('java_suffix', '')
    validation = validate_side(
        source, leaf_id=job.canonical_leaf, side=spec['side'], classpath=classpath,
        java_version=str(resolved.java), classpath_sides=context.get('classpath_sides'),
        project_root=root, source_context=_reused_java_source_context(source, spec, root, source_hashes),
    )
    return {**receipt, 'validations': [
        row for row in receipt['validations'] if row.get('validator') != 'client_side_only'
    ] + [validation]}


def _update_reused_record(root, job_id, relative, checkpoint):
    """Upgrade an input binding without replacing another job's target history."""
    record = _read_record(root, 'paths', relative)
    if isinstance(record, dict) and record.get('job_id') == job_id:
        _write_record(root, 'paths', relative, {**record, 'job_checkpoint': checkpoint})
    _write_record(root, 'jobs', job_id, checkpoint)


def _verify_retained_contribution(root, relative, current, checkpoint, operation):
    """Require this job's contribution to survive later writers of a shared path."""
    receipt = checkpoint['receipt']
    materialization = receipt.get('materialization') or {}
    path = materialization.get('path')
    if (checkpoint.get('target_path') != relative
            or materialization.get('after_sha256') != checkpoint.get('after_hash')
            or not isinstance(path, str) or root / path != root / relative):
        raise ValueError(f'ARTIFACT_CHECKPOINT_TARGET_DRIFT: {relative}')
    if current == checkpoint['after_hash']:
        return
    if materialization.get('operation') == 'java_patch':
        from .artifact_java_materialization import read_java_patch_history, verify_java_patch_chain

        history = read_java_patch_history(root, relative, current)
        if verify_java_patch_chain([materialization, *history], current):
            return
    elif materialization.get('operation') == 'json_merge' or operation == 'JSON_ARRAY_MERGE':
        from .artifact_materializer import MaterializeError, _deep_merge_dicts

        try:
            actual = json.loads((root / relative).read_text(encoding='utf-8'))
            part = json.loads(receipt['rendered_output'])
            if isinstance(actual, dict) and isinstance(part, dict) and _deep_merge_dicts(actual, part) == actual:
                return
            if isinstance(actual, list) and isinstance(part, list) and all(value in actual for value in part):
                return
        except (MaterializeError, ValueError):
            pass
    raise ValueError(f'ARTIFACT_CHECKPOINT_TARGET_DRIFT: {relative}')


def _restore_checkpoint(job, receipt, registry, validate_output=None):
    """Revalidate a reused output before exposing it to dependent work.

    A replayed checkpoint can predate stronger validators. Its old success
    receipt is not authority to bypass the current graph contract.
    """
    restored = deepcopy(receipt)
    if not isinstance(restored, dict) or restored.get("status") != "PASS":
        raise ValueError("ARTIFACT_REUSED_RECEIPT_NOT_PASS")
    published_new = []
    try:
        for raw in restored["ports_published"].values():
            port = TypedPort.from_dict(raw)
            if registry.get(port.name) is None:
                published_new.append(port)
            registry.publish(port)
        if validate_output is not None:
            validate_output(restored)
    except BaseException:
        job.status = "FAILED"
        for port in reversed(published_new):
            registry._retract_uncommitted(port.name, port)
        raise
    restored["reuse"] = "VERIFIED_CHECKPOINT"
    job.status = "SUCCESS"
    job.rendered_output = restored["rendered_output"]
    job.validation_receipts = restored["validations"]
    return restored


from contextlib import ExitStack, contextmanager


def _sidecar_publications(root, spec):
    """Files a generator can publish or delete before its target is committed.

    Coverage and authorship sidecars are emitted from inside Java generation;
    legacy client-source retirement removes an existing source. They must
    participate in the SAME rollback decision as the output and its ports.
    """
    from .construction_coverage import _authored_source_path, _coverage_path

    bindings = spec.get("bindings") or {}
    paths = []
    if bindings.get("construction_behaviors_json"):
        requirement = str(bindings.get("parent_requirement_id") or "")
        for owner in json.loads(bindings.get("source_group_requirements_json") or "[]") or [requirement]:
            if owner:
                paths.append(_coverage_path(root, owner))
    if spec.get("language") == "java":
        path = str(spec.get("target_path") or "").replace("\\", "/")
        paths.append(_authored_source_path(root, path))
        from .construction_coverage import _safe_source_evidence_path
        from .source_storage_evidence import storage_evidence_path
        from .source_sync_callback import _sync_evidence_path
        from .typed_repair_context import _location as typed_repair_evidence_path
        paths.extend((storage_evidence_path(root, path),
                      _safe_source_evidence_path(root, "construction_runtime_reuse", path),
                      _sync_evidence_path(root, path),
                      typed_repair_evidence_path(root, path)))
        if (str(spec.get("side") or "").upper() == "CLIENT"
                and path.startswith("src/client/java/")
                and "/client/generated/" in path):
            paths.append(root / path.replace(
                "src/client/java/", "src/main/java/", 1))
    return tuple(dict.fromkeys(paths))


@contextmanager
def _locked_artifact_targets(root, job_id, relative, sidecars=()):
    """Serialize writers across ALL owned paths, including shared evidence.

    Two jobs can own disjoint Java files while publishing the same requirement
    sidecar. Locking only the Java targets permits a late rollback to erase
    another job's committed proof. Acquire path locks in sorted lexical order
    to avoid lock inversion between independent parallel jobs.
    """
    job_lock, _target_lock = _locks_for(root, job_id, relative)
    owned = {relative}
    # Alternate resource roots are one logical packaged owner. Hold both
    # checkpoint locks for the complete transaction, including validation
    # and rollback, not only for the final filesystem publication.
    for origin, other in (("src/main/resources/", "src/main/generated/"),
                          ("src/main/generated/", "src/main/resources/")):
        if relative.startswith(origin):
            owned.add(other + relative[len(origin):])
            break
    for path in sidecars:
        if not path.is_relative_to(root):
            raise ValueError("ARTIFACT_TRANSACTION_SIDECAR_ESCAPE")
        owned.add(path.relative_to(root).as_posix())
    with job_lock, ExitStack() as locks:
        for name in sorted(owned):
            locks.enter_context(_locks_for(root, job_id, name)[1])
        yield


@contextmanager
def _file_publication_transaction(paths):
    """Restore source and evidence bytes together on an uncommitted exit."""
    tracked = tuple(dict.fromkeys(paths))
    originals = {}
    for path in tracked:
        if path.is_symlink():
            raise ValueError("ARTIFACT_TRANSACTION_SYMLINK: " + str(path))
        originals[path] = (
            (path.read_bytes(), path.stat().st_mode & 0o777)
            if path.is_file() else None
        )
    committed = False

    def mark_committed():
        nonlocal committed
        committed = True

    try:
        yield mark_committed
    finally:
        if not committed:
            for path in reversed(tracked):
                original = originals[path]
                if original is None:
                    if path.is_symlink() or path.is_file():
                        path.unlink()
                    elif path.exists():
                        raise ValueError(
                            "ARTIFACT_ROLLBACK_UNEXPECTED_DIRECTORY: " + str(path))
                    continue
                data, mode = original
                if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                    temporary = path.with_name(f".{path.name}.{uuid4().hex}.rollback")
                    try:
                        temporary.parent.mkdir(parents=True, exist_ok=True)
                        temporary.write_bytes(data)
                        temporary.chmod(mode)
                        temporary.replace(path)
                    finally:
                        temporary.unlink(missing_ok=True)


@contextmanager
def _rollback_uncommitted_artifact(target, job, registry, baseline_ports, sidecars=()):
    """Restore candidate outputs and retract uncommitted typed ports."""
    committed = False
    with _file_publication_transaction((target, *sidecars)) as commit_files:
        def mark_committed():
            nonlocal committed
            commit_files()
            committed = True

        try:
            yield mark_committed
        except BaseException:
            job.status = "FAILED"
            if not committed:
                for name in job.produces:
                    if baseline_ports.get(name) is None:
                        candidate = registry.get(name)
                        if candidate is not None:
                            registry._retract_uncommitted(name, candidate)
            raise


def _can_refresh_generator_validation(*, is_generator, repair_feedback, source_recovery,
                                      target_changed, sources_match, dependencies_match,
                                      compatible_input, language, java_classpath):
    """A validation-only refresh may not consume an explicit regeneration intent.

    A changed runtime observation or source-production recovery changes the
    authoring input, even if the consumed files and target classpath are equal.
    """
    return bool(
        is_generator and repair_feedback is None and source_recovery is None
        and target_changed and sources_match and dependencies_match
        and compatible_input and (language != "java" or java_classpath)
    )


def execute_checkpointed_job(job, *, context, router, registry, base_dir, execute, validate_output=None):
    raise_if_model_execution_cancelled()
    from .artifact_template_runner import prepare_artifact_template, template_approval_inputs
    from .integrity_dispatcher import _canonical_inputs_for_job, verify_job_binding
    from .resolved_version_context import execution_context

    context = dict(context or {})
    resolved = execution_context(context, job)
    authority = None
    if resolved is not None:
        authority = verify_job_binding(job, resolved, context)
        registry.bind_context(resolved.context_id)
    from .implementation_identity import ExecutorType
    is_generator = job.executor_type == ExecutorType.PYTHON_GENERATOR
    implementation_fingerprint = None
    if is_generator:
        from .construction_implementation import construction_implementation_fingerprint
        implementation_fingerprint = construction_implementation_fingerprint()
    if base_dir is None:
        return execute(job, context=context, router=router, port_registry=registry, base_dir=base_dir)
    root = Path(base_dir).resolve()
    inputs = None
    if is_generator:
        inputs = _canonical_inputs_for_job(job, context)
    elif resolved is not None:
        from .registered_leaf_binding import require_registered_leaf_binding

        if require_registered_leaf_binding(resolved, job.canonical_leaf).get('state') == 'admitted':
            inputs = _canonical_inputs_for_job(job, context)
    template = load_template(job.canonical_leaf if is_generator else job.template_id)
    if is_generator:
        if not isinstance(inputs, dict):
            raise ValueError("GENERATOR_CANONICAL_INPUTS_REQUIRED")
        spec_port = next(p["name"] for p in template["inputs"] if p["type"] == "specification")
        spec = inputs[spec_port]
        target_relative = spec['target_path']
    else:
        target_relative = job.target_path
    # Path materialization and checkpoint ownership must use the same
    # lexical target identity. Resolving a symlink before checking it can
    # allow a model-created alias to overwrite an unrelated source file.
    raw_target = Path(target_relative)
    if not raw_target.is_absolute():
        raw_target = root / raw_target
    target = raw_target.resolve()
    if not target.is_relative_to(root):
        raise ValueError("ARTIFACT_TARGET_ESCAPE")
    if raw_target.is_symlink() or any(
            parent.is_symlink()
            for parent in raw_target.parents
            if parent != root and parent.is_relative_to(root)):
        raise ValueError("ARTIFACT_TARGET_SYMLINK")
    relative = target.relative_to(root).as_posix()
    definition = job.to_dict()
    for name in ("status", "validation_receipts", "rendered_output"):
        definition.pop(name, None)
    dependencies = {}
    for name in job.requires:
        port = registry.get(name)
        if port is None:
            raise ValueError(
                f"ARTIFACT_REQUIRED_PORT_MISSING: {job.job_id!r} requires {name!r}"
            )
        dependencies[name] = digest(port.to_dict())
    template_inputs = {} if is_generator else template_approval_inputs(job, template, context)
    approved_binding = digest({
        'job': definition,
        'template': template,
        'canonical_inputs': inputs,
        'template_inputs': template_inputs,
    })
    target_inputs = _generator_target_inputs(template, spec, context) if is_generator else {}
    repair_scopes = context.get("_runtime_repair_feedback_by_owner") or {}
    repair_feedback = (
        repair_scopes.get(job.owner_module)
        if is_generator and isinstance(repair_scopes, dict) else None
    )
    if repair_feedback is not None:
        if not isinstance(repair_feedback, dict):
            raise ValueError("ARTIFACT_RUNTIME_REPAIR_FEEDBACK_INVALID")
        # Execution feedback changes the live generator input, not the approved
        # artifact contract. The hash must force a new model candidate rather
        # than treating a runtime failure as a classpath-only refresh.
        target_inputs = {
            **target_inputs,
            "runtime_repair_feedback_sha256": digest(repair_feedback),
        }
    recovery_scopes = context.get("_source_generation_recovery_by_job") or {}
    source_recovery = recovery_scopes.get(job.job_id) if is_generator else None
    if source_recovery is not None:
        if (not isinstance(source_recovery, dict) or source_recovery.get("job_id") != job.job_id
                or source_recovery.get("module_id") != job.owner_module
                or source_recovery.get("source_path") != relative):
            raise ValueError("ARTIFACT_SOURCE_RECOVERY_SCOPE_INVALID")
        target_inputs = {**target_inputs, "source_recovery_sha256": digest(source_recovery)}
    sidecars = _sidecar_publications(root, spec) if is_generator else ()

    # Lock all exact publication identities rather than using one project-wide
    # mutex. Jobs with distinct sources remain parallel unless they share a
    # requirement coverage file, authorship receipt or retiring client source.
    with _locked_artifact_targets(root, job.job_id, relative, sidecars):
        current = _current_sha256(target)
        prior = _read_job_record(root, job.job_id, relative)
        recorded = _read_path_hash(root, relative)
        previous_sources = {}
        source_hashes = {}
        if is_generator and spec['language'] == 'java':
            from .integrity_dispatcher import _generator_source_context

            sources = _generator_source_context(job, spec=spec, context=context,
                                                port_registry=registry, base_dir=root)
            source_hashes = {row['path']: row['sha256'] for row in sources}
            if prior is not None:
                from .java_source_closure import _materialized_file, _relative_java_path

                captured = _captured_source_hashes(prior['receipt'])
                previous_sources = {**prior.get('materialized_source_hashes', {}), **captured}
                for path in captured.keys() - source_hashes.keys():
                    materialized = _materialized_file(root, _relative_java_path(path))
                    source_hashes[path] = _current_sha256(materialized) if materialized else None
        input_record = _input_record(approved_binding, dependencies, source_hashes, target_inputs)
        binding = input_record['input_hash']
        missing_recovery = False
        if (prior is not None and current is None and is_generator
                and spec.get("language") == "java" and spec.get("operation") == "CREATE_FILE"):
            # Recover only an absent exclusively owned Java file, never
            # overwrite edited bytes or remove a shared contribution.
            path_record = _read_record(root, "paths", relative)
            receipt = prior.get("receipt") or {}
            materialization = receipt.get("materialization") or {}
            if (not isinstance(path_record, dict) or path_record.get("job_id") != job.job_id
                    or prior.get("approved_input_hash") != approved_binding
                    or prior.get("target_path") != relative or prior.get("status") != "SUCCESS"
                    or receipt.get("job_id") != job.job_id or receipt.get("status") != "PASS"
                    or materialization.get("operation") != "whole_file"
                    or materialization.get("after_sha256") != recorded
                    or not isinstance(recorded, str) or recorded != prior.get("after_hash")):
                raise ValueError("ARTIFACT_CHECKPOINT_TARGET_DRIFT: " + relative)
            if resolved is not None:
                resolved.assert_context(receipt.get("context_id"), code="REUSE_VERSION_INCOMPATIBLE")
            if source_recovery is None:
                from .generation_source_recovery import SourceDependencyFailure
                raise SourceDependencyFailure("ARTIFACT_APPROVED_PRODUCER_SOURCE_MISSING", path=relative)
            # The old record remains durable until a newly generated artifact
            # passes the ordinary validators and atomic publication.
            missing_recovery = True
            for path in previous_sources.keys() | source_hashes.keys():
                value = source_hashes.get(path)
                if value != previous_sources.get(path):
                    proof = _read_path_hash(root, path) or (
                        context.get("_verified_prerequisite_source_hashes") or {}).get(path)
                    if value is None or proof != value:
                        raise ValueError("ARTIFACT_PREREQUISITE_REFRESH_UNVERIFIED: " + path)
            prior = None
        if prior is not None:
            if resolved is not None:
                resolved.assert_context(prior["receipt"].get("context_id"), code="REUSE_VERSION_INCOMPATIBLE")
            prior_approval = prior.get('approved_input_hash')
            legacy_context = None
            if prior.get('input_schema') is None:
                legacy_context = _legacy_approved_inputs(
                    job, definition, template, template_inputs, context, is_generator=is_generator,
                ).get(prior_approval)
            if legacy_context is None and (prior.get('input_schema') != _INPUT_SCHEMA
                                           or prior_approval != approved_binding):
                raise ValueError(f"ARTIFACT_ADAPT_REQUIRED: changed or unbound approved inputs for {job.job_id}")
            if current is None or recorded != current:
                raise ValueError(f"ARTIFACT_CHECKPOINT_TARGET_DRIFT: {relative}")
            if resolved is not None:
                _verify_retained_contribution(root, relative, current, prior,
                                              spec.get('operation') if is_generator else job.operation)
            if not is_generator and resolved is not None:
                # A deterministic contribution can be validated again in place.
                # Replaying its write would insert duplicate code into shared files.
                prepared = prepare_artifact_template(job, context=context, port_registry=registry, authority=authority)
                reusable = prior['receipt']
                for key in ('rendered_output', 'ports_published', 'target_file', 'anchor'):
                    if reusable[key] != prepared[key]:
                        raise ValueError(f'ARTIFACT_ADAPT_REQUIRED: changed template contribution for {job.job_id}')
                reusable = {**reusable, 'validations': prepared['validations']}
                restored = _restore_checkpoint(
                    job, reusable, registry, validate_output)
                if prior['input_hash'] != binding:
                    _update_reused_record(root, job.job_id, relative, {**prior, **input_record, 'receipt': reusable})
                return restored
            sources_match = all(previous_sources.get(path) == source_hashes.get(path)
                                for path in previous_sources.keys() | source_hashes.keys())
            legacy_input_matches = legacy_context is not None and sources_match and prior['input_hash'] == digest({
                'job': definition,
                'template': template,
                'dependency_hashes': dependencies,
                'materialized_source_hashes': prior.get('materialized_source_hashes', {}),
                'context': legacy_context,
            })
            target_changed = prior['input_hash'] != binding
            # An updated compile classpath can contain the project's own new
            # build/classes. Revalidate the candidate before asking a model
            # to rewrite it when the consumed sources and ports are identical.
            # Template jobs have no generator specification. Keep the
            # original short-circuit boundary before evaluating ANY generator
            # argument, not only inside the refresh-decision helper.
            validation_refresh = False
            if is_generator:
                validation_refresh = _can_refresh_generator_validation(
                    is_generator=is_generator, repair_feedback=repair_feedback,
                    source_recovery=source_recovery, target_changed=target_changed,
                    sources_match=sources_match,
                    dependencies_match=prior.get('dependency_hashes') == dependencies,
                    compatible_input=legacy_input_matches or prior.get('input_schema') == _INPUT_SCHEMA,
                    language=spec['language'], java_classpath=context.get('java_classpath'),
                )
            refreshing = ((target_changed and not legacy_input_matches and not validation_refresh)
                          or prior.get('implementation_fingerprint') != implementation_fingerprint)
            reusable = prior['receipt']
            if not refreshing and validation_refresh and spec['language'] == 'java':
                from .java_symbol_resolver import JavaSymbolResolverError

                try:
                    reusable = _validate_reused_java(reusable, job, spec, resolved, context, root, source_hashes)
                except (ValueError, JavaSymbolResolverError):
                    refreshing = True
            if refreshing and is_generator:
                verified_sources = context.get('_verified_prerequisite_source_hashes') or {}
                for source in previous_sources.keys() | source_hashes.keys():
                    value = source_hashes.get(source)
                    if value == previous_sources.get(source):
                        continue
                    proof = _read_path_hash(root, source) or verified_sources.get(source)
                    if value is None or proof != value:
                        raise ValueError('ARTIFACT_PREREQUISITE_REFRESH_UNVERIFIED: ' + source)
                if spec['operation'] not in {'CREATE_FILE', 'REPLACE_FILE'}:
                    raise ValueError(f'ARTIFACT_ADAPT_REQUIRED: cannot replace shared contribution for {job.job_id}')
                if current != prior.get('after_hash'):
                    raise ValueError(f"ARTIFACT_CHECKPOINT_TARGET_DRIFT: {relative}")
            if not refreshing:
                if is_generator and template.get("resource_contract"):
                    from .canonical_resource_contract import (
                        prepare_resource_context,
                        validate_resource_artifact,
                    )

                    resources = prepare_resource_context(
                        template, spec, java_classpath=context.get("java_classpath", ()),
                        project_root=root,
                    )
                    validation = validate_resource_artifact(
                        template, spec, target.read_text(encoding="utf-8"), resources,
                    )
                    reusable = deepcopy(reusable)
                    reusable["validations"] = [
                        row for row in reusable["validations"]
                        if row.get("validator") != "resource_references"
                    ] + [validation]
                restored = _restore_checkpoint(
                    job, reusable, registry, validate_output)
                if target_changed:
                    _update_reused_record(root, job.job_id, relative, {**prior, **input_record, 'receipt': reusable})
                return restored
            # Same approved inputs and verified output, new implementation:
            # regenerate under the normal target lock. Preserve old evidence
            # until a complete new receipt and target hash are committed.
        if recorded is not None and current != recorded and not missing_recovery:
            raise ValueError(f"ARTIFACT_CHECKPOINT_TARGET_DRIFT: {relative}")
        before = current
        prior_path_hash = recorded
        baseline_ports = {name: registry.get(name) for name in job.produces}
        execution_inputs = context
        # A changed approved proposal starts with a clean source tree. Reuse
        # exact old model-generated bytes only as a candidate for CURRENT
        # validation; all graph-level receipts are produced anew.
        if (prior is None and current is None and is_generator
                and not repair_feedback and not source_recovery
                and context.get("_cross_graph_recovery_project")):
            from .cross_graph_source_recovery import recover_source_candidate
            recovered = recover_source_candidate(
                context["_cross_graph_recovery_project"], root, job, spec,
                approved_binding=approved_binding, dependencies=dependencies,
                source_hashes=source_hashes, implementation_fingerprint=implementation_fingerprint)
            if recovered is not None:
                execution_inputs = {**context, "_cross_graph_source_candidate": recovered}
        if prior is not None and is_generator and spec.get('operation') in {'CREATE_FILE', 'REPLACE_FILE'}:
            execution_inputs = dict(context)
            execution_inputs['_artifact_owned_replacement'] = {
                'job_id': job.job_id, 'target_path': relative,
                'before_sha256': before, 'input_hash': prior['input_hash'],
            }

        with _rollback_uncommitted_artifact(
                target, job, registry, baseline_ports,
                (*sidecars, _record_path(root, "paths", relative))) as mark_committed:
            try:
                receipt = execute(
                    job,
                    context=execution_inputs,
                    router=router,
                    port_registry=registry,
                    base_dir=root,
                )
            except Exception:
                job.status = "FAILED"
                raise

            raise_if_model_execution_cancelled()
            if not isinstance(receipt, dict) or receipt.get("status") != "PASS":
                raise ValueError("ARTIFACT_GENERATION_NOT_PASS")
            if validate_output is not None:
                validate_output(receipt)
            after = _current_sha256(target)
            if after is None:
                raise ValueError(f"ARTIFACT_CHECKPOINT_TARGET_MISSING: {relative}")
            if is_generator:
                materialized = receipt.get('materialization') or {}
                if materialized.get('after_sha256') != after:
                    raise ValueError(f'ARTIFACT_CHECKPOINT_OUTPUT_DRIFT: {relative}')
                if spec['language'] == 'java':
                    # The compiler may have loaded additional package companions.
                    # Persist the exact source bytes actually used for verification.
                    declared = {row['path']: row['sha256'] for row in sources}
                    used = {**declared, **_captured_source_hashes(receipt)}
                    input_record = _input_record(approved_binding, dependencies, used, target_inputs)

            # Re-read the per-target record after execution. This detects any mutation
            # that escaped the in-process target lock without serializing unrelated jobs.
            recorded = _read_path_hash(root, relative)
            expected_path_hash = prior_path_hash if missing_recovery else before
            if recorded is not None and recorded != expected_path_hash:
                raise ValueError(f"ARTIFACT_CHECKPOINT_TARGET_DRIFT: {relative}")

            checkpoint = {
                **input_record,
                "template_id": job.template_id,
                "implementation_fingerprint": implementation_fingerprint,
                "target_path": relative,
                "before_hash": before,
                "after_hash": after,
                "status": "SUCCESS",
                "receipt": receipt,
                "verification_level": "artifact_materialized_not_behavior_proven",
            }
            history = []
            if relative.endswith('.java'):
                from .artifact_java_materialization import (
                    checkpoint_java_patch_edge,
                    read_java_patch_history,
                )
                edge = checkpoint_java_patch_edge(checkpoint, root, relative)
                if edge is not None:
                    history = read_java_patch_history(root, relative, before)
                    if edge not in history:
                        history.append(edge)
            # One atomic envelope publishes the target identity and this job's
            # complete receipt together. The jobs table is only an index: a crash
            # before updating it cannot detach refreshed bytes from their evidence.
            _write_record(root, "paths", relative, {
                'schema_version': 'mmm/artifact-path-checkpoint-v2',
                'sha256': after, 'job_id': job.job_id, 'job_checkpoint': checkpoint,
                **({'java_patch_history': history} if relative.endswith('.java') else {}),
            })
            mark_committed()
        _write_record(root, "jobs", job.job_id, checkpoint)
        return receipt
