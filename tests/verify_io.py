from pathlib import Path
import copy, json, sys
here=Path(__file__).resolve().parent
src=here.parent
sys.path[:0]=[str(src),str(here)]
from audit import audit_core, screening, screening_legacy
import contract_fixture
from bridge.remote_job import model_payload,parse_json_response

with __import__('tempfile').TemporaryDirectory() as t:
    from pathlib import Path
    root=Path(t)
    a=root/'a.jpg';b=root/'b.jpg'
    a.write_bytes(b'fake1');b.write_bytes(b'fake2')
    photos={'开始':[b,a],'结束':[a]}
    def wire(oid='test',cat='代购',images=photos):
        return model_payload({'model':'mock'},audit_core.build_prompt('代购'),oid,cat,images)
    for args in [('', '代购', photos),('test',1,photos),('test','代购',dict(photos,结束=[])),
                 ('test','代购',dict(photos,其他=[a])),('test','代购',dict(photos,开始=[a,a]))]:
        try:wire(*args)
        except ValueError:pass
        else:raise AssertionError('invalid input accepted')
    payload=wire()
    parts=payload['messages'][1]['content']
    data=json.loads(parts[0]['text'])
    assert set(data)=={'schema_version','order_id','photos','category','not_provided'}
    assert data['schema_version']=='audit.v4'
    assert [v['photo_id'] for v in data['photos']]==[v['text'] for v in parts[1::2]]==['开始第1张','开始第2张','结束第1张']
    assert all(v['type']=='image_url' for v in parts[2::2])
    for malformed in ['{"a":1,"a":2}','NaN','[]','{}{}','{"x":','text {}']:
        try:parse_json_response(malformed)
        except ValueError:pass
        else:raise AssertionError('malformed response accepted')

d=contract_fixture.v7_example()
dims={'开始':1,'结束':1}
assert not screening.validate(d,dims,aligned=True)
assert audit_core.validate_round4(d,dims,aligned=True,expected_version='audit.v7')==[]
assert audit_core.validate_round4(d,dims,expected_version='audit.v4')
assert audit_core.validate_round4(contract_fixture.example(),dims,expected_version='audit.v7')
for change in ['missing','extra','invalid','wrong_photo','bad_stage','issue_without_finding',
               'bad_enum','duplicate_refs','duplicate_facts','duplicate_gaps','clear_with_weak_service','missing_recommendation_ref',
               'tamper_without_finding']:
    bad=copy.deepcopy(d)
    if change=='missing':del bad['service_assessment']
    elif change=='extra':bad['service_assessment']['unexpected']='x'
    elif change=='invalid':bad['service_assessment']['photo_ids']=['开始第9张']
    elif change=='wrong_photo':bad['photo_observations'][0]['photo_id']='开始第2张'
    elif change=='bad_stage':bad['photo_observations'][0]['stage']='结束'
    elif change=='issue_without_finding':bad['review_summary']['status']='发现疑点，建议人工复核'
    elif change=='bad_enum':bad['review_summary']['status']='服务完成'
    elif change=='duplicate_refs':bad['service_assessment']['photo_ids']=['开始第1张','开始第1张']
    elif change=='duplicate_facts':bad['photo_observations'][0]['visible_facts']=['重复事实','重复事实']
    elif change=='duplicate_gaps':bad['review_summary']['evidence_gaps']=['重复缺口','重复缺口']
    elif change=='clear_with_weak_service':
        bad['review_summary'].update(status='暂未发现明显疑点',evidence_gaps=[],recommendation='',recommendation_reference=None)
    elif change=='missing_recommendation_ref':bad['review_summary']['recommendation_reference']=None
    elif change=='tamper_without_finding':bad['photo_authenticity'].update(status='发现可见篡改迹象',photo_ids=['开始第1张'])
    original=copy.deepcopy(bad)
    assert screening.validate(bad,dims,aligned=True),change
    assert bad==original

legacy=contract_fixture.example()
assert not screening_legacy.validate(legacy,dims,aligned=True)
assert audit_core.validate_round4(legacy,dims,aligned=True)==[]
assert audit_core.validate_round4({'schema_version':'audit.v6'},dims)
assert 'audit.v7' in audit_core.build_prompt('代购')
assert 'service_assessment' in audit_core.build_prompt('代购')
assert 'service_relevance' not in audit_core.build_prompt('代购')
print('PASS audit.v4 input manifest, audit.v7 output, legacy receipt routing, parser and consistency gates')
