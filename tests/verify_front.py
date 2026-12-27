from pathlib import Path
import sys,json,subprocess,itertools
here=Path(__file__).resolve().parent
live=here.parent
sys.path[:0]=[str(live),str(here)]
from audit import home_summary as h
import app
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
assert "function legacyAiSection(" in html and "function aiSection(ai, rule = '')" in html
assert "service_status" not in html and "homeEvidenceTitle" not in html
home_markup=html[html.index('async function renderHome()'):html.index('// Display grouping only')]
home_start=home_markup.index('<div class="home-bottom">')
analysis_start=home_markup.index('<section id="homeAnalysis" class="home-analysis"')
priority_start=home_markup.index('id="homeReviewPreview"')
analysis_close=home_markup.index('</section>',analysis_start)
visual_close=home_markup.index('</section>',analysis_close+len('</section>'))
visual_start=home_markup.index('<section class="card" aria-labelledby="homeVisualTitle">')
assert home_start < visual_start < analysis_start < analysis_close < visual_close < priority_start
assert home_markup.count('id="homeAnalysis"')==1
assert 'AI 全部订单分析' in home_markup[analysis_start:analysis_close]
assert 'grid-template-columns: 112px 128px minmax(0, 1fr)' in html
assert 'white-space: nowrap; }' in html[html.index('.analysis-status-label'):html.index('.analysis-status-detail')]
assert 'height: calc(100dvh - 34px); min-height: 0; }' in html
assert html.count('main:has(> .home-screen)') == 1
assert '.history-preview :is(.sidebar-tools' not in html
assert 'category-grid { flex: 1 1 0; min-height: 0; overflow: auto;' in html
assert 'home-review-preview h3 { margin: 0 0 8px; font-size: 20px;' in html
assert 'home-review-preview:not([hidden]) { display: flex; flex: 1 1 0;' in html
assert 'class="priority-table"' in html and '<thead><tr><th>订单编号</th>' in html
assert '.home-review-preview .priority-table th, .home-review-preview .priority-table td { padding: 8px 10px; border: 0;' in html
assert 'text-align: center;' in html.split('.home-review-preview .priority-table th {', 1)[1].split('}', 1)[0]
assert '.home-review-preview .priority-scroll::-webkit-scrollbar { display: none; }' in html
assert '.orders-screen #tableWrap table { table-layout: fixed; min-width: 880px; border-collapse: separate;' in html
assert '.orders-screen #tableWrap thead th { text-align: center; }' in html
assert '.orders-screen .filter-heading .toolbar .btn[hidden] { display: none !important; }' in html
assert 'id="deleteSelect"' not in html and 'id="deleteConfirm"' in html
assert 'id="checkAll"' in html and "批量删除" in html
assert "${deletedMode ? '<th>操作</th>' : ''}" in html
assert 'id="batchMode"' in html and '批量操作' in html and 'id="selectionTitle"' in html
assert '确认将选中的 ${ids.length} 笔订单移入回收站' in html
assert 'button[data-order-restore]' in html and "'/api/orders/' + encodeURIComponent(id) + '/soft-delete'" in html
assert "data-cancel-job=\"${j.id}\"" in html
assert 'border-left: 1px solid #dce3ec' not in html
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
job_js = html[html.index('function jobRow('):html.index('async function refreshTaskTab(')]
subprocess.run(['node', '-e', job_js + """
const assert = require('node:assert'), esc = String, stateBadge = String, bridgeHold = () => false, SOURCE_LABEL = {};
const job = {id:1, order_id:'TEST', state:'queued', direct_retry:true};
assert(jobRow(job,0,'live').includes('data-cancel-job'));
assert(jobRow(job,0,'completed').includes('data-retry-direct'));
assert(!jobRow(job,0,'completed').includes('data-cancel-job'));
assert(!jobRow(job,0,'archive').includes('<button'));
"""], check=True)
print('PASS list, filter and dashboard parity',len(rows))
