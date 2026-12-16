from pathlib import Path
import sys,json,subprocess,itertools
here=Path(__file__).resolve().parent
live=here.parent
sys.path[:0]=[str(live),str(here)]
import home_summary as h,app
rows=[]
for f,v,p,c in itertools.product(['分项结果','旧版结果','?'],[*h.VISUAL,'?'],[*h.PROCESS,'?'],[*h.COMPLETE,'?']):
    row=dict(order_id='mock',processing='已审核',audit_state='已审核',result_format=f,
             visual_status=v,process_status=p,completion_status=c,scene_status='无法确认')
    counts=h.Counts();counts.add(row,True)
    rows.append(row)
for row in rows:
    row['display_band']=h.display_band(row)
    if row['result_format']=='分项结果' and row['process_status'] in h.PROCESS and row['completion_status'] in h.COMPLETE and row['visual_status'] in h.VISUAL:
        expected='issue' if row['visual_status']==h.VISUAL[1] else ('clear' if row['visual_status']==h.VISUAL[0] else 'limited')
        assert row['display_band']==expected
for state in ['审核失败','未审核','执行中','远端状态待核','回传待取']:
    row=dict(rows[0],processing=state,audit_state=state)
    assert h.display_band(row) is None
html=(live/'index.html').read_text('utf8')
assert "esc(review.note || '')" in html
assert "has_historical_review" in html
assert "archive_integrity_missing" in html
assert "['limited', '证据不足，待人工核实']" in html
assert "? '未分类' : raw.trim()" in html
assert "version_no: detail.current_version_no" in html
assert "function legacyAiSection(" in html and "function aiSection(ai)" in html
assert "service_status" not in html and "homeEvidenceTitle" not in html
js=html[html.index('const HOME_RESULT_LABELS'):html.index('function summaryBadges')]
js+="""
const esc=String,auditBadge=String;
const rows=JSON.parse(require('fs').readFileSync(0,'utf8'));
const assert=require('node:assert');
for(const row of rows){
 const totals=homeAuditTotals([row]),band=auditRowBand(row);
 assert.strictEqual(band,row.display_band);
 if(!band)continue;
 assert.strictEqual(totals[band],1);
 assert(orderAuditBadge(row).includes(ORDER_AI_LABEL[band]));
}
"""
subprocess.run(['node','-e',js],input=json.dumps(rows).encode(),check=True)
print('PASS list, filter and dashboard parity',len(rows))
