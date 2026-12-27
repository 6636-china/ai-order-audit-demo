from pathlib import Path
import copy, hashlib, json, os, socket, sys, tempfile, zipfile
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
def never(*a,**kw):raise AssertionError('no external calls, real data or retry')
socket.socket.connect=socket.create_connection=never
sha=lambda v:hashlib.sha256(v.encode('utf-8')).hexdigest()
SEED=[
 '上门探访（社区居家）','代购（社区居家）','信息采集（社区居家）','健康监测（社区居家）',
 '全日托养（社区养老）','其他服务（社区养老）','助洁服务（社区居家）','区补清洁卫生服务',
 '康复护理（社区养老）','日间托养（社区养老）','清洁卫生服务','高层建筑玻璃清洁']
PHASES=('开始','结束')

_tmpdir=tempfile.TemporaryDirectory(prefix='audit-v7-prompt-proof-')
tmp=Path(_tmpdir.name).resolve()
data=tmp/'datas';(data/'pending').mkdir(parents=True);(data/'processed').mkdir()
os.environ.update(DEMO_ROOT=str(tmp),DEMO_BATCH_ROOT=str(data),DEMO_DB=str(tmp/'reviews.sqlite3'),
                  DEMO_CONFIG=str(tmp/'config.json'),DEMO_ARCHIVE=str(tmp/'never'))
from audit import screening, screening_legacy
import contract_fixture
from audit import audit_core as core
import app
from audit import worker, bridge_recovery as recover, batch_flow as batch, store
from bridge.remote_job import model_payload
assert store.DB.parent==tmp
store.init()

rules=json.loads((ROOT/'prompts'/'service_rules.json').read_text('utf8'))
assert set(rules)==set(core._SERVICE_RULES_REQUIRED) and len(rules)==12
current_prompts={category:core.build_prompt(category) for category in SEED}
assert len({sha(p) for p in current_prompts.values()})==12
for category,prompt in current_prompts.items():
 assert core.service_rule(category) in prompt
 assert prompt.count('【类别取证】')==1
 assert prompt.endswith(screening.output_template())
 assert sha(prompt)[:16]==core.prompt_sha(category)
 assert 'service_relevance' not in prompt and 'service_process' not in prompt
 assert 'people_summary' not in prompt and 'rehabilitation_evidence' not in prompt
engine='代购（社区居家）'
current=core.build_prompt(engine)
assert core.build_prompt('代购(社区居家)')==current
assert core.build_prompt('高层玻璃清洁')==core.build_prompt('高层建筑玻璃清洁')
assert core.build_prompt('清洁')==core.build_prompt('清洁卫生服务')
assert core.build_prompt('未分类')==core.build_prompt('')
assert core.recipe_label(engine,dict(source='manual',prompt_sha=core.prompt_sha(engine)))=='R3-统一'
assert core.expected_output_version(engine,core.prompt_sha(engine))=='audit.v7'
assert core.category_version(engine,dict(source='manual',prompt_sha=core.prompt_sha(engine)))

visit = core.service_rule('上门探访（社区居家）')
clean = core.service_rule('区补清洁卫生服务')
assert all(term in visit for term in ('镜头后', '有明确服务证据', '仅有协议', '不得因此降级'))
assert all(term in clean for term in ('同一垃圾桶', '有明确服务证据', '不推及全屋', '未提供明细'))
# The old 12 R3 prompt files are frozen historical audit.v4 receipts, not current runtime prompts.
legacy_r3_prompts={}
for category in SEED:
 filename,source_sha,runtime_sha=core._r3_recipe(category)
 raw=(core.LEGACY_PROMPT_DIR/filename).read_text('utf8').strip()
 assert sha(raw)==source_sha
 body,sample=raw.rsplit(chr(10),1)
 assert sample==screening_legacy.output_template()
 legacy_rule=raw.split('【类别取证】',1)[1].split('\n第一道门槛',1)[0].strip()
 if core._category_key(category) in ('上门探访', '区补清洁卫生服务'):
  old_v7 = sha(current_prompts[category].replace(core.service_rule(category), legacy_rule))
  assert old_v7 in core.historical_recipes(category)
  assert core.service_rule(category, receipt_sha=old_v7[:16]) == legacy_rule
  assert core.expected_output_version(category,old_v7[:16]) == 'audit.v7'
  assert core.category_version(category,dict(source='manual',prompt_sha=old_v7[:16]))
  assert old_v7[:16] != core.prompt_sha(category)
 else:
  assert core.service_rule(category)==legacy_rule
 old_prompt=body+chr(10)+core.R3_CASE_GUARD+chr(10)+sample
 assert sha(old_prompt)==runtime_sha
 assert runtime_sha in core.previous_prompt_digests(category)
 assert core.aligned_prompt(category,runtime_sha[:16])
 assert core.expected_output_version(category,runtime_sha[:16])=='audit.v4'
 assert core.recipe_label(category,dict(source='manual',prompt_sha=runtime_sha[:16]))=='R3'
 assert core.category_version(category,dict(source='manual',prompt_sha=runtime_sha[:16]))
 legacy_r3_prompts[category]=old_prompt

