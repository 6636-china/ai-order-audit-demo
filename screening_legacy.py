"""Model contract. Validate structure and IDs only. Never infer an audit decision from prose."""
from __future__ import annotations

import json

PUBLIC_STATES = {
    'queued':'排队中', 'running':'执行中', 'return_pending':'回传待取',
    'dispatch_unknown':'远端状态待核', 'waiting_material':'等待材料',
}

def text(x):
    return x.strip() if isinstance(x,str) else ''

def obj(x):
    return x if isinstance(x,dict) else {}

VERSION='audit.v4'
PRESENCE=('有','无','无法判断')
AGE=('疑似有','未观察到','无法判断')
FACE=('正脸清晰','侧脸或局部','背脸','不可辨认','未见人脸')
IDENTITY=('无法验证',)  # No trusted reference portrait in this input contract.
ID='有效图号'
TXT='文字'
FIELDS={
    'schema_version':(VERSION,),
    'photo_observations':[{
        'stage':('开始','结束'),'photo_id':ID,'people_visible':PRESENCE,
        'suspected_older_adult':AGE,'face_visibility':FACE,
        'visible_activity':[TXT],'scene_description':[TXT],'evidence':[TXT]}],
    'service_process':{
        'level':('可见具体服务操作','可见部分操作','仅见人员或工具','未见对应操作','无法判断'),
        'observations':[{'photo_id':ID,'action':TXT}]},
    'service_evidence_sufficiency':{'level':('有直接服务证据','有部分服务证据','缺少关键服务证据','无法核验'),
                                    'basis':TXT,'photo_ids':[ID]},
    'service_completion':{'level':('有全程核验依据','无法核验全程'),'basis':TXT,'photo_ids':[ID]},
    'visual_screening_status':('暂未发现明显疑点','发现疑点，建议人工复核','证据不足'),
    'potential_flags':[{'type':TXT,'photo_evidence':[ID],'objective_basis':TXT,'confidence':('高','中','低')}],
    'evidence_gaps':[TXT],
    'human_review_recommendation':TXT,
    'recommendation_reference':{'kind':('补充材料','照片观察'),'photo_ids':[ID]},
    'elder_identity':{'status':IDENTITY,'basis':TXT,'photo_ids':[ID]},
    'service_relevance':{'level':('明显相关','部分相关','无法核验','明显矛盾'),'basis':TXT,'photo_ids':[ID],'visible_evidence':[TXT],'limitations':[TXT]},
    'photo_authenticity':{'status':('发现可见篡改迹象','未见可见篡改迹象','无法判断'),'basis':TXT,'photo_ids':[ID]},
    'scene_relation':{'level':('同一可识别区域','可能同一住所','存在明显场景差异','无法确认'),
                      'visual_anchors':[TXT],'evidence':[TXT],'photo_ids':[ID]},
    'people_summary':{'start_people_visible':PRESENCE,'end_people_visible':PRESENCE,
                      'start_suspected_older_adult':AGE,'end_suspected_older_adult':AGE,
                      'start_face_visibility':FACE,'end_face_visibility':FACE,'identity_comparison':IDENTITY},
    'staff_presence':{'start':PRESENCE,'end':PRESENCE,'interpretation':TXT},
    'observable_changes':{'level':('明确可比变化','局部变化','缺乏直接对照','无法判断'),'comparisons':[TXT]},
    'rehabilitation_evidence':{'visible_activities':[TXT],'visible_equipment':[TXT],'cannot_verify':[TXT]},
}
OPTIONAL={'human_review_recommendation','recommendation_reference'}

def output_template():
    def build(node):
        if isinstance(node,dict): return {k:build(v) for k,v in node.items()}
        if isinstance(node,list): return [build(node[0])]
        if isinstance(node,tuple): return '/'.join(node)
        return node
    return json.dumps(build(FIELDS),ensure_ascii=False,separators=(',',':'))

def check_shape(spec,value,known,path=''):
    if isinstance(spec,dict):
        if not isinstance(value,dict):
            raise ValueError(path+' 必须是对象')
        optional=OPTIONAL if not path else ({'photo_ids'} if path=='.elder_identity' else set())
        # Previous audit.v4 receipts have no separate relevance explanation or references.
        if path=='.service_relevance': optional={'basis','photo_ids'}
        missing=spec.keys()-value.keys()-optional
        if missing: raise ValueError('缺少字段：'+path+'.'+sorted(missing)[0])
        if value.keys()-spec.keys(): raise ValueError(path+' 含未约定字段')
        for k,v in value.items():
            if not path and k in optional and v is None: continue
            if k=='human_review_recommendation' and v=='': continue
            check_shape(spec[k],v,known,path+'.'+k)
    elif isinstance(spec,list):
        if not isinstance(value,list): raise ValueError(path+' 必须是数组')
        for i,v in enumerate(value):check_shape(spec[0],v,known,path+'['+str(i)+']')
    elif not text(value):
        raise ValueError(path+' 需要非空字符串')
    elif isinstance(spec,tuple) and value not in spec:
        raise ValueError(path+' 不在约定选项内')
    elif spec==ID and value not in known:
        raise ValueError(path+' 引用了输入清单外的图号')

