from pathlib import Path
import subprocess
here=Path(__file__).resolve().parent
html=(here.parent/'index.html').read_text('utf8')
start=html.index('function aiTone(')
end=html.index('function versionPanel(',start)
js=html[start:end]
matrix = r"""
const esc = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;');
const contract = {
 identity:[['无法验证','无法确认','calm']],
 scene:[['同一可识别区域','同一可识别区域','clear'],['可能同一住所','可能同一住所','partial'],['存在明显场景差异','存在明显场景差异','issue'],['无法确认','无法确认','calm']],
 serviceEvidence:[['有明确服务证据','有明确服务证据','clear'],['有部分服务线索','有部分服务线索','partial'],['仅有弱关联线索','仅有弱关联线索','partial'],['未见服务相关线索','未见服务相关线索','calm'],['无法判断','无法判断','calm']],
 authenticity:[['发现可见篡改迹象','发现可见篡改迹象','issue'],['未见可见篡改迹象','未见篡改现象','clear'],['无法判断','无法确认','calm']],
 evidence:[['有直接服务证据','有直接服务证据','calm'],['有部分服务证据','有部分服务证据','calm'],['缺少关键服务证据','缺少关键服务证据','calm'],['无法核验','无法确认','calm']],
 relevance:[['明显相关','明显相关','calm'],['部分相关','部分相关','calm'],['无法核验','无法确认','calm'],['明显矛盾','明显矛盾','calm']],
};
let good=0,bad=0;
for(const [field,values] of Object.entries(contract)){
 for(const [input,label,tone] of values){
  const got=aiPanelBadge(field,input,false);
  if(got!=='<span class="badge ai-'+tone+'">'+label+'</span>')throw Error(field+' typed display '+input);
  if(aiPanelBadge(field,input,true)!=='<span class="badge">'+label+'</span>')throw Error(field+' historical tone');
  good++;
 }
 for(const input of [null,'','constructor','<img src=x>','只是自由文字',' 已验证','暂未发现明显疑点','与字段无关','明显矛盾？']){
  if(aiPanelBadge(field,input,false)!=='<span class="badge ai-calm">未评估</span>')throw Error(field+' bad fallback');
  bad++;
 }
}
if(good!==21||bad!==54)throw Error('coverage '+good+'/'+bad);
"""
subprocess.run(['node','-'],input=(js+matrix).encode(),check=True)
assert 'AI 服务证据' not in html and 'homeEvidenceTitle' not in html
assert '场景关联' in html and '场景与前后变化' not in html and '服务证据' in html
# The current audit.v7 renderer must use the consolidated fields and labels.
# Historical audit.v4 rendering is intentionally read-only and keeps its original fields.
legacy_start = html.index('function legacyAiSection(')
current_start = html.index('function aiSection(', legacy_start)
current_end = html.index('function versionPanel(', current_start)
legacy_renderer = html[legacy_start:current_start]
current_renderer = html[current_start:current_end]

assert '服务相关性' in legacy_renderer
assert '人员与变化' in legacy_renderer
assert '康复护理证据' in legacy_renderer
assert 'service_relevance' in legacy_renderer
assert 'people_summary' in legacy_renderer
assert 'rehabilitation_evidence' in legacy_renderer

assert '服务相关性' not in current_renderer
assert '人员与变化' not in current_renderer
assert '康复护理证据' not in current_renderer
assert 'service_relevance' not in current_renderer
assert 'people_summary' not in current_renderer
assert 'rehabilitation_evidence' not in current_renderer

analysis_start = html.index('function analysisBody(')
analysis_end = html.index('function ', analysis_start + 10)
analysis_dispatch = html[analysis_start:analysis_end]
assert 'content=legacyAiSection(ai,note,true)' in analysis_dispatch
assert 'content=aiSection(ai,rule)' in analysis_dispatch
assert current_renderer.index("statusRow('authenticity'") < current_renderer.index('${rule}') < current_renderer.index('复核重点')
assert '.detail-ai-panel .summary-conclusion > .sub,\n  .detail-ai-panel .analysis-status-label { color: #0f172a;' in html
assert '.detail-ai-panel .ai-issue { color: #991b1b;' in html
assert '.detail-ai-panel .badge.ai-partial { color: #92400e; background: #fef3c7; }' in html
assert '.detail-ai-panel .badge.ai-missing { background: #fed7aa; font-weight: 400; }' in html
assert "ai.review_summary" in html and "ai.service_assessment" in html
print('PASS unified detail labels, yellow partial state, no repeated assessment panels and legacy renderer')