# The frozen R2 digests remain accepted for historical identity and held-task checks.
for category in [*SEED,'','清洁']:
 prior=core.r2_sha(category)
 assert prior in core.previous_prompt_digests(category)
 assert core.aligned_prompt(category,prior[:16])
 assert core.recipe_label(category,dict(source='manual',prompt_sha=prior[:16]))=='R2'
 assert not core.category_version(category,dict(source='manual',prompt_sha='0'*16))

# Current model calls still use the audit.v4 input manifest, while output is audit.v7.
paths={phase:[tmp/(phase+'.jpg')] for phase in PHASES}
for phase in PHASES:paths[phase][0].write_bytes(('synthetic '+phase).encode())
cfg=dict(core.DEFAULT_CONFIG,model='SYNTH',executor='bridge')
cfg['bridge']=dict(enabled=True,workspace='mock-workspace',device='mock',remote_dir='/tmp/mock',api_key_file='mock-key-reference')
order={'order_id':'SYNTH-R3','batch_id':'SYNTH','category':engine,'photo_count':2,'photos_ready':True,
       'image_paths':paths,'input_row':'mock-order'}
api=model_payload({'model':'SYNTH'},current,order['order_id'],engine,paths)
wire=json.loads(api['messages'][1]['content'][0]['text'])
assert set(wire)=={'schema_version','order_id','photos','category','not_provided'}
assert wire['schema_version']=='audit.v4'
assert [a['photo_id'] for a in wire['photos']]==['开始第1张','结束第1张']

d=contract_fixture.v7_example()
d['service_assessment'].update(level='有明确服务证据',basis='合成购买记录和交接物品对应。',photo_ids=['结束第1张'])
d['review_summary'].update(status='暂未发现明显疑点',findings=[],evidence_gaps=[],
                           recommendation='',recommendation_reference=None)
assert not screening.validate(d,{'开始':1,'结束':1},aligned=True)
captured=[]
w=worker.AuditWorker(lambda:{},lambda:{})
def direct(config,key,prompt,oid,a,b,*,category,**callbacks):
 captured.append(prompt)
 assert prompt==current
 assert model_payload(config,prompt,oid,category,{'开始':a,'结束':b})==api
 return d,json.dumps(d,ensure_ascii=False),{}
with patch.object(recover,'require_lane'),patch.object(core,'api_key',return_value='dummy'),patch.object(core,'call_api',side_effect=direct):
 assert w.run_model(order,paths['开始'],paths['结束'],dict(cfg,executor='direct'))[0]==d

runs=tmp/'runs';runs.mkdir()
def fake_helper(command,**kwargs):
 bun=Path(command[command.index('--bundle')+1]);dest=Path(command[command.index('--result')+1])
 with zipfile.ZipFile(bun) as z:
  j=json.loads(z.read('job.json'))
  captured.append(j['prompt'])
 assert j['prompt']==current
 assert model_payload(j,j['prompt'],j['order_id'],j['category'],paths)==api
 dest.write_text(json.dumps({'status':'success','task_id':j['task_id'],'result':d,
                             'raw':json.dumps(d,ensure_ascii=False),'usage':{}}),'utf8')
 return SimpleNamespace(returncode=0)
with patch.object(worker,'RUNS',runs),patch.object(recover,'bind',return_value={}),patch.object(recover,'identity'),patch.object(recover,'require_lane'),patch.object(worker.subprocess,'run',side_effect=fake_helper):
 assert w.run_model(order,paths['开始'],paths['结束'],cfg)[0]==d
assert captured==[current,current]

