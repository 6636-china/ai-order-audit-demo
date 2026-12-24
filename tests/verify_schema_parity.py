"""Check audit.v7 JSON Schema and runtime validator stay aligned."""
import json,sys
from pathlib import Path
here=Path(__file__).resolve().parent
src=here.parent
sys.path[:0]=[str(src),str(here)]
from audit import screening, audit_core, screening_legacy
from contract_fixture import v7_example,example

schema=json.loads((src/'contracts'/'output.schema.json').read_text('utf-8'))
assert schema['title']=='audit.v7 Output'
assert set(schema['required'])==set(screening.FIELDS)
assert set(schema['properties'])==set(screening.FIELDS)
assert schema['properties']['photo_observations']['items']['required']==[
 'stage','photo_id','people_visible','suspected_older_adult','face_visibility','staff_visible','visible_facts']
assert set(schema['properties']['service_assessment']['required'])=={'level','basis','photo_ids','completion'}
assert set(schema['properties']['scene_assessment']['required'])=={
 'relation_level','change_level','visual_anchors','comparisons','basis','photo_ids'}
assert set(schema['properties']['review_summary']['required'])=={
 'status','findings','evidence_gaps','recommendation','recommendation_reference'}
assert schema['additionalProperties'] is False
assert schema['properties']['photo_observations']['items']['additionalProperties'] is False
assert schema['properties']['review_summary']['properties']['recommendation_reference']['anyOf'][1]['type']=='null'

valid=v7_example()
dims={'开始':1,'结束':1}
assert not screening.validate(valid,dims,aligned=True)
for change in ('missing-service','weak-clear','empty-service-refs','missing-completion-refs',
               'issue-empty','scene-difference-without-finding','tamper-without-finding',
               'duplicate-photo-ids','recommendation-no-reference'):
    invalid=json.loads(json.dumps(valid,ensure_ascii=False))
    if change=='missing-service':del invalid['service_assessment']
    elif change=='weak-clear':
        invalid['review_summary'].update(status='暂未发现明显疑点',evidence_gaps=[],recommendation='',recommendation_reference=None)
    elif change=='empty-service-refs':
        invalid['service_assessment'].update(level='有明确服务证据',photo_ids=[])
        invalid['review_summary'].update(status='暂未发现明显疑点',evidence_gaps=[],recommendation='',recommendation_reference=None)
    elif change=='missing-completion-refs':
        invalid['service_assessment']['completion'].update(level='有全程核验依据',photo_ids=[])
    elif change=='issue-empty':invalid['review_summary']['status']='发现疑点，建议人工复核'
    elif change=='scene-difference-without-finding':
        invalid['scene_assessment'].update(relation_level='存在明显场景差异',
            visual_anchors=['门框'],photo_ids=['开始第1张','结束第1张'])
    elif change=='tamper-without-finding':
        invalid['photo_authenticity'].update(status='发现可见篡改迹象',photo_ids=['开始第1张'])
    elif change=='duplicate-photo-ids':
        invalid['service_assessment']['photo_ids']=['开始第1张','开始第1张']
    else:
        invalid['review_summary'].update(recommendation='请补充材料。',recommendation_reference=None)
    assert screening.validate(invalid,dims,aligned=True),change

old=example()
assert old['schema_version']=='audit.v4'
assert not screening_legacy.validate(old,dims,aligned=True)
assert not audit_core.validate_round4(old,dims,aligned=True)
print('PASS audit.v7 schema/runtime parity and read-only audit.v4 compatibility')
