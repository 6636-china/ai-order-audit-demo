"""Exercise the actual direct request without transmitting data."""
from pathlib import Path
from unittest.mock import patch
import sys, json, tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from audit import audit_core
from PIL import Image


class Captured(Exception):
    pass


def capture(req, timeout):
    payload=json.loads(req.data)
    assert payload['messages'][0]['content']==prompt
    assert payload['response_format']['type']=='json_schema'
    schema=payload['response_format']['json_schema']['schema']
    props=schema['properties']
    assert 'photo_ids' in props['scene_assessment']['required']
    assert [item['properties']['photo_id']['enum'][0] for item in props['photo_observations']['prefixItems']]==['开始第1张','结束第1张','结束第2张']
    empty, action = props['review_summary']['anyOf']
    assert empty['properties']['recommendation_reference']['type']=='null'
    assert empty['properties']['recommendation']['enum']==['']
    assert action['properties']['recommendation_reference']['type']=='object'
    assert action['properties']['recommendation']['minLength']==1
    raise Captured


with tempfile.TemporaryDirectory() as tmp, patch.object(audit_core,'urlopen',capture):
    files=[Path(tmp)/f'{i}.jpg' for i in range(3)]
    for f in files:
        Image.new('RGB',(16,16)).save(f)
    cat='代办（社区居家）'
    prompt=audit_core.build_prompt(cat)
    try:
        audit_core.call_api(dict(model='test',api_url='http://localhost/',json_mode='audit.v7'),
                            'fixture',prompt,'SYN',files[:1],files[1:],category=cat)
    except Captured:
        print("PASS V7 direct request, photo manifest and reference variants")
    else:
        raise AssertionError("request not captured")
