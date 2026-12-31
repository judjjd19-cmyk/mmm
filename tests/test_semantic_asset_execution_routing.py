"""Source-scoped asset ownership precedes feasibility (production-log regression)."""
from dataclasses import replace
from types import SimpleNamespace
import json
from copy import deepcopy
import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.complete_planner import CompleteGameDesignPlanner
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.source_platform_partitions import (
    PARTITION_KEY, author_asset_partitions, record_digest,
)
from minecraft_mod_ai.source_platform_work import source_platform_work, complete_source_record_refs
from minecraft_mod_ai.production_backend_preflight import assert_unassigned_asset_resources_have_backend
from minecraft_mod_ai.source_platform_member_units import source_platform_units


def fixture(rows, prompt='Implement the source feature.'):
    owner='feature_a'
    spec={key:[] for key in DETAIL_RECORDS['resources_and_ui']}
    spec['assets']=[{**r,'source_requirement_id':owner} for r in rows]
    spec['inapplicable_concerns']=[]
    return AuthoredPlan(prompt,'Saved',structured_sections={
        'resources_and_ui':{'specification':spec,'constraint_evidence_refs':[]}},request_scope={
        'requirements':[{'requirement_id':owner,'statement':prompt,'implementation_role':'gameplay',
                         'source_span':{'start':0,'end':len(prompt),'text':prompt}}],
    })

def author(monkeypatch, choices, calls=None, *, independent_required=False, intent_calls=None):
    def choose(_router,_role,messages,**kwargs):
        payload=json.loads(messages[-1]['content'])
        if 'independent_asset_required' in kwargs['response_schema']['properties']:
            assert 'original_record' not in payload
            if intent_calls is not None:
                intent_calls.append(payload)
            return {'independent_asset_required':independent_required}
        row=payload['original_record']
        clauses=payload['clauses']
        assert payload['original_source_span']['text']
        # The classifier must receive the exact actual record, not its kind alone.
        assert all(x['source_text']==row['purpose'][x['start']:x['end']] for x in clauses)
        valid=kwargs['response_schema']['properties']
        picks=choices(row,clauses)
        if calls is not None:
            calls.append(payload)
        return dict(zip(valid,picks))
    monkeypatch.setattr('minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value',choose)
    return SimpleNamespace(generate_text=lambda *args,**kwargs:None)

def admit(plan, router):
    parts=author_asset_partitions(router,plan)
    return replace(plan,content_design={PARTITION_KEY:parts})

def asset_rows(p):return p.structured_sections['resources_and_ui']['specification']['assets']


def test_logged_compound_registry_ui_assets_route_without_renaming(monkeypatch):
    # Exact free-text kind shape and functional responsibilities from the failed production run.
    p=fixture([
        {'kind':'seasonal_crop_registry_and_planting_ui_data','production_owner':'gameplay_data_author',
         'purpose':'Defines distinct seasonal crop identities and authoritative planting availability, with localized name and tooltip demonstrating required season and enabled/disabled choices.'},
        {'kind':'seasonal_recipe_registry_and_cooking_ui','production_owner':'gameplay_design',
         'purpose':'Defines recipes mapping seasonal harvested crops to dishes and exposes server-validated availability, ingredient feedback and cook confirmation to the player interface.'},
    ],prompt='계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.')
    calls=[]
    router=author(monkeypatch,lambda _r,cs:['COMMON_CLIENT']*len(cs),calls)
    admitted=admit(p,router)
    assert len(calls)==2 and admitted.structured_sections==p.structured_sections
    assert set(admitted.content_design[PARTITION_KEY])=={'resources_and_ui.assets[0]','resources_and_ui.assets[1]'}
    work=source_platform_work(admitted,host_target('26.2'))
    assert len(work)==4
    assert all(item.record==asset_rows(p)[int(item.record_ref.split('[')[1][:-1])] for item in work)
    assert_unassigned_asset_resources_have_backend(p.structured_sections,work,deterministic_kinds=())
    for item in work:
        units=source_platform_units([item.binding()],side=item.side)
        assert units and all(u['source_platform_atomic']['source_text']==item.record['purpose'] for u in units)
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.artifact_job import validate_artifact_job_graph
    from minecraft_mod_ai.task_template_catalog import canonical_specification_input
    modules,jobs=compile_request_feature_jobs(admitted,adapter=host_target('26.2'),mod_id='scopeexample',package_name='test.routing',content_modules=(),content_jobs=(),platform_work=work)
    validate_artifact_job_graph(jobs,module_ids=[m.module_id for m in modules])
    specs=[(j,canonical_specification_input(j.canonical_leaf,j.deterministic_inputs['_canonical_inputs'])) for j in jobs]
    common=next(j for j,s in specs if s['side']=='COMMON')
    client=next(j for j,s in specs if s['side']=='CLIENT')
    assert set(common.produces)<=set(client.requires)
    assert {s['side'] for _,s in specs}=={'COMMON','CLIENT'}
    for j,s in specs:
        rows=json.loads(s['bindings']['source_platform_records_json'])
        assert len(rows)==2
        assert [r['record'] for r in rows]==asset_rows(p)


