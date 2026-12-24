from pathlib import Path
import tempfile,sys,json,subprocess
from contextlib import nullcontext
here=Path(__file__).resolve().parent
live=Path(__file__).resolve().parents[1]
src=live
sys.path[:0]=[str(src),str(live)]
from audit import home_summary as h
from test_support import TemporaryDirectory
counts=h.Counts()
counts.add({'processing':'未审核'},True)
c=counts.values
with TemporaryDirectory(dir=here) as d:
    for label,reply in [('transport',None),('json','{'),('format','{}'),('validation',json.dumps({'sentences':[{'key':'订单总数','text':'本批共有9笔订单。'}]}))]:
        calls=[]
        def send(*args):
            calls.append(1)
            if reply is None:raise TimeoutError('SECRET')
            return reply
        path=Path(d)/label
        now=[99999]
        runner=h.Hourly(path,lambda:c,send=send,lane=lambda:nullcontext(True),idle=lambda:True,clock=lambda:now[0])
        runner.step()
        now[0]+=3700
        runner.step()
        assert len(calls)==1 and runner.view(c)['state']=='unavailable' and not runner.view(c)['text']
        assert 'SECRET' not in path.read_text('utf8')
        assert json.loads(path.read_text('utf8'))['rows'][h.fingerprint(c)]['reason']==label
    out=h.validate(json.dumps({'sentences':[{'key':'订单总数','text':'本批材料仍待核实。'},{'key':'待人工复核','text':'建议先核对证据。'}]}),c)
    assert out=='本批材料仍待核实。建议先核对证据。'
    print('PASS summary failure categories, no secrets, no resend, continuous paragraph')
html=(src/'index.html').read_text('utf8')
js=html.split('<script>')[-1].split('</script>')[0]
subprocess.run(['node','--check','-'],input=js.encode(),check=True)
snippet=js[js.index('function showHomeSummary'):js.index('let homeListRenderSerial')]
jscheck="""const nodes={};const document={getElementById(k){return nodes[k]??={dataset:{}}}};let homeSummaryLatest={request:-1};const summaryDate=()=>null;""" +snippet+"""
const c={'订单总数':4,'AI已审':2,'待人工复核':3,'待复核疑点':1,'有明确疑点':1,'证据不足':1,'暂未发现疑点':0,'旧口径':0,'暂未归类':0};
const assert=require('node:assert');
showHomeSummary({state:'ready',aggregate_hash:'a',text:'old'},1,c);
showHomeSummary({state:'unavailable',aggregate_hash:'b'},2,c);
showHomeSummary({state:'ready',aggregate_hash:'a',text:'old'},1,c);
assert(!nodes.homeAnalysisTiming.textContent.includes('统计') && nodes.homeAnalysisText.textContent.includes('暂不可用') && !nodes.homeAnalysisText.textContent.includes('old'));
showHomeSummary({state:'ready',aggregate_hash:'b',text:'new'},3,c);
assert(!nodes.homeAnalysisTiming.textContent.includes('统计') && nodes.homeAnalysisText.textContent==='new');
"""
subprocess.run(['node','-'],input=jscheck.encode(),check=True)
print('PASS stale UI response suppressed and no count repetition')