def validate(raw,counts,*,aligned=False):
    if any(type(obj(counts).get(stage)) is not int or counts[stage]<1 for stage in ('开始','结束')):
        return ['缺少开始或结束照片数量']
    known={f'{stage}第{i+1}张':stage for stage in ('开始','结束') for i in range(counts[stage])}
    try:
        check_shape(FIELDS,raw,known)
    except ValueError as exc:
        return [str(exc)]
    identity_refs=raw['elder_identity'].get('photo_ids')
    if identity_refs is not None and (not identity_refs or len(set(identity_refs))!=len(identity_refs)):
        return ['老人身份的图号不得为空或重复']
    obs=raw['photo_observations']
    if len(obs)!=len(known) or {o['photo_id']:o['stage'] for o in obs}!=known:
        return ['逐图观察必须完整覆盖每张输入，图号与阶段一一对应']
    errors=[]
    def require_refs(label,refs):
        if not refs: errors.append(label+' 缺少有效图号')
    process=raw['service_process']
    if process['level'] in ('可见具体服务操作','可见部分操作'):
        require_refs('服务动作',process['observations'])
    if raw['visual_screening_status']=='发现疑点，建议人工复核':
        require_refs('视觉疑点',raw['potential_flags'])
    for f in raw['potential_flags']:
        require_refs('疑点',f['photo_evidence'])
    if raw['photo_authenticity']['status']=='发现可见篡改迹象':
        require_refs('可见迹象',raw['photo_authenticity']['photo_ids'])
    if raw['scene_relation']['level']=='存在明显场景差异':
        require_refs('场景差异',raw['scene_relation']['photo_ids'])
    if raw['service_completion']['level']=='有全程核验依据':
        require_refs('全程依据',raw['service_completion']['photo_ids'])
    if raw['service_evidence_sufficiency']['level'] in ('有直接服务证据','有部分服务证据'):
        require_refs('服务证据',raw['service_evidence_sufficiency']['photo_ids'])
    if aligned:
        # Validate relationships explicitly asserted by this model; never grade its prose.
        relevance,scene=raw['service_relevance'],raw['scene_relation']
        flags=raw['potential_flags']
        issue=raw['visual_screening_status']=='发现疑点，建议人工复核'
        if issue!=bool(flags):
            errors.append('视觉疑点和疑点列表不一致')
        if not issue and ((raw['visual_screening_status']=='暂未发现明显疑点') !=
                          (raw['service_evidence_sufficiency']['level']=='有直接服务证据')):
            errors.append('无独立冲突时的证据等级与视觉结论不一致')
        if not relevance.get('basis') or 'photo_ids' not in relevance:
            errors.append('缺少服务相关性的独立依据或图号字段')
        refs=relevance.get('photo_ids',[])
        if len(set(refs))!=len(refs):
            errors.append('服务相关性图号重复')
        if relevance['level']!='无法核验':
            require_refs('服务相关性',refs)
        if not scene['evidence']:
            errors.append('缺少场景判断依据')
        def cited(ids):
            return issue and any(set(ids).issubset(flag['photo_evidence']) for flag in flags)
        if relevance['level']=='明显矛盾' and not cited(refs):
            errors.append('相关性矛盾缺少对应图号的疑点')
        if scene['level']=='存在明显场景差异':
            pair=scene['photo_ids']
            if (not scene['visual_anchors'] or {known[ref] for ref in pair}!={'开始','结束'}
                    or not cited(pair)):
                errors.append('明显场景差异须有可比锚点、前后图号和对应疑点')
        if raw['photo_authenticity']['status']=='发现可见篡改迹象' and not cited(raw['photo_authenticity']['photo_ids']):
            errors.append('篡改迹象缺少对应图号的疑点')
    ref=raw.get('recommendation_reference')
    if raw.get('human_review_recommendation') and not ref:
        errors.append('非空建议应声明是材料补充还是照片观察')
    if ref and ref['kind']=='照片观察':
        require_refs('照片观察建议',ref['photo_ids'])
    return errors