def test_unseen_kind_routes_exact_clause_sides_and_no_partial_coverage(monkeypatch):
    p=fixture([{'kind':'sensor telemetrics and panel contract','production_owner':'sensor',
                'purpose':'Maintain server-owned readings; display the verified reading; connect the authoritative snapshot to the client'}])
    router=author(monkeypatch,lambda _r,_cs:['COMMON','CLIENT','COMMON_CLIENT'])
    admitted=admit(p,router)
    work=source_platform_work(admitted,host_target('26.2'))
    assert [w.side for w in work]==['COMMON','CLIENT']
    assert complete_source_record_refs(work)=={'resources_and_ui.assets[0]'}
    assert not complete_source_record_refs(work[:1])
    common,client=[source_platform_units([w.binding()],side=w.side) for w in work]
    assert [u['source_platform_atomic']['index'] for u in common]==[0,2]
    assert [u['source_platform_atomic']['index'] for u in client]==[1,2]
    assert author_asset_partitions(router,admitted,prior=admitted.content_design[PARTITION_KEY])==admitted.content_design[PARTITION_KEY]
    modified=replace(admitted,structured_sections=deepcopy(admitted.structured_sections))
    asset_rows(modified)[0]['purpose']+='; distinct new source duty'
    with pytest.raises(ValueError,match='PARTITION_INVALID'):
        source_platform_work(modified,host_target('26.2'))


@pytest.mark.parametrize('route',['INDEPENDENT_ASSET','UNRESOLVED'])
def test_mixed_or_ambiguous_actual_artifact_never_claims_code_only_coverage(monkeypatch,route):
    p=fixture([{'kind':'widget visual+logic bundle','production_owner':'artist',
                'purpose':'Produce a bespoke illustrated panel; display authorized state on the client'}],
                prompt='Make a panel with custom illustrations and live display.')
    router=author(monkeypatch,lambda _r,_cs:[route,'CLIENT'])
    admitted=admit(p,router)
    part=admitted.content_design[PARTITION_KEY]['resources_and_ui.assets[0]']
    assert route in part['routes']
    work=source_platform_work(admitted,host_target('26.2'))
    assert not work
    with pytest.raises(ValueError,match='SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE'):
        assert_unassigned_asset_resources_have_backend(p.structured_sections,work,deterministic_kinds=('item','block'))
    with pytest.raises(ValueError):
        source_platform_units([{'record_ref':'resources_and_ui.assets[0]','record':asset_rows(p)[0],
                                'source_partition':{**part,'side':'CLIENT'}}],side='CLIENT')


