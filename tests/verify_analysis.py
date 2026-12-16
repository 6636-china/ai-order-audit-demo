from pathlib import Path
import sys,json
here=Path(__file__).resolve().parent
sys.path[:0]=[str(here.parent),str(here)]
import home_summary as h
x=h.Counts()
for action in ['仅见人员或工具','可见部分操作']:
    x.add(dict(processing='已审核',result_format='分项结果',visual_status='证据不足',service_status='有部分服务证据',process_status=action,completion_status='无法核验全程',scene_status='无法确认',category='SECRET',note='SECRET'),True)
payload=h.payload(x.values)
assert 'SECRET' not in json.dumps(payload)
assert all(type(n) is int for n in json.loads(payload['messages'][1]['content']).values())
assert x.values['证据不足且仅见人员或工具']==x.values['证据不足但可见操作']==1
def reply(*pairs):return json.dumps(dict(sentences=[dict(key=k,text=v) for k,v in pairs]))
good=reply(('证据不足且仅见人员或工具','人员和工具入镜只能说明现场条件，建议核对服务对象与实际操作的关联。'),('证据不足但可见操作','已有操作画面的订单可先核对现有片段，针对尚未覆盖的环节补证。'))
assert len(h.validate(good,x.values).splitlines())==1
for bad in ['本批共2笔订单。','共有两笔订单。','已完成全部服务。','服务均合格。','员工故意伪造证据。','证据不足。']:
    try:h.validate(reply(('订单总数',bad)),x.values)
    except ValueError:pass
    else:raise AssertionError(bad)
assert '准确阿拉伯数字' not in h.PROMPT and '不要报数' in h.PROMPT
print('PASS qualitative insight, numeric-only inputs, no re-counting or ungrounded claims')

html=(here.parent/'index.html').read_text('utf8')
assert 'line-clamp: 3' not in html and 'id="homeAnalysisText" role="status"' in html
try:h.validate(reply(('证据不足','请核对'+'资料'*36+'。')),x.values)
except ValueError:pass
else:raise AssertionError('overlength')
