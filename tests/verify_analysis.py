from pathlib import Path
import sys,json
here=Path(__file__).resolve().parent
sys.path[:0]=[str(here.parent),str(here)]
from audit import home_summary as h
x=h.Counts()
for action in ['有部分服务线索','仅有弱关联线索']:
    x.add(dict(processing='已审核',result_format='分项结果',visual_status='证据不足',
        process_status=action,completion_status='无法核验全程',scene_status='无法确认',
        category='SECRET',note='SECRET'),True)
payload=h.payload(x.values)
assert 'SECRET' not in json.dumps(payload)
assert all(type(n) is int for n in json.loads(payload['messages'][1]['content']).values())
assert x.values['证据不足且有部分服务线索']==x.values['证据不足且仅有弱关联线索']==1
def reply(*pairs):return json.dumps(dict(sentences=[dict(key=k,text=v) for k,v in pairs]))
good=reply(('证据不足且有部分服务线索','已有部分服务线索，但仍需核对未覆盖的关键环节。'),
           ('证据不足且仅有弱关联线索','现有照片只有一般现场线索，建议核对与本单任务的直接联系。'))
assert len(h.validate(good,x.values).splitlines())==1
for bad in ['本批共2笔订单。','共有两笔订单。','已完成全部服务。','服务均合格。','员工故意伪造证据。','证据不足。']:
    try:h.validate(reply(('订单总数',bad)),x.values)
    except ValueError:pass
    else:raise AssertionError(bad)
assert '不要报数' in h.PROMPT and '部分服务线索' in h.PROMPT
html=(here.parent/'index.html').read_text('utf8')
assert 'line-clamp: 3' not in html and 'id="homeAnalysisText" role="status"' in html
try:h.validate(reply(('证据不足','请核对'+'资料'*36+'。')),x.values)
except ValueError:pass
else:raise AssertionError('overlength')
print('PASS qualitative insight, anonymized counts, no re-counting or ungrounded claims')
