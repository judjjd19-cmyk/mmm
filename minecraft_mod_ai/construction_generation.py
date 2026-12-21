"""Single production entrypoint for checked host-owned Java construction."""
from __future__ import annotations
import hashlib
import json
from .construction_task import ConstructionTask
from .java_operation_ir import PRIMITIVES

def exact_type(value, symbols, *, allow_void=True):
    base = value
    while base.endswith('[]'):
        base = base[:-2]
    if base in PRIMITIVES:
        if base == 'void' and (value != base or not allow_void):
            raise ValueError('CONSTRUCTION_TYPE_VOID')
    elif symbols.get(base, {}).get('kind') != 'CLASS':
        raise ValueError('CONSTRUCTION_TYPE_NOT_INSPECTED: ' + base)
    return value


def compose(router, spec, *, source_context=(), construction_context=None,
            authoring_contract=None, binding_pages=None):
    from .first_pass_java_source import _java_identity
    identity = _java_identity(spec)
    if identity is None:
        raise ValueError('CONSTRUCTION_RENDERER_EXTENSION_REQUIRED: Java fragment/identity')
    if not construction_context or 'symbols' not in construction_context:
        raise ValueError('CONSTRUCTION_TARGET_CONTEXT_REQUIRED')
    context = {**construction_context, "typed_java_only": True}
    context['authoring_contract'] = dict(authoring_contract or {})
    if context.get("runtime_repair_feedback") is not None:
        # Separate progress and inference journals from pre-repair accepted
        # bytes. Replaying the same old declarations is not a retry.
        context['authoring_contract']['runtime_repair_feedback_sha256'] = (
            hashlib.sha256(json.dumps(
                context["runtime_repair_feedback"],
                ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), default=str,
            ).encode("utf-8")).hexdigest()
        )
    if context.get("source_generation_recovery") is not None:
        recovery = context["source_generation_recovery"]
        if not isinstance(recovery, dict) or recovery.get("source_path") != spec["target_path"]:
            raise ValueError("CONSTRUCTION_SOURCE_RECOVERY_SCOPE_INVALID")
        context['authoring_contract']['source_generation_recovery_sha256'] = (
            hashlib.sha256(json.dumps(recovery, ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":")).encode()).hexdigest())
    context['binding_pages'] = dict(binding_pages or {})
    header_policy = context['authoring_contract'].get('host_requirements', {}).get(
        'java_class_header', 'authored')
    if header_policy not in ('plain', 'authored'):
        raise ValueError('CONSTRUCTION_CLASS_HEADER_POLICY')
    context['source_pages'] = dict(context.get('source_pages', {}))
    from .construction_source_symbols import merge_materialized_source_sites
    symbols = merge_materialized_source_sites(
        context['source_pages'], context['symbols']
    )
    context['symbols'] = symbols
    package, name = identity
    owner = package + '.' + name
    bindings = spec.get('bindings', {})
    if not isinstance(bindings, dict):
        raise ValueError('CONSTRUCTION_BINDINGS_REQUIRED')
    from .construction_journal import JournaledConstructionRouter
    planning_router = JournaledConstructionRouter(
        router, context['project_root'], spec, context)
    if owner in symbols or any(row.get("owner") == owner for row in symbols.values()):
        raise ValueError("CONSTRUCTION_OWNER_ALREADY_EXISTS: " + owner)
    # A gameplay request owns a compilation unit. Planner annotations do not
    # change the source author, including on replay of an older job.
    if bindings.get("request_feature_entrypoint"):
        from .construction_file_author import compose_direct_feature_source
        original = bindings.get("original_request")
        quotes = [original] if original else list(dict.fromkeys(
            row["source_quote"] for row in json.loads(bindings.get("construction_behaviors_json") or "[]")
            if isinstance(row, dict) and isinstance(row.get("source_quote"), str)
            and row["source_quote"].strip()
        ))
        return compose_direct_feature_source(
            planning_router, spec, context, package=package, name=name,
            original_requests=quotes, source_context=source_context,
        )
    saved = bindings.get('construction_task_json')
    task = ConstructionTask.from_dict(json.loads(saved)) if saved else ConstructionTask(
        'canonical_' + hashlib.sha256(spec['target_path'].encode()).hexdigest()[:16],
        (str(bindings.get('requirement_id') or spec.get('context_id') or 'canonical'),), 'logic', spec['requirement'],
        target_path=spec['target_path'], allowed_writes=(spec['target_path'],), effects=spec['requirement'])
    behaviors = json.loads(bindings.get('construction_behaviors_json') or '[]')
    if task.target_path and task.target_path != spec['target_path']:
        raise ValueError('CONSTRUCTION_TARGET_MISMATCH')
    from .feature_work_order import FeatureWorkOrder
    requirement_id = ','.join(task.requirement_ids)
    leaf_behavior = {
        'behavior_id': task.behavior_id or task.task_id,
        'requirement_id': requirement_id,
        'intent': task.intent,
        'effects': task.effects or task.intent,
        'state_reads': task.state_reads,
        'state_writes': task.state_writes,
    }
    work_order = FeatureWorkOrder.for_feature(
        requirement_id=requirement_id,
        target=context['target'],
        target_path=spec['target_path'],
        behaviors=[leaf_behavior],
    )
    context['feature_work_order'] = work_order.to_dict()
    context['feature_work_order_sha256'] = work_order.fingerprint()
    print('CONSTRUCTION FEATURE WORK ORDER: ' + json.dumps({
        'feature_id': work_order.feature_id,
        'target': work_order.to_dict()['target'],
        'behavior_count': 1, 'route': 'fresh',
        'fingerprint': work_order.fingerprint(),
    }, ensure_ascii=False), flush=True)
    from .construction_host_source import compose_host_java_source
    print('CONSTRUCTION_AUTHOR_ROUTE: ' + json.dumps({
        'mode': 'host_scaffold_java',
        'owner': owner,
        'assigned_behaviors': len(behaviors),
        'target_build_verified': False,
        'legacy_automatic_fallback': False,
    }, ensure_ascii=False), flush=True)
    return compose_host_java_source(
        planning_router, spec, context, package=package, name=name, owner=owner,
        behaviors=behaviors, source_context=source_context,
    )
