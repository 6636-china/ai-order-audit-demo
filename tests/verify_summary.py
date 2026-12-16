"""Standalone regression. All transports mocked; no real order material, endpoint, or queue."""
import sys, json, hashlib, time, tempfile, threading, itertools, subprocess, base64
from unittest.mock import patch
from contextlib import nullcontext
from pathlib import Path
stage=Path(__file__).resolve().parent
app=stage.parent

sys.path[:0]=[str(app)]

import home_summary as h
from test_support import TemporaryDirectory
import app as demo
from types import SimpleNamespace
def make_row(**kwargs):
    return dict(dict(processing='已审核',audit_state='已审核',result_format='分项结果',
        visual_status='暂未发现明显疑点',service_status='有直接服务证据',
        process_status='可见具体服务操作',completion_status='无法核验全程',
        category='SECRET',order_id='SECRET',note='SECRET',address='SECRET'),**kwargs)
def tally(rows):
    x=h.Counts()
    for r in rows:x.add(r,not bool(r.get('review')))
    return x.values
def output(key,text):
    return json.dumps({'sentences':[{'key':key,'text':text}]},ensure_ascii=False)
def parity():
    html=(app/'index.html').read_text('utf8')
    src=html[html.index('const HOME_RESULT_LABELS'):html.index('function evidenceOverview')]
    rows=[make_row(result_format=f,visual_status=v,service_status=s,process_status=p,completion_status=c)
       for f,v,s,p,c in itertools.product(['分项结果','旧版结果','?'],[*h.VISUAL,'?'],[*h.EVIDENCE,'?'],[*h.PROCESS,'?'],[*h.COMPLETE,'?'])]
    rows+=[make_row(audit_state=k,processing=k) for k in ('未审核','等待材料','审核失败','排队中','执行中')]
    for row in rows:row['display_band']=h.display_band(row)
    code=src+'''const rows=JSON.parse(require('fs').readFileSync(0,'utf8'));process.stdout.write(JSON.stringify(rows.map(o=>{const b=homeAuditTotals([o]);return [b.issue,b.limited,b.clear,b.legacy,b.ungrouped,...b.evidence.values()]})))'''
    js=subprocess.run(['node','-e',code],input=json.dumps(rows).encode(),capture_output=True,check=True)
    keys=['有明确疑点','证据不足','暂未发现疑点','旧口径','暂未归类',*h.EVIDENCE]
    expected=json.loads(js.stdout)
    for row,exp in zip(rows,expected,strict=True):
        counts=tally([row])
        assert [counts[k] for k in keys]==exp
    print('Current frontend parity',len(rows))
parity()
A=tally([make_row(visual_status='发现疑点，建议人工复核')])
B=tally([make_row(result_format='旧版结果')])
C=tally([make_row(review={'status':'SECRET'})])
oldmsg='旧口径未单列服务过程和全程依据，建议对照原始记录。'
good=output('待复核疑点','疑点应先核对照片中的具体线索。')
assert A['待复核疑点']==1 and C['待人工复核']==0
assert 'SECRET' not in json.dumps(h.payload(A),ensure_ascii=False)
for invalid in (dict(A,remark=1), dict(A,旧口径='0'), dict(A,旧口径=1),dict(A,订单总数=-1),dict(A,待复核疑点=True)):
    try:h.payload(invalid)
    except ValueError:pass
    else:raise AssertionError(invalid.keys())
for bad in ['{}','BAD',output('错误','1笔未归类，建议查看记录。'),output('待复核疑点','2笔疑点待复核，请核对。'),
            output('待复核疑点','1笔疑点待复核，已确认服务完成。'),output('待复核疑点','1笔疑点，确认造假。'),output('待复核疑点','1笔疑点待复核，环比上升。')]:
    try:h.validate(bad,A)
    except ValueError:pass
    else:raise AssertionError('unsafe summary')
assert h.validate(good,A).startswith('疑点')
with TemporaryDirectory(dir=stage) as d:
    cache=Path(d)/'cache.json'
    now=[1_700_000_000.0]; work=[A]; blocked=[True]; held=[False]; runs=[]
    def send(counts,guard):
        assert guard()
        runs.append(counts)
        if counts==C:raise TimeoutError()
        return good if counts==A else output('旧口径',oldmsg)
    def build():
        return h.Hourly(cache,lambda:work[0].copy(),send=send,idle=lambda:not blocked[0],lane=lambda:nullcontext(not held[0]),clock=lambda:now[0])
    service=build()
    assert service.view(tally([]))['state']=='empty'
    assert service.view(A)['state']=='pending'
    service.step()
    assert not runs
    blocked[0]=False;held[0]=True;service.step();assert not runs
    held[0]=False;service.step()
    assert service.view(A)['state']=='ready' and len(runs)==1
    work[0]=B; now[0]+=1;service=build()
    for i in range(64):
        v=service.view(B);assert v['state']=='pending' and not v['text'] and v['next_due_at']
        service.step()
    assert len(runs)==1
    now[0]+=3598;service.step();assert len(runs)==1
    now[0]+=1;service.step();assert len(runs)==2 and service.view(B)['text']==oldmsg
    now[0]+=3600;service.step();assert len(runs)==2
    work[0]=C;now[0]+=3600;service.step()
    assert len(runs)==3 and service.view(C)['state']=='unavailable' and not service.view(C)['text']
    now[0]+=3600;service=build();service.step();assert len(runs)==3
    work[0]=A;service.step();assert len(runs)==3 and service.view(A)['state']=='ready'
    assert not any(key in cache.read_text('utf8') for key in ('SECRET','Bearer','http'))
    print('Hourly debounce / 64 refreshes / restart / empty / lane contention / failure / identical reuse PASS')
    cache=Path(d)/'inflight.json'
    stop=threading.Event(); entered=threading.Event()
    def slow(counts,guard):
        assert guard()
        entered.set();stop.wait(2);return good
    e=h.Hourly(cache,lambda:work[0],send=slow,idle=lambda:True,lane=lambda:nullcontext(True),clock=lambda:now[0])
    t=threading.Thread(target=e.step);t.start();assert entered.wait(1)
    work[0]=B
    v=e.view(B);assert v['state']=='pending' and not v['text']
    stop.set();t.join()
    assert not e.view(B)['text']
    print('Slow response stays detached from current hash PASS')
assert any(r.path=='/api/home-summary' and r.methods=={'GET'} for r in demo.app.routes)
print('GET-only interface PASS')

# Exercise both routes against synthetic proof-only view and in-memory mocks.
with patch.object(demo,'_overview',return_value=({'total':1},SimpleNamespace(values=A,local={}))),patch.object(demo,'_home',e):
    assert demo.stats()['home_summary']==demo.home_summary_status()
    print('Shared stats and GET snapshot PASS')
