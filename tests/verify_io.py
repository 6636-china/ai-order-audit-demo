from pathlib import Path
import sys, json, subprocess, copy, tempfile, hashlib
here=Path(__file__).resolve().parent
src=here.parent
live=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(src),str(live),str(here)]
import audit_core,screening,contract_fixture
from test_support import TemporaryDirectory
from bridge.remote_job import model_payload,parse_json_response
with TemporaryDirectory(dir=here) as t:
    a=Path(t)/'1.jpg'
    b=Path(t)/'2.jpg'
    a.write_bytes(b'fake1');b.write_bytes(b'fake2')
    photos={'开始':[b,a],'结束':[a]}
    def wire(oid='test',cat='代购',images=photos):
        return model_payload({'model':'mock'},audit_core.build_prompt('代购'),oid,cat,images)
    for args in [('', '代购', photos),('test',1,photos),('test','代购',dict(photos,结束=[])),('test','代购',dict(photos,其他=[a])),('test','代购',dict(photos,开始=[a,a]))]:
        try:wire(*args)
        except ValueError:pass
        else:raise AssertionError('invalid input accepted')
    payload=wire()
    parts=payload['messages'][1]['content']
    data=json.loads(parts[0]['text'])
    assert set(data)=={'schema_version','order_id','photos','category','not_provided'} and data['schema_version']=='audit.v4'
    assert [v['photo_id'] for v in data['photos']]==[v['text'] for v in parts[1::2]]==['开始第1张','开始第2张','结束第1张']
    assert all(v['type']=='image_url' for v in parts[2::2])
    for malformed in ['{"a":1,"a":2}','NaN','[]','{}{}','{"x":','text {}']:
        try:parse_json_response(malformed)
        except ValueError:pass
        else:raise AssertionError('malformed response accepted')
    for change in ['missing','extra','invalid','wrong_photo','bad_stage','missing_refs','bad_enum']:
        d=contract_fixture.example()
        if change=='missing':del d['service_completion']
        if change=='extra':d['service_process']['other']='a'
        if change=='invalid':d['elder_identity']['photo_ids']=[]
        if change=='wrong_photo':d['photo_observations'][0]['photo_id']='开始第2张'
        if change=='bad_stage':d['photo_observations'][0]['stage']='结束'
        if change=='missing_refs':d['visual_screening_status']='发现疑点，建议人工复核'
        if change=='bad_enum':d['visual_screening_status']='服务完成'
        orig=copy.deepcopy(d)
        assert screening.validate(d,{'开始':1,'结束':1}) and d==orig
    html=(src/'index.html').read_text('utf8')
    js=html.split('<script>')[-1].split('</script>')[0]
    subprocess.run(['node','--check','-'],input=js.encode(),check=True)
    assert 'data-retry-held' in js and 'resubmit' in js
    print('PASS 5 invalid inputs, manifest order, 6 parser errors, 7 schema failures, JS syntax')

# Older accepted R1 retains compatibility; new aligned R2 requires its own relevant basis.
d=contract_fixture.example()
dims={'开始':1,'结束':1}
assert not screening.validate(d,dims)
assert screening.validate(d,dims,aligned=True)
d['visual_screening_status']='证据不足'
d['service_relevance'].update(basis='本次图像不足以核对服务相关性',photo_ids=[])
d['scene_relation']['evidence']=['照片无对照场景']
assert not screening.validate(d,dims,aligned=True)
d['service_relevance']['photo_ids']=['开始第9张']
assert screening.validate(d,dims,aligned=True)
print('PASS legacy read, R2 basis required, exact phase reference')