legacy=contract_fixture.example()
assert not screening_legacy.validate(legacy,{'开始':1,'结束':1},aligned=True)
def binding(order,prompt,task,*,state='return_pending',receipt=True,result=None):
 oid=order['order_id'];base=runs/task;base.mkdir()
 h=sha(prompt);bundle=base/'bundle.zip'
 fp=batch.fingerprint(order,cfg,prompt_signature=h[:16])
 jid=store.job_enqueue(oid,fp,'manual',state=state)
 assert jid
 with zipfile.ZipFile(bundle,'w') as z:
  z.writestr('job.json',json.dumps({'task_id':task,'order_id':oid,'model':cfg['model'],'category':order['category'],'prompt':prompt}))
  z.writestr('remote_job.py',b'# synthetic only\n')
  for stage,files in paths.items():
   for path in files:z.write(path,'photos/'+stage+'/'+path.name)
 sh=batch.file_sha(bundle)
 rec=dict(task=task,fp=fp,oid=oid,route=recover.route(cfg),bundle=sh,base=0,
          stage='retry_later',tries=0,clean_exit=True)
 if receipt:
  value=result or legacy
  response=dict(task_id=task,status='success',result=value,raw=json.dumps(value,ensure_ascii=False),usage={})
  (base/'result.json').write_text(json.dumps(response,ensure_ascii=False),'utf8')
  send=dict(status='completed',source_sha256=sh,written_bytes=bundle.stat().st_size,
      total_size=bundle.stat().st_size,source=str(bundle),device=cfg['bridge']['device'],
      remote_dest='/tmp/mock/'+task+'/bundle.zip')
  (base/'send_state.json').write_text(json.dumps(send),'utf8')
 with closing(store.connect()) as db,db:recover.save(db,jid,rec)
 return store.job_get(jid),rec,base

# An original audit.v4 R3 receipt is accepted under its pinned prompt and remains legacy/read-only.
old_prompt=legacy_r3_prompts[engine];old_sha=sha(old_prompt)[:16]
job,rec,folder=binding(order,old_prompt,'a'*32)
with patch.object(core,'load_config',return_value=cfg):
 view=app.screening_view(order,None,active={order['order_id']:{rec['fp']:'return_pending'}})
assert view['processing']=='回传待取'
receipt_before=(folder/'result.json').read_bytes()
recover.accept(job,rec,cfg,runs,order)
saved=store.version_latest(order['order_id'])
assert saved['prompt_sha']==old_sha and saved['input_fingerprint']==rec['fp'] and saved['result']==legacy
assert (folder/'result.json').read_bytes()==receipt_before
assert app.screening_view(order,saved)['display_band']=='legacy'
assert app.screening_view(order,dict(saved,prompt_sha='0'*16))['display_band']=='legacy'
assert store.job_get(job['id'])['state']=='succeeded' and store.version_count()==1
try:recover.accept(job,rec,cfg,runs,order)
except recover.Stop:pass
else:raise AssertionError('settled old task written twice')

# The same legacy R3 prompt is recognized for all 12 categories without becoming the current recipe.
old_r3=legacy_r3_prompts['上门探访（社区居家）']
job2,rec2,folder2=binding(dict(order,order_id='SYN-R3-LEGACY',category='上门探访（社区居家）'),old_r3,'d'*32)
with patch.object(core,'load_config',return_value=cfg):
 assert app.screening_view(dict(order,order_id='SYN-R3-LEGACY',category='上门探访（社区居家）'),None,
   active={'SYN-R3-LEGACY':{rec2['fp']:'return_pending'}})['processing']=='回传待取'
recover.accept(job2,rec2,cfg,runs,dict(order,order_id='SYN-R3-LEGACY',category='上门探访（社区居家）'))
saved2=store.version_latest('SYN-R3-LEGACY')
assert saved2['prompt_sha']==sha(old_r3)[:16]
assert app.screening_view(dict(order,order_id='SYN-R3-LEGACY',category='上门探访（社区居家）'),saved2)['display_band']=='legacy'

# Old zero-mark/unknown dispatch cannot be auto-resubmitted through the new recipe.
zero=dict(order,order_id='SYN-ZERO')
job,rec,_=binding(zero,old_prompt,'b'*32,state='dispatch_unknown',receipt=False)
parked=[]
with patch.object(recover,'require_lane'),patch.object(recover,'reserve',return_value=(job,rec)),patch.object(recover,'park',side_effect=lambda *a,**k:parked.append((a,k))),patch.object(recover,'retry_zero',side_effect=never),patch.object(recover,'pull',side_effect=never):
 assert recover.recover_one(cfg,runs,lambda:{zero['order_id']:zero})
assert len(parked)==1 and parked[0][1]['hard'] and '不重复提交' in parked[0][0][-1]

# A prompt that differs by one byte is not accepted as a historical task.
bad=dict(order,order_id='SYN-BAD')
job,rec,_=binding(bad,old_prompt+'!','c'*32,receipt=False)
try:recover._bound_input(job,rec,cfg,runs,bad)
except recover.Stop:pass
else:raise AssertionError('wrong original recipe digest accepted')
print('PASS unified audit.v7 prompts, 12 frozen R3 recipes, R2/R3 legacy recovery, current-only send, no duplicate replay, tamper rejection')
