import os,sys,sqlite3,socket,unittest,tempfile,shutil,json,time,hashlib
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from PIL import Image
import openpyxl
HERE=Path(__file__).parent.resolve()
TARGET=HERE.parent
from test_support import TemporaryDirectory
sys.path.insert(0,str(TARGET))
def forbidden(*args,**kwargs):raise AssertionError('network/remote prohibited')
socket.socket.connect=socket.create_connection=forbidden
if os.name!='nt':
 print('SKIP native Windows batch filesystem contract')
 sys.exit(0)
sandbox=TemporaryDirectory(prefix='order-audit-synthetic-')
work=Path(sandbox.name);data=work/'datas';pend=data/'pending';done=data/'processed'
pend.mkdir(parents=True);done.mkdir()
os.environ.update(DEMO_BATCH_ROOT=str(data),DEMO_ROOT=str(work),DEMO_DB=str(work/'reviews.sqlite3'),DEMO_CONFIG=str(work/'config.json'),DEMO_ARCHIVE=str(work/'none'),DEMO_ELDER_SEED_BATCH='SYNTH-SEED')
from audit import batch_flow as b
import app
from audit import worker, store, audit_core
assert b.ROOT==data and store.DB.parent==work and Path(app.__file__).parent==TARGET
cfg={'model':'SIM','quiet_seconds':0,'executor':'bridge'}
audit_core.load_config=lambda:cfg
store.init()
w=worker.AuditWorker(app.current_orders,app.refresh_orders);w.run_model=forbidden
def book(f,headers,rows):
 wb=openpyxl.Workbook();ws=wb.active;ws.append(headers)
 for row in rows:ws.append(row)
 wb.save(f);wb.close()
def photo(f):
 f.parent.mkdir(parents=True,exist_ok=True)
 Image.new('RGB',(3,3),(10,15,20)).save(f)
def people(p,n=4):
 book(p,['用户编码','name','年龄','附加字段'],[(f'U{k}',f'样本{k}',60+k,'不可入主档') for k in range(n)])
def batch(key,ids=('X1','X2'),*,canonical=False,history=False,withpeople=True,alias='订单号',start=1,end=1,extra=False,service_category=None):
 d=(done if history else pend)/key;d.mkdir()
 a=d/('服务订单详情.xlsx' if canonical else '来自不同系统的清单.XLSX')
 e=d/('老人信息.xlsx' if canonical else '用户汇总.xlsx')
 f=d/('服务图片' if canonical else '相册-第2包')
 headers=[alias,'被服务人编码','服务开始时间','服务结束时间']
 rows=[(oid,f'U{i}','start','end') for i,oid in enumerate(ids)]
 if service_category is not None:
  headers.insert(1,'服务类别')
  rows=[(oid,service_category,code,start_time,end_time) for oid,code,start_time,end_time in rows]
 book(a,headers,rows)
 if withpeople: people(e,len(ids)*2)
 for i,oid in enumerate(ids):
  for stage,count in [('开始',start),('结束',end)]:
   for j in range(count+(1 if extra and i==0 and stage=='结束' else 0)):
    photo(f/f'类别{i%4}'/oid/stage/f'{j}.png')
 return d,a,e,f
def jobs():
 with closing(store.connect()) as c:return c.execute('select count(*) from jobs').fetchone()[0]
