"""Model output contract. Keep facts single-sourced and validate only structure and references."""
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

VERSION='audit.v7'
PRESENCE=('有','无','无法判断')
AGE=('疑似有','未观察到','无法判断')
FACE=('正脸清晰','侧脸或局部','背脸','不可辨认','未见人脸')
IDENTITY=('无法验证',)
SERVICE=('有明确服务证据','有部分服务线索','仅有弱关联线索','未见服务相关线索','无法判断')
COMPLETION=('有全程核验依据','无法核验全程')
SCENE=('同一可识别区域','可能同一住所','存在明显场景差异','无法确认')
CHANGE=('明确可比变化','局部变化','缺乏直接对照','无法判断')
AUTH=('发现可见篡改迹象','未见可见篡改迹象','无法判断')
VISUAL=('暂未发现明显疑点','发现疑点，建议人工复核','证据不足')
CONFIDENCE=('高','中','低')
KIND=('补充材料','照片观察')
ID='有效图号'
TXT='文字'
FIELDS={
    'schema_version':(VERSION,),
    'photo_observations':[{
        'stage':('开始','结束'),'photo_id':ID,'people_visible':PRESENCE,
        'suspected_older_adult':AGE,'face_visibility':FACE,'staff_visible':PRESENCE,
        'visible_facts':[TXT]}],
    'elder_identity':{'status':IDENTITY,'basis':TXT},
    'service_assessment':{
        'level':SERVICE,'basis':TXT,'photo_ids':[ID],
        'completion':{'level':COMPLETION,'basis':TXT,'photo_ids':[ID]}},
    'scene_assessment':{
        'relation_level':SCENE,'change_level':CHANGE,'visual_anchors':[TXT],
        'comparisons':[TXT],'basis':TXT,'photo_ids':[ID]},
    'photo_authenticity':{'status':AUTH,'basis':TXT,'photo_ids':[ID]},
    'review_summary':{
        'status':VISUAL,
        'findings':[{'type':TXT,'photo_evidence':[ID],'objective_basis':TXT,'confidence':CONFIDENCE}],
        'evidence_gaps':[TXT],'recommendation':TXT,
        'recommendation_reference':{'kind':KIND,'photo_ids':[ID]}},
}
NULLABLE_PATHS={'.review_summary.recommendation_reference'}
EMPTY_ALLOWED_PATHS={'.review_summary.recommendation'}

def output_template():
    def build(node):
        if isinstance(node,dict): return {k:build(v) for k,v in node.items()}
        if isinstance(node,list): return [build(node[0])]
        if isinstance(node,tuple): return '/'.join(node)
        return node
    data=build(FIELDS)
    data['review_summary']['recommendation']=''
    data['review_summary']['recommendation_reference']=None
    return json.dumps(data,ensure_ascii=False,separators=(',',':'))

def check_shape(spec,value,known,path=''):
    if path in NULLABLE_PATHS and value is None:
        return
    if isinstance(spec,dict):
        if not isinstance(value,dict):
            raise ValueError(path+' 必须是对象')
        missing=spec.keys()-value.keys()
        if missing: raise ValueError('缺少字段：'+path+'.'+sorted(missing)[0])
        if value.keys()-spec.keys(): raise ValueError(path+' 含未约定字段')
        for k,v in value.items():
            check_shape(spec[k],v,known,path+'.'+k)
    elif isinstance(spec,list):
        if not isinstance(value,list): raise ValueError(path+' 必须是数组')
        for i,v in enumerate(value): check_shape(spec[0],v,known,path+'['+str(i)+']')
    elif spec==ID:
        if not text(value) or value not in known:
            raise ValueError(path+' 引用了输入清单外的图号')
    elif spec==TXT:
        if not isinstance(value,str) or (not text(value) and path not in EMPTY_ALLOWED_PATHS):
            raise ValueError(path+' 需要非空字符串')
    elif isinstance(spec,tuple):
        if not text(value) or value not in spec:
            raise ValueError(path+' 不在约定选项内')