def test_missing_source_owner_and_missing_backend_remain_non_executable(monkeypatch):
    p=fixture([{'kind':'unseen two-side contract','production_owner':'worker',
                'purpose':'Bind a server fact to a client panel'}])
    router=author(monkeypatch,lambda _r,cs:['COMMON_CLIENT']*len(cs))
    altered=replace(p,request_scope=deepcopy(p.request_scope))
    altered.request_scope['requirements'][0]['source_span']['text']='invented'
    assert not author_asset_partitions(router,altered)
    assert not source_platform_work(altered,host_target('26.2'))
    admitted=admit(p,router)
    monkeypatch.setattr('minecraft_mod_ai.source_platform_work._registered_source_job',lambda _c,leaf:leaf!='minecraft/screen/registration')
    with pytest.raises(ValueError,match='SOURCE_PLATFORM_PARTITION_BACKEND_UNAVAILABLE'):
        source_platform_work(admitted,host_target('26.2'))


def test_real_standalone_texture_cannot_be_reclassified_by_false_partition(monkeypatch):
    p=fixture([{'kind':'texture','purpose':'A bespoke hand-painted image','production_owner':'artist'}],prompt='Draw a custom texture.')
    r=asset_rows(p)[0]
    forged=replace(p,content_design={PARTITION_KEY:{'resources_and_ui.assets[0]':{'record_sha256':record_digest(r),'routes':['COMMON']}}})
    with pytest.raises(ValueError):
        source_platform_work(forged,host_target('26.2'))


def test_actual_production_entry_authors_routes_before_guard(monkeypatch,tmp_path):
    from test_source_platform_production import _plan
    p=_plan(extra_asset={'kind':'arbitrary composite capability','production_owner':'panel',
                        'purpose':'Use authoritative data and show the player a live panel'})
    calls=[]
    router=author(monkeypatch,lambda r,cs:[('COMMON' if r['kind']=='registry' else 'COMMON_CLIENT')]*len(cs),calls)
    monkeypatch.setenv('MMM_PLAN_CHECKPOINT_DIR',str(tmp_path))
    # Stop at the existing expensive downstream boundary. Everything before it uses the real production entry.
    class ContentReached(Exception):
        pass
    def content(*args,request_catalog,**kwargs):
        assert calls and {c['record_ref'] for c in calls}=={'resources_and_ui.assets[0]','resources_and_ui.assets[1]'}
        assets=next(r for r in request_catalog['requirements'] if r.get('coverage_ref')=='resources_and_ui.assets')
        assert [r['kind'] for r in assets['source_records']]==['registry','arbitrary composite capability']
        raise ContentReached
    monkeypatch.setattr('minecraft_mod_ai.content_design_graph.compile_content_graph',content)
    planner=CompleteGameDesignPlanner(router,adapter=host_target('26.2'),deterministic_module_kinds=())
    with pytest.raises(ContentReached):
        planner._author_for_production(p)


def test_feasibility_does_not_admit_stale_same_index_source_work(monkeypatch):
    p=fixture([{'kind':'new scope route','purpose':'Publish authoritative data','production_owner':'server'}])
    router=author(monkeypatch,lambda _r,cs:['COMMON']*len(cs))
    admitted=admit(p,router)
    work=source_platform_work(admitted,host_target('26.2'))
    modified=replace(p,structured_sections=deepcopy(p.structured_sections))
    asset_rows(modified)[0]['purpose']+=' with a different source requirement'
    with pytest.raises(ValueError,match='SOURCE_RESOURCE_ASSET_PRODUCER_RECORD_DRIFT'):
        assert_unassigned_asset_resources_have_backend(modified.structured_sections,work,deterministic_kinds=())


def test_bound_or_resumed_lowering_still_rejects_independent_resource(monkeypatch):
    from minecraft_mod_ai.authored_production import lower_bound_authored_plan
    p=fixture([{'kind':'unseen mixed view+asset','purpose':'Draw custom icon; update the client','production_owner':'artist'}])
    router=author(monkeypatch,lambda _r,_cs:['INDEPENDENT_ASSET','CLIENT'])
    admitted=admit(p,router)
    with pytest.raises(ValueError,match='SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE'):
        lower_bound_authored_plan(admitted,design={},base=None,adapter=host_target('26.2'),production_state_section={},existing_input_sha256='')


