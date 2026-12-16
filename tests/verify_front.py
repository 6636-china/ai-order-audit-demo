from pathlib import Path
import sys,json,subprocess,itertools
here=Path(__file__).resolve().parent
live=Path(__file__).resolve().parents[1]
src=live
sys.path[:0]=[str(src),str(live)]
import home_summary as h,app
rows=[]
for f,v,s,p,c in itertools.product(['分项结果','旧版结果','?'],[*h.VISUAL,'?'],[*h.EVIDENCE,'?'],[*h.PROCESS,'?'],[*h.COMPLETE,'?']):
    row=dict(order_id='mock',processing='已审核',audit_state='已审核',result_format=f,visual_status=v,service_status=s,process_status=p,completion_status=c)
    counts=h.Counts()
    counts.add(row,True)
    if f=='分项结果' and p in h.PROCESS and c in h.COMPLETE and s=='有部分服务证据' and v=='暂未发现明显疑点':
        assert counts.values['证据不足']==1 and counts.values['暂未归类']==0
    rows.append(row)
assert hasattr(h,'display_band')
for row in rows:
    row['display_band']=h.display_band(row)
    if row['result_format']=='分项结果' and row['process_status'] in h.PROCESS and row['completion_status'] in h.COMPLETE and row['visual_status'] in h.VISUAL and row['service_status'] in h.EVIDENCE:
        expected='issue' if row['visual_status']==h.VISUAL[1] else ('clear' if row['service_status']==h.EVIDENCE[0] and row['visual_status']==h.VISUAL[0] else 'limited')
        assert row['display_band']==expected
for state in ['审核失败','未审核','执行中','远端状态待核','回传待取']:
    row=dict(rows[0],processing=state,audit_state=state)
    row['display_band']=h.display_band(row)
    assert row['display_band'] is None
    rows.append(row)
html=(src/'index.html').read_text('utf8')
assert "esc(review.note || '')" in html
assert "has_historical_review" in html
assert "archive_integrity_missing" in html
assert "['limited', '证据不足，待人工核实']" in html
assert "? '未分类' : raw.trim()" in html
assert "version_no: detail.current_version_no" in html
js=html[html.index('const HOME_RESULT_LABELS'):html.index('function evidenceOverview')]
js+=html[html.index('function resultBody('):html.index('function analysisBody(')]
js+="""
const esc=String,aiTone=()=>'',auditBadge=String;
const rows=JSON.parse(require('fs').readFileSync(0,'utf8'));
const assert=require('node:assert');
for(const row of rows){
 const totals=homeAuditTotals([row]),band=auditRowBand(row);
 assert.strictEqual(band,row.display_band);
 if(!band)continue;
 assert.strictEqual(totals[band],1);
 assert(orderAuditBadge(row).includes(ORDER_AI_LABEL[band]));
 const ai={visual_screening_status:row.visual_status,service_evidence_sufficiency:{level:row.service_status},service_process:{level:row.process_status},service_completion:{level:row.completion_status}};
 const body=resultBody({version:{status:'success'},screening:row,ai});
 assert(body.includes(ORDER_AI_LABEL[band]));
 if(band==='limited')assert(!body.includes('ai-clear'));
}
"""
subprocess.run(['node','-e',js],input=json.dumps(rows).encode(),check=True)
print('PASS list, filter, detail and dashboard',len(rows))