class Import(unittest.TestCase):
 def setUp(self):
  for root in (done,pend):
   for p in root.iterdir():
    assert p.resolve().is_relative_to(work)
    if p.is_dir():shutil.rmtree(p)
    else:p.unlink()
  with closing(store.connect()) as c,c:
   for t in ('jobs','versions','settings','review_history','reviews'):c.execute('delete from '+t)
  (data/'orders.csv').unlink(missing_ok=True)
  (work/'elders.sqlite3').unlink(missing_ok=True)
  app._orders={};store.setting_set('auto_enabled','1')
 def bad(self,why):
  rows=app.list_orders();self.assertEqual(rows,[])
  self.assertIn(why,str(app.stats()['intake']['notices']))
  w.scan(cfg);self.assertEqual(jobs(),0)
 def test_01_variable(self):
  batch('A.9',tuple('ABCDE'),start=1,end=1,extra=True)
  rows=app.list_orders();self.assertEqual(len(rows),5)
  self.assertEqual(sum(r['photo_count'] for r in rows),11)
  self.assertEqual(sum(r['elder_name'].startswith('样本') for r in rows),5)
  w.scan(cfg);w.scan(cfg);self.assertEqual(jobs(),0);self.assertEqual(store.setting_get('auto_enabled'),'1')
  self.assertEqual(app.stats()['intake']['local_only'],5)
 def test_02_standard(self):
  batch('Legacy.01',['HST'],canonical=True,history=True)
  batch('Legacy.2',['ONE','TWO'],canonical=True)
  self.assertEqual(len(app.list_orders()),3)
  w.scan(cfg);w.scan(cfg);self.assertEqual(jobs(),2)
 def test_03_alias(self):
  batch('审核-4',alias='订单编号',canonical=True)
  self.assertEqual(len(app.list_orders()),2)
  w.scan(cfg);self.assertEqual(jobs(),0)
 def test_04_duplicate_headers(self):
  d,a,e,f=batch('B')
  book(a,['订单号','订单编号','被服务人编码'],[['X1','X1','U0']]);self.bad('订单号')
 def test_05_multiple_orders(self):
  d,a,e,f=batch('B',canonical=True)
  shutil.copyfile(a,d/'备份.xlsx');self.bad('订单表')
 def test_06_multiple_photos(self):
  d,a,e,f=batch('B',canonical=True)
  shutil.copytree(f,d/'旧照片');self.bad('照片目录')
 def test_07_wrong_association(self):
  d,a,e,f=batch('B');(f/'类别0'/'X1').rename(f/'类别0'/'Z1');self.bad('对应')
 def test_08_incomplete(self):
  d,a,e,f=batch('B',ids=('X1','X2','X3'),canonical=True,end=0)
  for i,oid in enumerate(('X1','X2')):photo(f/f'类别{i}'/oid/'结束'/'final.png')
  rows=app.list_orders();self.assertEqual(len(rows),3)
  self.assertEqual(sum(r['photos_ready'] for r in rows),2)
  w.scan(cfg)
  with closing(store.connect()) as c:
   self.assertEqual([tuple(r) for r in c.execute("select state,count(*) from jobs group by state order by state")],[('queued',2),('waiting_material',1)])
 def test_09_conflicting_ids(self):
  batch('B');batch('A',['Y1','X1']);self.bad('重复')
 def test_10_lock(self):
  d,a,e,f=batch('B')
  lock=d/('~$'+e.name);lock.write_text('excel-lock')
  original=b.file_sha
  def nop(p):
   if p==lock:raise AssertionError('opened lock')
   return original(p)
  with patch.object(b,'file_sha',nop):
   self.assertEqual(app.list_orders(),[])
   self.assertIn('等待重试',str(app.stats()['intake']['notices']))
   w.scan(cfg);self.assertEqual(jobs(),0)
  self.assertEqual(lock.read_text(),'excel-lock')
 def test_11_corrupt_book(self):
  d,a,e,f=batch('B');e.write_bytes(b'copying');self.bad('等待重试')
 def test_12_badphoto(self):
  d,a,e,f=batch('B');(f/'类别0'/'X1'/'开始'/'0.png').write_bytes(b'corrupt')
  self.bad('照片')
 def test_13_operator(self):
  batch('B')
  rows=app.list_orders();self.assertEqual(len(rows),2)
  w.scan(cfg);self.assertFalse(app.enqueue('X1','batch')['queued'])
  self.assertTrue(app.audit_one('X1')['queued'])
  self.assertFalse(app.audit_one('X1')['queued'])
  selection={'X2':rows[1]['selection_token']}
  with patch.object(app,'review_channel_ready',return_value=True):
   self.assertEqual(app.review_selected(app.SelectedReview(selection=selection))['queued'],1)
   self.assertEqual(app.review_selected(app.SelectedReview(selection=selection))['queued'],0)
  self.assertEqual(jobs(),2)
 def test_14_old_collision(self):
  batch('Old',['X1'],canonical=True,history=True)
  batch('New')
  rows=app.list_orders();self.assertEqual(len(rows),1);self.assertTrue(rows[0]['archived'])
  self.assertIn('重复',str(app.stats()['intake']['notices']))
 def test_15_changed(self):
  d,a,e,f=batch('B');fn=b.manifest;seen=[]
  def mutate(folder,*args,**kwargs):
   value=fn(folder,*args,**kwargs)
   if not seen:seen.append(True);photo(f/'类别0'/'X1'/'结束'/'new.png')
   return value
  with patch.object(b,'manifest',mutate):
   self.assertEqual(app.list_orders(),[]);self.assertIn('等待重试',str(app.stats()['intake']['notices']))
 def test_16_alias_at_mock_execution(self):
  batch('B')
  orders=app.refresh_orders();self.assertEqual(len(orders),2)
  oid='X1';fp=b.fingerprint(orders[oid],cfg)
  store.job_enqueue(oid,fp,'auto')
  job=store.job_claim()
  with patch.object(w,'run_model',side_effect=forbidden) as call:
   w.execute(job,cfg);call.assert_not_called()
 def test_17_extra_level(self):
  d,a,e,f=batch('B');photo(f/'类别0'/'X1'/'开始'/'extra'/'0.png')
  self.bad('照片')
 def test_18_people_conflict(self):
  d,a,e,f=batch('B');book(e,['用户编码','name','年龄'],[['U0','甲',60],['U0','乙',60]])
  self.bad('编码')
 def test_19_regular_and_new(self):
  batch('B');batch('C',['O1'],canonical=True)
  w.scan(cfg);self.assertEqual(len(app.list_orders()),3);self.assertEqual(jobs(),1)
 def test_20_test_isolated(self):
  batch('TEST-1',['TEST01','TEST02'],canonical=True,history=True)
  self.assertEqual(len(app.list_orders()),2);self.assertFalse((work/'elders.sqlite3').exists())
 def test_21_empty_master(self):
  batch('B',withpeople=False);self.bad('补档');self.assertFalse((work/'elders.sqlite3').exists())
 def prime(self):
  from audit import intake
  _,a,e,f=batch('SYNTH-SEED',['OLD'],canonical=True,history=True)
  people(e,4)
  return intake, e, intake.seed_profiles()
 def test_22_profiles(self):
  intake,e,stats=self.prime()
  self.assertEqual(stats,{'total':4,'inserted':4})
  self.assertEqual(intake.seed_profiles()['inserted'],0)
  batch('S2',withpeople=False)
  rows=app.list_orders();self.assertEqual(len(rows),3);self.assertEqual(rows[-1]['elder_name'],'样本1')
  w.scan(cfg);self.assertEqual(jobs(),0)
  with closing(sqlite3.connect(work/'elders.sqlite3')) as c:
   self.assertEqual([x[1] for x in c.execute('pragma table_info(elders)')],['code','name','age'])
   self.assertNotIn('不可入主档',''.join(c.iterdump()))
 def test_23_no_conflict(self):
  intake,e,stats=self.prime()
  book(e,['用户编码','name','年龄'],[['U0','另一个',77],['U8','额外',78]])
  with self.assertRaisesRegex(ValueError,'冲突'):intake.seed_profiles()
  with closing(sqlite3.connect(work/'elders.sqlite3')) as c:
   self.assertEqual(c.execute('select count(*) from elders').fetchone()[0],4)
   self.assertEqual(c.execute('select name from elders where code=?',('U0',)).fetchone()[0],'样本0')
 def test_24_missing_reference(self):
  intake,e,stats=self.prime()
  d,a,_e,_f=batch('S2',ids=['X1'],withpeople=False)
  book(a,['订单号','被服务人编码'],[['X1','UNKNOWN']])
  self.assertEqual(len(app.list_orders()),1);self.assertIn('补档',str(app.stats()['intake']['notices']))
 def test_25_people_differ(self):
  intake,e,stats=self.prime()
  d,a,table,f=batch('S2')
  book(table,['用户编码','name','年龄'],[['U0','冲突',67],['U1','样本1',61]])
  self.assertEqual(len(app.list_orders()),1)
  self.assertIn('冲突',str(app.stats()['intake']['notices']))
 def test_26_missing_age(self):
  intake,e,stats=self.prime();book(e,['用户编码','name','年龄'],[['U100','存档',None]])
  with self.assertRaises(intake.Problem):intake.seed_profiles()
  with closing(sqlite3.connect(work/'elders.sqlite3')) as c:
    self.assertIsNone(c.execute('select age from elders where code=?',('U100',)).fetchone())
 def test_27_frozen(self):
  intake,e,stats=self.prime()
  d,a,_e,_f=batch('S2',withpeople=False)
  before=app.refresh_orders();fp=b.fingerprint(before['X1'],cfg)
  self.assertEqual(before['X1']['elder_name'],'样本0')
  with patch.object(b,'successful',return_value=True),patch.object(store,'version_latest',return_value={'version_no':1,'finished_at':'now'}):
   b.reconcile(cfg)
  self.assertTrue((done/'S2').is_dir())
  with closing(sqlite3.connect(work/'elders.sqlite3')) as c,c:
   c.execute("update elders set name='新档案' where code='U0'")
  after=app.refresh_orders()
  self.assertTrue(after['X1']['archived']);self.assertEqual(after['X1']['elder_name'],'样本0')
  self.assertEqual(b.fingerprint(after['X1'],cfg),fp);self.assertEqual(after['OLD']['elder_name'],'样本0')
 def test_28_alias_reconcile_after_unlock(self):
  d,a,e,f=batch('B');lock=d/'~$用户汇总.xlsx';lock.write_bytes(b'owner')
  with patch.object(b,'successful',return_value=True),patch.object(store,'version_latest',return_value={'version_no':1,'finished_at':'now'}):
   b.reconcile(cfg);self.assertTrue(lock.is_file());self.assertFalse((done/'B').exists())
   lock.unlink();b.reconcile(cfg);b.reconcile(cfg)
  self.assertTrue((done/'B').is_dir());self.assertEqual(len(app.list_orders()),2)
  self.assertEqual(len((data/'orders.csv').read_text('utf-8-sig').splitlines()),3)
 def test_29_duplicate_columns(self):
  d,a,e,f=batch('B');book(e,['用户编码','用户编码','name','年龄'],[['U0','U1','其它',70]])
  self.bad('重复')
 def test_30_access_denied(self):
  d,a,e,f=batch('B');real=b.file_sha
  def blocked(p):
   if p==e:raise PermissionError('synthetic lock')
   return real(p)
  with patch.object(b,'file_sha',blocked):self.bad('等待重试')
 def test_31_reference_material_not_touched(self):
  from audit import intake
  batch('TEST-1',['TEST01'],canonical=True,history=True)
  with self.assertRaises((ValueError,FileNotFoundError)):intake.seed_profiles()
  self.assertFalse((work/'elders.sqlite3').exists())
 def test_32_unknown_shape(self):
  d,a,e,f=batch('B');book(a,['服务人','订单ID','订单内容'],[['a','b','c']]);self.bad('表头')
 def test_33_dates(self):
  self.prime()
  for i,key in enumerate(('2099-01-04','2099.01.04')):
   d,a,e,f=batch(key,['D'+str(i)],withpeople=False);a.rename(d/(key+'.xlsx'))
  w.scan(cfg);w.scan(cfg)
  rows=app.list_orders();self.assertEqual(len(rows),3);self.assertEqual(jobs(),0)
  self.assertEqual(len([r for r in rows if r['category']=='类别0' and r['start_time']=='start']),3)
  self.assertEqual(app.stats()['intake']['local_only'],2)
 def test_34_renamed_duplicate(self):
  self.prime();d,a,e,f=batch('2099.01.04',['OLD'],withpeople=False);a.rename(d/'2099-01-04.xlsx')
  w.scan(cfg);self.assertEqual(len(app.list_orders()),1);self.assertEqual(jobs(),0)
  self.assertIn('重复',str(app.stats()['intake']['notices']))
 def test_35_rename_lock(self):
  self.prime()
  d,a,e,f=batch('2099-01-03',['A','B','C','D','E'])
  a.rename(d/'订单信息详情.xlsx');e.rename(d/'老人信息.xlsx');f.rename(d/'服务照片')
  photo(d/'服务照片'/'类别0'/'A'/'开始'/'bonus.png');photo(d/'服务照片'/'类别0'/'E'/'结束'/'bonus.png')
  lock=d/'~$老人信息.xlsx';lock.write_bytes(b'owner')
  people(done/'SYNTH-SEED'/'老人信息.xlsx',10)
  from audit import intake
  intake.seed_profiles()
  self.assertFalse([r for r in app.list_orders() if not r['archived']])
  self.assertIn('等待重试',str(app.stats()['intake']['notices']))
  w.scan(cfg)
  self.assertEqual(jobs(),0);self.assertTrue(lock.is_file())
 def test_36_table_revision(self):
  self.prime();app.list_orders();rev=app.stats()['intake']['revision']
  batch('2099-01-04',withpeople=False);w.scan(cfg)
  new=app.stats()['intake']['revision'];self.assertNotEqual(rev,new)
  w.scan(cfg);self.assertEqual(app.stats()['intake']['revision'],new)
 def test_37_delete_and_reimport_updates_paths(self):
  d,a,e,f=batch('DEMO-OLD',['SYN-001'])
  first=app.refresh_orders()['SYN-001']; old=first['image_paths']['开始'][0]
  rev=b.intake_status()['revision']
  shutil.rmtree(d)
  self.assertNotIn('SYN-001',app.refresh_orders())
  self.assertNotEqual(rev,b.intake_status()['revision'])
  d2,a2,e2,f2=batch('DEMO-NEW',['SYN-001'])
  second=app.refresh_orders()['SYN-001']; new=second['image_paths']['开始'][0]
  self.assertFalse(old.exists());self.assertTrue(new.is_file());self.assertNotEqual(old,new)
  self.assertEqual(app.get_image('SYN-001','开始',0).path,new)
  oldjob=store.job_enqueue('SYN-001',b.fingerprint(second,cfg),'manual')
  claimed=store.job_claim();shutil.rmtree(d2)
  w.execute(claimed,cfg)
  self.assertEqual(store.job_get(oldjob)['state'],'failed')
  self.assertIn('已从数据源移除',store.job_get(oldjob)['message'])
 def test_38_configured_missing_batch_does_not_fall_back(self):
  with patch.dict(os.environ,{'DEMO_BATCH_ROOT':str(work/'missing-batch'),'DEMO_ROOT':str(work)}):
   with self.assertRaisesRegex(ValueError,'DEMO_BATCH_ROOT'):
    b.data_root()
  with patch.dict(os.environ,{'DEMO_BATCH_ROOT':'','DEMO_ROOT':str(work/'missing-root')}):
   with self.assertRaisesRegex(ValueError,'DEMO_ROOT'):
    b.data_root()
 def test_39_category_conflict_waits_for_confirmation(self):
  batch('CATEGORY-CONFLICT',['CAT1'],canonical=True,service_category='上门探访（社区居家）')
  row=app.list_orders()[0]
  self.assertTrue(row['category_conflict']);self.assertEqual(row['category'],'上门探访（社区居家）')
  self.assertEqual(row['audit_state'],'类别待确认')
  self.assertFalse(app.audit_one('CAT1')['queued'])
  w.scan(cfg);self.assertEqual(jobs(),0)
 def test_40_canonical_excel_lock_delays_and_resumes_once(self):
  d,a,e,f=batch('CANONICAL-LOCK',['LOCK1','LOCK2','LOCK3'],canonical=True)
  lock=d/'~$服务订单详情.xlsx';lock.write_bytes(b'owner-lock')
  with patch.object(b,'manifest',side_effect=AssertionError('read manifest while Excel is locked')):
   self.assertEqual(app.list_orders(),[])
   w.scan(cfg);self.assertEqual(jobs(),0)
  self.assertTrue(lock.is_file())
  lock.unlink()
  self.assertEqual(len(app.list_orders()),3)
  w.scan(cfg);self.assertEqual(jobs(),3)
  w.scan(cfg);self.assertEqual(jobs(),3)
 def test_41_paused_queue_does_not_add_automatic_jobs(self):
  batch('QUEUE-PAUSED',['PAUSE1'],canonical=True)
  store.queue_pause_set(True)
  with patch.object(worker.recovery,'lane_ready',return_value=True), patch.object(worker.recovery,'recover_one',side_effect=AssertionError('recovery ran while paused')):
   self.assertFalse(w.process_next(cfg))
  w.scan(cfg);self.assertEqual(jobs(),0)
  store.queue_pause_set(False)
  w.scan(cfg);self.assertEqual(jobs(),1)
 def test_42_lock_appearing_before_enqueue_is_respected(self):
  d,a,e,f=batch('CANONICAL-RACE',['RACE1'],canonical=True)
  refresh=w.refresh_orders
  def add_lock_after_read():
   orders=refresh();(d/'~$服务订单详情.xlsx').write_bytes(b'owner-lock');return orders
  with patch.object(w,'refresh_orders',side_effect=add_lock_after_read):
   w.scan(cfg);self.assertEqual(jobs(),0)
  (d/'~$服务订单详情.xlsx').unlink()
  w.scan(cfg);self.assertEqual(jobs(),1)
  w.scan(cfg);self.assertEqual(jobs(),1)
 def test_43_matching_category_keeps_legacy_material_fingerprint(self):
  batch('FINGERPRINT-COMPAT',['FP1'],canonical=True,service_category='类别0')
  order=app.refresh_orders()['FP1']
  images=[[phase,path.name,b.file_sha(path)] for phase,paths in order['image_paths'].items() for path in paths]
  expected=b.digest([order['batch_id'],order['order_id'],order['input_row'],order['category'],
                     images,cfg['model'],audit_core.prompt_sha(order['category'])])
  self.assertFalse(order['category_conflict']);self.assertEqual(b.fingerprint(order,cfg),expected)
if __name__=='__main__':
 result=unittest.TextTestRunner(verbosity=1,stream=sys.stdout).run(unittest.defaultTestLoader.loadTestsFromTestCase(Import))
 sandbox.cleanup()
 sys.exit(not result.wasSuccessful())