def test_code_only_model_guess_does_not_waive_real_independent_source_work(monkeypatch):
    p=fixture([{'kind':'invented compound producer string','production_owner':'worker','purpose':'Show a panel with a bespoke drawing'}],prompt='Create a panel with custom artwork.')
    intent_calls=[]
    router=author(monkeypatch,lambda _r,cs:['COMMON_CLIENT']*len(cs),independent_required=True,intent_calls=intent_calls)
    admitted=admit(p,router)
    assert len(intent_calls)==1 and intent_calls[0]['complete_original_prompt']==p.requested_prompt
    assert admitted.content_design[PARTITION_KEY]['resources_and_ui.assets[0]']['routes']==['UNRESOLVED']
    work=source_platform_work(admitted,host_target('26.2'))
    assert not work
    with pytest.raises(ValueError,match='SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE'):
        assert_unassigned_asset_resources_have_backend(p.structured_sections,work,deterministic_kinds=('item',))


def test_saved_partition_bound_to_exact_source_and_media_not_just_record_hash(monkeypatch,tmp_path):
    p=fixture([{'kind':'unseen case for portable data','production_owner':'server','purpose':'Build and show a scoped live data record'}])
    calls=[]
    router=author(monkeypatch,lambda _r,cs:['COMMON_CLIENT']*len(cs),calls)
    admitted=admit(p,router)
    old=admitted.content_design[PARTITION_KEY]
    assert len(calls)==1
    assert author_asset_partitions(router,admitted,prior=old)==old and len(calls)==1
    media=tmp_path/'new_reference_art.png'
    media.write_bytes(b'fictional media identity only')
    changed=replace(admitted,media_paths=(str(media),))
    with pytest.raises(ValueError,match='SOURCE_PLATFORM_PARTITION_SOURCE_AUTHORITY_DRIFT'):
        source_platform_work(changed,host_target('26.2'))
    new=author_asset_partitions(router,changed,prior=old)
    assert len(calls)==2
    assert new['resources_and_ui.assets[0]']['routes']==['UNRESOLVED']
    assert new['resources_and_ui.assets[0]']['source_authority_sha256']!=old['resources_and_ui.assets[0]']['source_authority_sha256']


def test_unknown_code_partition_without_source_admission_is_not_trusted(monkeypatch):
    p=fixture([{'kind':'unrecognized compound name','production_owner':'world','purpose':'An actual resource with no verified classification'}])
    r=asset_rows(p)[0]
    forged=replace(p,content_design={PARTITION_KEY:{'resources_and_ui.assets[0]':{'record_sha256':record_digest(r),'routes':['COMMON']}}})
    with pytest.raises(ValueError,match='SOURCE_PLATFORM_PARTITION_SOURCE_AUTHORITY_REQUIRED'):
        source_platform_work(forged,host_target('26.2'))


def test_offline_changed_original_source_never_reuses_old_known_side_route(monkeypatch):
    p=fixture([{'kind':'registry','purpose':'Create a live table','production_owner':'server'}])
    router=author(monkeypatch,lambda _r,cs:['COMMON']*len(cs))
    admitted=admit(p,router)
    past=admitted.content_design[PARTITION_KEY]
    prompt='Create a different table with its own custom resource.'
    changed=replace(admitted,requested_prompt=prompt,request_scope=deepcopy(admitted.request_scope))
    feature=changed.request_scope['requirements'][0]
    feature['statement']=prompt
    feature['source_span']={'start':0,'end':len(prompt),'text':prompt}
    with pytest.raises(ValueError,match='SOURCE_PLATFORM_PARTITION_SOURCE_AUTHORITY_DRIFT'):
        source_platform_work(changed,host_target('26.2'))
    pending=author_asset_partitions(None,changed,prior=past)
    assert pending['resources_and_ui.assets[0]']['routes']==['UNRESOLVED']
    recover=replace(changed,content_design={PARTITION_KEY:pending})
    assert not source_platform_work(recover,host_target('26.2'))
