"""Offline regression for the 12 category rules and unified audit.v7 contract."""
from pathlib import Path
import sys,hashlib,json
here=Path(__file__).resolve().parent
src=here.parent
sys.path[:0]=[str(src),str(here)]
from audit import audit_core as core, screening, home_summary as home
from contract_fixture import v7_example

names=[
 '上门探访（社区居家）','代购（社区居家）','信息采集（社区居家）','健康监测（社区居家）',
 '全日托养（社区养老）','其他服务（社区养老）','助洁服务（社区居家）','区补清洁卫生服务',
 '康复护理（社区养老）','日间托养（社区养老）','清洁卫生服务','高层建筑玻璃清洁']
rules=json.loads((src/'prompts'/'service_rules.json').read_text('utf8'))
assert set(rules)==set(core._SERVICE_RULES_REQUIRED) and len(rules)==12
assert len(set(rules.values()))==12
for category in names:
    prompt=core.build_prompt(category)
    rule=core.service_rule(category)
    assert rule in prompt
    assert prompt.count('【类别取证】')==1
    assert prompt.endswith(screening.output_template())
    assert core.prompt_sha(category)==hashlib.sha256(prompt.encode()).hexdigest()[:16]
    for duplicate in ('service_relevance','service_process','people_summary','staff_presence',
                      'observable_changes','rehabilitation_evidence','visual_screening_status',
                      'potential_flags','human_review_recommendation'):
        assert duplicate not in prompt,(category,duplicate)

cases=[
 ('上门探访（社区居家）','有明确服务证据','暂未发现明显疑点','同一门口'),
 ('代购（社区居家）','有部分服务线索','发现疑点，建议人工复核','交接'),
 ('信息采集（社区居家）','未见服务相关线索','证据不足','本次采集'),
 ('健康监测（社区居家）','有明确服务证据','暂未发现明显疑点','袖带'),
 ('全日托养（社区养老）','有明确服务证据','暂未发现明显疑点','托养'),
 ('其他服务（社区养老）','仅有弱关联线索','证据不足','不编造'),
 ('助洁服务（社区居家）','有明确服务证据','暂未发现明显疑点','日常晾晒'),
 ('区补清洁卫生服务','有明确服务证据','暂未发现明显疑点','区补是订单属性'),
 ('康复护理（社区养老）','有明确服务证据','暂未发现明显疑点','护理用品'),
 ('日间托养（社区养老）','有明确服务证据','暂未发现明显疑点','日间照料'),
 ('清洁卫生服务','仅有弱关联线索','证据不足','扫帚'),
 ('高层建筑玻璃清洁','有明确服务证据','暂未发现明显疑点','窗槽'),
]
for category,level,status,term in cases:
    assert term in core.build_prompt(category),(category,term)
    d=v7_example()
    d['service_assessment'].update(level=level,basis='合成类别线索',photo_ids=[] if level=='未见服务相关线索' else ['开始第1张'])
    d['review_summary'].update(status=status,findings=[],evidence_gaps=[],
        recommendation='',recommendation_reference=None)
    if status=='发现疑点，建议人工复核':
        d['review_summary'].update(findings=[dict(type='合成疑点',
            photo_evidence=['开始第1张'],objective_basis='订单线索与交接内容不一致。',confidence='中')])
    elif status=='证据不足':
        d['review_summary'].update(evidence_gaps=['缺少明确的本次服务关联。'],
            recommendation='请补充本次服务关联材料。',
            recommendation_reference=dict(kind='补充材料',photo_ids=[]))
    assert not screening.validate(d,{'开始':1,'结束':1},aligned=True),(category,screening.validate(d,{'开始':1,'结束':1},aligned=True))
    view=dict(processing='已审核',result_format='分项结果',visual_status=status,
              process_status=level,completion_status='无法核验全程')
    assert home.display_band(view)=={'暂未发现明显疑点':'clear','发现疑点，建议人工复核':'issue','证据不足':'limited'}[status]
    print('PASS',category,level,status)

assert core.build_prompt('上门探访\\n特殊指令')==core.build_prompt('')
assert core.build_prompt('未分类')==core.build_prompt('')
assert core.build_prompt('高层玻璃清洁')==core.build_prompt('高层建筑玻璃清洁')
assert core.build_prompt('清洁')==core.build_prompt('清洁卫生服务')
assert core.recipe_label('代购',dict(source='manual',prompt_sha=core.prompt_sha('代购')))=='R3-统一'
assert core.category_version('代购',dict(source='manual',prompt_sha=core.prompt_sha('代购')))
assert not core.category_version('代购',dict(source='initial',prompt_sha=core.prompt_sha('代购')))
print('PASS 12 unique service rules, aliases, single common prompt, and version fingerprint')