def validate(raw,counts,*,aligned=False):
    if any(type(obj(counts).get(stage)) is not int or counts[stage]<1 for stage in ('开始','结束')):
        return ['缺少开始或结束照片数量']
    known={f'{stage}第{i+1}张':stage for stage in ('开始','结束') for i in range(counts[stage])}
    try:
        check_shape(FIELDS,raw,known)
    except ValueError as exc:
        return [str(exc)]
    obs=raw['photo_observations']
    if len(obs)!=len(known) or {o['photo_id']:o['stage'] for o in obs}!=known:
        return ['逐图观察必须完整覆盖每张输入，图号与阶段一一对应']
    errors=[]
    def unique_refs(label,refs):
        if len(refs)!=len(set(refs)):
            errors.append(label+' 图号不得重复')
    def unique_items(label,items):
        if len(items)!=len(set(items)):
            errors.append(label+' 不得重复')
    def require_refs(label,refs):
        if not refs: errors.append(label+' 缺少有效图号')
    def has_finding(ids):
        target=set(ids)
        return bool(target) and any(target.issubset(set(f['photo_evidence'])) for f in raw['review_summary']['findings'])
    for item in obs:
        unique_items('逐图可见事实',item['visible_facts'])
    scene=raw['scene_assessment']
    unique_items('场景固定参照',scene['visual_anchors'])
    unique_items('场景变化描述',scene['comparisons'])
    unique_items('证据缺口',raw['review_summary']['evidence_gaps'])
    service=raw['service_assessment']
    unique_refs('服务证据',service['photo_ids'])
    unique_refs('全程核验依据',service['completion']['photo_ids'])
    unique_refs('场景对照',raw['scene_assessment']['photo_ids'])
    unique_refs('篡改迹象',raw['photo_authenticity']['photo_ids'])
    for f in raw['review_summary']['findings']:
        unique_refs('疑点',f['photo_evidence'])
    ref_check=raw['review_summary']['recommendation_reference']
    if ref_check:
        unique_refs('复核建议',ref_check['photo_ids'])
    if service['level'] in ('有明确服务证据','有部分服务线索','仅有弱关联线索'):
        require_refs('服务证据',service['photo_ids'])
    if service['completion']['level']=='有全程核验依据':
        require_refs('全程核验依据',service['completion']['photo_ids'])
    scene=raw['scene_assessment']
    if scene['relation_level'] in ('同一可识别区域','可能同一住所','存在明显场景差异'):
        pair=scene['photo_ids']
        if not scene['visual_anchors'] or {known[ref] for ref in pair}!={'开始','结束'}:
            errors.append('场景关系判断须有固定锚点及开始、结束照片依据')
        if scene['relation_level']=='存在明显场景差异' and not has_finding(pair):
            errors.append('明显场景差异必须有对应人工复核疑点')
    if scene['change_level'] in ('明确可比变化','局部变化'):
        pair=scene['photo_ids']
        if not pair or {known[ref] for ref in pair}!={'开始','结束'}:
            errors.append('前后变化须有开始、结束照片依据')
    auth=raw['photo_authenticity']
    if auth['status']=='发现可见篡改迹象':
        require_refs('可见篡改迹象',auth['photo_ids'])
        if not has_finding(auth['photo_ids']):
            errors.append('可见篡改迹象必须有对应人工复核疑点')
    review=raw['review_summary']
    issue=review['status']=='发现疑点，建议人工复核'
    if issue!=bool(review['findings']):
        errors.append('综合结论与疑点列表不一致')
    for f in review['findings']:
        require_refs('疑点',f['photo_evidence'])
    if review['status']=='暂未发现明显疑点' and service['level']!='有明确服务证据':
        errors.append('未发现明显疑点须有明确服务证据')
    if review['status']=='证据不足' and service['level']=='有明确服务证据':
        errors.append('已有明确服务证据且无疑点时，不应判为证据不足')
    ref=review['recommendation_reference']
    recommendation=review['recommendation']
    if recommendation and ref is None:
        errors.append('非空建议必须声明对应依据类型')
    if not recommendation and ref is not None:
        errors.append('无建议时 recommendation_reference 必须为 null')
    if ref and ref['kind']=='照片观察':
        require_refs('照片观察建议',ref['photo_ids'])
    if ref and ref['kind']=='补充材料' and ref['photo_ids']:
        errors.append('纯补充材料建议的 photo_ids 应为空')
    if aligned:
        # Aligned mode enforces cross-field relationships without grading free-text prose.
        if review['status']=='暂未发现明显疑点' and review['findings']:
            errors.append('正常结论不能同时包含疑点')
        if review['status']=='证据不足' and review['findings']:
            errors.append('证据不足不能同时包含异常疑点')
        if auth['status']=='发现可见篡改迹象' and not has_finding(auth['photo_ids']):
            errors.append('篡改迹象缺少对应 finding')
    return errors
