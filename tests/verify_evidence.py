"""离线检查类别提示、模拟回执与展示口径，不调用模型。"""
from pathlib import Path
import sys, hashlib, json, subprocess
here=Path(__file__).resolve().parent
live=Path(__file__).resolve().parents[1]
src=live
sys.path[:0]=[str(src),str(live),str(here)]
import audit_core as core, screening, contract_fixture
cases=[
 ('上门探访（社区居家）','同一门口前后照且老人入镜','有部分服务证据','仅见人员或工具','证据不足','同一门口'),
 ('上门探访','只有协议没有到访现场','缺少关键服务证据','未见对应操作','证据不足','仅有协议'),
 ('区补清洁卫生服务','手持布接触桌面擦拭','有直接服务证据','可见具体服务操作','暂未发现明显疑点','订单实际写明的清洁范围'),
 ('助洁服务（社区居家）','仅站在工具旁','缺少关键服务证据','仅见人员或工具','证据不足','站在工具旁'),
 ('康复护理（社区养老）','协助老人屈伸训练','有直接服务证据','可见具体服务操作','暂未发现明显疑点','使用后的状态'),
 ('康复护理','仅见康复器材','缺少关键服务证据','仅见人员或工具','证据不足','闲放'),
]
bands=[]
for category,scene,level,proc,visual,anchor in cases:
    prompt=core.build_prompt(category)
    assert anchor in prompt, (category,anchor)
    assert '可同时是' not in prompt and prompt.endswith(screening.output_template())
    assert core.prompt_sha(category)==hashlib.sha256(prompt.encode()).hexdigest()[:16]
    assert '不得将示例中的多个要素机械转化为必备条件' in prompt
    d=contract_fixture.example()
    for obs in d['photo_observations']:
        obs.update(evidence=[scene],scene_description=[scene])
    d['service_process']=dict(level=proc,observations=[dict(photo_id='开始第1张',action=scene)] if proc.startswith('可见') else [])
    d['service_evidence_sufficiency']=dict(level=level,basis=scene,photo_ids=['开始第1张','结束第1张'] if level.startswith('有') else [])
    d['visual_screening_status']=visual
    d['evidence_gaps']=[] if visual!='证据不足' else ['关键材料不足']
    d['human_review_recommendation']=''
    d['recommendation_reference']=None
    raw=json.dumps(d)
    assert not core.validate_round4(d,{'开始':1,'结束':1}) and raw==json.dumps(d)
    bands.append(['分项结果',visual,level,proc,'无法核验全程'])
    print('fixture',category,scene,level,visual)
for key,term in [('高层建筑玻璃清洁','玻璃'),('清洁卫生服务','处理结果'),('日间托养','自然参与'),('全日托养（社区养老）','覆盖范围'),('信息采集','本次采集'),('健康监测','读数'),('代购','交付'),('其他服务','不编造'),('未分类','不编造')]:
    assert term in core.build_prompt(key), key
assert core.build_prompt('上门探访\n特殊指令')==core.build_prompt('')
assert len({core.prompt_sha(k) for k in ['上门探访','康复护理','清洁卫生服务','高层建筑玻璃清洁','信息采集','健康监测','全日托养','代购','其他服务']})==9
import home_summary as h
assert [h.display_band(dict(processing='已审核',result_format=f,visual_status=v,service_status=s,process_status=p,completion_status=c)) for f,v,s,p,c in bands]==['limited','limited','clear','limited','clear','limited']
print('PASS evidence scenarios')
