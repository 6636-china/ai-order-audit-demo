from pathlib import Path
import subprocess
here=Path(__file__).resolve().parent
html=(here.parent/'index.html').read_text('utf8')
start=html.index('function aiTone(')
end=html.index('function analysisBody(',start)
js=html[start:end]
matrix="""
const esc = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;');
const contract = {
 identity:[['无法验证','无法确认','calm'],['已验证','身份一致','clear'],['存在明确不一致','身份不一致','issue']],
 scene:[['同一可识别区域','同一可识别区域','clear'],['可能同一住所','可能同一住所','partial'],['存在明显场景差异','存在明显场景差异','issue'],['无法确认','无法确认','calm']],
 evidence:[['有直接服务证据','有直接服务证据','clear'],['有部分服务证据','有部分服务证据','partial'],['缺少关键服务证据','缺少关键服务证据','missing'],['无法核验','无法确认','calm']],
 relevance:[['明显相关','明显相关','clear'],['部分相关','部分相关','partial'],['无法核验','无法确认','calm'],['明显矛盾','明显矛盾','issue']],
 authenticity:[['发现可见篡改迹象','发现可见篡改迹象','issue'],['未见可见篡改迹象','未见篡改现象','clear'],['无法判断','无法确认','calm']],
};
let good=0,bad=0;
for(const [field, values] of Object.entries(contract)){
  for(const [input,text,tone] of values){
    const got=aiPanelBadge(field,input,false);
    if(got!=='<span class="badge ai-'+tone+'">'+text+'</span>') throw Error(field+' typed display');
    if(aiPanelBadge(field,input,true)!=='<span class="badge">'+text+'</span>') throw Error(field+' historical tone');
    good++;
  }
  for(const input of [null,'','constructor','<img src=x>','只是自由文字',' 已验证','暂未发现明显疑点','与字段无关','明显矛盾？']){
    if(aiPanelBadge(field,input,false)!=='<span class="badge ai-calm">未评估</span>') throw Error(field+' bad fallback');
    bad++;
  }
}
if(good!==18||bad!==45)throw Error('coverage');
"""
subprocess.run(['node','-'],input=(matrix.split('const contract')[0]+js+'const contract'+matrix.split('const contract',1)[1]).encode(),check=True)
assert 'analysis-summary-split { grid-template-columns: minmax(0, 3fr) minmax(0, 2fr)' in html
assert 'AI 服务证据：' not in html and 'id="homeEvidenceTitle"' in html
assert '.badge.ai-partial { color: #1e3a8a; background: #dbeafe; }' in html
assert '.badge.ai-missing { background: #fed7aa; font-weight: 400; }' in html
print('PASS 18 typed detail states, 45 unknown-value controls, historic neutrality and layout guards')
