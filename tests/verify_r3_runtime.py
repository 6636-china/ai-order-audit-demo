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
with tempfile.TemporaryDirectory(prefix='r3-prompt-proof-') as td:
 tmp=Path(td).resolve()
 data=tmp/'datas';(data/'pending').mkdir(parents=True);(data/'processed').mkdir()
 os.environ.update(DEMO_ROOT=str(tmp),DEMO_BATCH_ROOT=str(data),DEMO_DB=str(tmp/'reviews.sqlite3'),DEMO_CONFIG=str(tmp/'config.json'),DEMO_ARCHIVE=str(tmp/'never'))
 import screening,contract_fixture,audit_core as core,app,worker,bridge_recovery as recover,batch_flow as batch,store
 from bridge.remote_job import model_payload
 assert store.DB.parent==tmp
 store.init()
 by=ROOT/'prompts'/'by-service'
 match={category:(by/(category+'.txt')).read_text('utf8').strip() for category in SEED}
 engine='代购（社区居家）'
 guard="执行口径：只凭能可靠归属于本次的可见证据给直接证据。普通到场或老人入镜、常备设备、长期使用床位本身不证明本次服务；缺少当次可辨联系（可核对时间、对象、用品用途或特异状态的相互印证等）只给部分或不足，不要求这些要素同时齐全。不把订单类别或编号当作约定服务明细；若现有输入未明确提供实际约定范围或完成要求，不以猜测范围、缺照片或缺完成证明报明确冲突。照片可核对本单发生不等于核实身份、完成程度、时长或全程。"
 def expected(prompt):
  body,sample=prompt.rsplit(chr(10),1)
  return body+chr(10)+guard+chr(10)+sample
 r3=expected(match[engine])
 assert core.build_prompt(engine)==r3, 'PR13 documents are not yet used by #12 runtime'
 assert len(set(map(sha,match.values())))==12
 for category,prompt in match.items():
  assert core.build_prompt(category)==expected(prompt) and json.loads(prompt.splitlines()[-1])==json.loads(screening.output_template())
 other=expected(match['其他服务（社区养老）'])
 assert all(core.build_prompt(c)==other for c in ('','未分类','../../etc','凭空新类'))
 assert core.build_prompt('代购(社区居家)')==r3 and core.build_prompt('高层玻璃清洁')==expected(match['高层建筑玻璃清洁'])
 assert core.build_prompt('清洁')==expected(match['清洁卫生服务'])
 # Reconstruct the frozen R2 only from the preserved #12 template/rules, independently of the new lookup.
 def old(category):
  return core.prompt_text().strip().replace('{service_rule}',core._RULES.get(core._category_key(category),core._OTHER))+chr(10)+screening.output_template()
 for category in [*SEED,'','清洁']:
  prior=sha(old(category))
  assert len(prior)==64 and prior in core.previous_prompt_digests(category)
  assert core.category_version(category,dict(source='manual',prompt_sha=prior[:16]))
  assert core.aligned_prompt(category,prior[:16])
  assert not core.category_version(category,dict(source='manual',prompt_sha='0'*16))
 assert core.category_version(engine,dict(source='manual',prompt_sha=sha(r3)[:16]))
 assert not core.category_version(engine,dict(source='initial',prompt_sha=sha(r3)[:16]))
 try:
  bad=tmp/'prompts';bad.mkdir()
  (bad/(engine+'.txt')).write_text(r3+'\n# altered digest','utf8')
  with patch.object(core,'R3_PROMPT_DIR',bad):core.build_prompt(engine)
 except ValueError:pass
 else:raise AssertionError('tampered R3 accepted')
 paths={phase:[tmp/(phase+'.jpg')] for phase in PHASES}
 for phase in PHASES:paths[phase][0].write_bytes(('synthetic '+phase).encode())
 cfg=dict(core.DEFAULT_CONFIG, model='SYNTH',executor='bridge')
 cfg['bridge']=dict(enabled=True,workspace='mock-workspace',device='mock',remote_dir='/tmp/mock',api_key_file='mock-key-reference')
 order={'order_id':'SYNTH-R3','batch_id':'SYNTH','category':engine,'photo_count':2,'photos_ready':True,'image_paths':paths,'input_row':'mock-order'}
 api=model_payload({'model':'SYNTH'},r3,order['order_id'],engine,paths)
 wire=json.loads(api['messages'][1]['content'][0]['text'])
 assert set(wire)=={'schema_version','order_id','photos','category','not_provided'}
 assert '订单约定服务明细与完成要求' in wire['not_provided']
 assert [a['photo_id'] for a in wire['photos']]==['开始第1张','结束第1张']
 start,end=paths['开始'],paths['结束']
 w=worker.AuditWorker(lambda:{},lambda:{})
 d=contract_fixture.example()
 d['service_relevance'].update(basis='合成收据和实物对应，但看不出交付',photo_ids=['结束第1张'])
 d['scene_relation']['evidence']=['合成前后室内场景，没有独立冲突']
 d['visual_screening_status']='暂未发现明显疑点'
 d['service_evidence_sufficiency'].update(level='有直接服务证据',basis='支持当次购买；尚无交付及全程证明',photo_ids=['结束第1张'])
 d['service_process'].update(level='未见对应操作',observations=[])
 assert not screening.validate(d,{'开始':1,'结束':1},aligned=True)
 captured=[]
 def direct(config,key,prompt,oid,a,b,*,category,**callbacks):
  captured.append(prompt)
  assert model_payload(config,prompt,oid,category,{'开始':a,'结束':b})==api
  return d,json.dumps(d),{}
 with patch.object(recover,'require_lane'),patch.object(core,'api_key',return_value='dummy'),patch.object(core,'call_api',side_effect=direct):
  assert w.run_model(order,start,end,dict(cfg,executor='direct'))[0]==d
 runs=tmp/'runs';runs.mkdir()
 def fake_helper(command,**kwargs):
  bun=Path(command[command.index('--bundle')+1]);dest=Path(command[command.index('--result')+1])
  with zipfile.ZipFile(bun) as z:
   j=json.loads(z.read('job.json'))
   captured.append(j['prompt'])
  assert j['prompt']==r3
  assert model_payload(j,j['prompt'],j['order_id'],j['category'],paths)==api
  dest.write_text(json.dumps({'status':'success','task_id':j['task_id'],'result':d,
                              'raw':json.dumps(d,ensure_ascii=False),'usage':{}}),'utf8')
  return SimpleNamespace(returncode=0)
 with patch.object(worker,'RUNS',runs),patch.object(recover,'bind',return_value={}),patch.object(recover,'identity'),patch.object(recover,'require_lane'),patch.object(worker.subprocess,'run',side_effect=fake_helper):
  assert w.run_model(order,start,end,cfg)[0]==d
 assert captured==[r3,r3]
 def binding(order,prompt,task,*,state='return_pending',receipt=True):
  oid=order['order_id'];base=runs/task;base.mkdir()
  h=sha(prompt);bundle=base/'bundle.zip'
  fp=batch.fingerprint(order,cfg,prompt_signature=h[:16])
  jid=store.job_enqueue(oid,fp,'manual',state=state)
  assert jid
  with zipfile.ZipFile(bundle,'w') as z:
   z.writestr('job.json',json.dumps({'task_id':task,'order_id':oid,'model':cfg['model'],'category':engine,'prompt':prompt}))
   z.writestr('remote_job.py',b'# synthetic only\n')
   for stage,files in paths.items():
    for path in files:z.write(path,'photos/'+stage+'/'+path.name)
  sh=batch.file_sha(bundle)
  rec=dict(task=task, fp=fp, oid=oid, route=recover.route(cfg), bundle=sh, base=0, stage='retry_later',tries=0,clean_exit=True)
  if receipt:
   response=dict(task_id=task,status='success',result=d,raw=json.dumps(d,ensure_ascii=False),usage={})
   (base/'result.json').write_text(json.dumps(response,ensure_ascii=False),'utf8')
   send=dict(status='completed',source_sha256=sh,written_bytes=bundle.stat().st_size,total_size=bundle.stat().st_size,source=str(bundle),device=cfg['bridge']['device'],remote_dest='/tmp/mock/'+task+'/bundle.zip')
   (base/'send_state.json').write_text(json.dumps(send),'utf8')
  with closing(store.connect()) as db,db:recover.save(db,jid,rec)
  return store.job_get(jid),rec,base
 # An original R2 receipt is accepted under R2 rules and saved with its own signature.
 old_prompt=old(engine);old_sha=sha(old_prompt)[:16]
 job,rec,folder=binding(order,old_prompt,'a'*32)
 with patch.object(core,'load_config',return_value=cfg):
  view=app.screening_view(order,None,active={order['order_id']:{rec['fp']:'return_pending'}})
 assert view['processing']=='回传待取'
 receipt_before=(folder/'result.json').read_bytes()
 recover.accept(job,rec,cfg,runs,order)
 saved=store.version_latest(order['order_id'])
 assert saved['prompt_sha']==old_sha and saved['input_fingerprint']==rec['fp'] and saved['result']==d
 assert (folder/'result.json').read_bytes()==receipt_before and app.screening_view(order,saved)['display_band']=='clear'
 assert app.screening_view(order,dict(saved,prompt_sha='0'*16))['display_band']=='legacy'
 assert store.job_get(job['id'])['state']=='succeeded' and store.version_count()==1
 try:recover.accept(job,rec,cfg,runs,order)
 except recover.Stop:pass
 else:raise AssertionError('settled old task written twice')
 # Old zero-mark/unknown dispatch cannot be auto-resubmitted through the new recipe.
 zero=dict(order,order_id='SYNTH-ZERO')
 job,rec,_=binding(zero,old_prompt,'b'*32,state='dispatch_unknown',receipt=False)
 parked=[]
 with patch.object(recover,'require_lane'),patch.object(recover,'reserve',return_value=(job,rec)),patch.object(recover,'park',side_effect=lambda *a,**k:parked.append((a,k))),patch.object(recover,'retry_zero',side_effect=never),patch.object(recover,'pull',side_effect=never):
  assert recover.recover_one(cfg,runs,lambda:{zero['order_id']:zero})
 assert len(parked)==1 and parked[0][1]['hard'] and '不重复提交' in parked[0][0][-1]
 # The bundle was correctly hashed, but not a trusted category recipe.
 bad=dict(order,order_id='SYNTH-BAD')
 job,rec,_=binding(bad,old_prompt+'!', 'c'*32,receipt=False)
 try:recover._bound_input(job,rec,cfg,runs,bad)
 except recover.Stop:pass
 else:raise AssertionError('wrong original recipe digest accepted')
 print('PASS 12 R3 templates, exact shape, unknown fallback, 13 frozen R2 recipes, current-only send, original held receipt, no duplicate or old replay, tamper rejection')
