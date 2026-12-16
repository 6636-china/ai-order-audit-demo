"""检查 audit.v4 对外结构与运行时校验规则一致。"""
import json
from pathlib import Path
import sys

here=Path(__file__).resolve().parent
src=here.parent
sys.path.insert(0,str(src))
import screening
from contract_fixture import example

schema=json.loads((src/'contracts'/'Output.schema.json').read_text(encoding='utf-8'))
assert set(schema['required'])==set(screening.FIELDS)-screening.OPTIONAL
assert set(schema['properties'])==set(screening.FIELDS)
assert set(schema['properties']['service_relevance']['required'])=={
    'level','visible_evidence','limitations','basis','photo_ids'}
assert 'photo_ids' not in schema['properties']['elder_identity']['required']
assert schema['properties']['elder_identity']['properties']['photo_ids']['minItems']==1
assert len(schema['allOf'])>=8

valid=example()
valid['service_relevance'].update(
    basis='本单照片未提供可区分服务类别的依据',
    photo_ids=[])
valid['service_evidence_sufficiency'].update(
    level='无法核验',basis='现有照片无法建立服务关联',photo_ids=[])
valid['service_completion'].update(level='无法核验全程',photo_ids=[])
valid['visual_screening_status']='证据不足'
valid['scene_relation']['evidence']=['照片不能确认具体地点']
assert not screening.validate(valid,{'开始':1,'结束':1},aligned=True)

for change in ('missing-relevance','empty-direct','empty-completion','flag-without-photo','visual-mismatch'):
    invalid=json.loads(json.dumps(valid,ensure_ascii=False))
    if change=='missing-relevance':
        del invalid['service_relevance']['basis']
    elif change=='empty-direct':
        invalid['service_evidence_sufficiency'].update(level='有直接服务证据',photo_ids=[])
        invalid['visual_screening_status']='暂未发现明显疑点'
    elif change=='empty-completion':
        invalid['service_completion'].update(level='有全程核验依据',photo_ids=[])
    elif change=='flag-without-photo':
        invalid['visual_screening_status']='发现疑点，建议人工复核'
        invalid['potential_flags']=[{'type':'合成疑点','photo_evidence':[],
                                     'objective_basis':'照片中存在直接冲突','confidence':'中'}]
    else:
        invalid['visual_screening_status']='暂未发现明显疑点'
    assert screening.validate(invalid,{'开始':1,'结束':1},aligned=True),change

print('PASS audit.v4 required fields, unavailable-state empty refs, and conditional evidence gates')
