"""在可访问 GB10 本机 API 的环境中执行单笔 R4 审核（由桥接上传后运行）。"""
from __future__ import annotations

import base64
import json
import mimetypes
import traceback
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent


def parse_json_response(text: str, *, allow_fence=True) -> dict:
    """Strict object; tolerate only one whole-response JSON code block. Never edit raw."""
    if not isinstance(text,str):
        raise ValueError('模型响应不是文本')
    value=text.strip(' \t\r\n')
    if allow_fence and value.startswith('```'):
        lines=value.replace('\r\n','\n').split('\n')
        if len(lines)<3 or lines[0]!='```json' or lines[-1]!='```' or value.count('```')!=2:
            raise ValueError('JSON 代码块边界异常')
        value='\n'.join(lines[1:-1])
    def reject_constant(_):
        raise ValueError('非法 JSON 常量')
    def unique(pairs):
        data=dict(pairs)
        if len(data)!=len(pairs):
            raise ValueError('模型响应包含重复字段')
        return data
    obj=json.loads(value,object_pairs_hook=unique,parse_constant=reject_constant)
    if not isinstance(obj,dict):
        raise ValueError('模型响应不是单个 JSON 对象')
    return obj


def model_payload(settings, prompt, order_id, category, photos):
    """One wire format for both executors. Input images follow the manifest, never a second sort."""
    if not isinstance(order_id,str) or not order_id.strip() or not isinstance(prompt,str) or not prompt.strip():
        raise ValueError('订单编号和审核提示词必须是非空字符串')
    if category is not None and not isinstance(category,str):
        raise ValueError('类别必须是字符串')
    if not isinstance(photos,dict) or set(photos)!={'开始','结束'}:
        raise ValueError('照片必须按开始、结束两个阶段提供')
    for paths in photos.values():
        if (not isinstance(paths,(list,tuple)) or not paths or
                not all(isinstance(p,Path) for p in paths) or len({p.name for p in paths})!=len(paths)):
            raise ValueError('每阶段需要非空且文件名唯一的照片清单')
    mapped=[({'stage':phase, 'photo_id':f'{phase}第{i}张'},path)
            for phase in ('开始','结束') for i,path in enumerate(photos[phase],1)]
    # This describes what the model receives, not what exists in an order archive.
    unavailable=['可信档案底照','订单登记时间与时长','订单登记位置与轨迹','执行人身份资料','连续服务记录','订单约定服务明细与完成要求']
    category=(category or '').strip() or '未分类'
    if category=='未分类':
        unavailable.append('具体服务类别')
    record={'schema_version':'audit.v4','order_id':order_id,'category':category,
            'photos':[item for item,_ in mapped],'not_provided':unavailable}
    content=[{'type':'text','text':json.dumps(record,ensure_ascii=False,separators=(',',':'))}]
    for item,path in mapped:
        mime=mimetypes.guess_type(path.name)[0] or 'image/jpeg'
        encoded=base64.b64encode(path.read_bytes()).decode('ascii')
        content.append({'type':'text','text':item['photo_id']})
        content.append({'type':'image_url','image_url':{'url':f'data:{mime};base64,{encoded}'}})
    return {'model':settings['model'], 'temperature':0,'max_tokens':int(settings.get('max_tokens',2600)),
            'messages':[{'role':'system','content':prompt},{'role':'user','content':content}]}


def main() -> int:
    raw = ''
    job = json.loads((ROOT / 'job.json').read_text(encoding='utf-8'))
    try:
        key = ''
        key_file = (job.get('api_key_file') or '').strip()
        if key_file and Path(key_file).exists():
            key = Path(key_file).read_text(encoding='utf-8').strip().splitlines()[0].strip()
        if not key:
            raise RuntimeError('GB10 上未找到 API Key 文件')
        photos={}
        for phase in ('开始','结束'):
            base=ROOT/'photos'/phase
            names=job['photos'][phase]
            if not names or len(set(names))!=len(names) or set(names)!={p.name for p in base.iterdir() if p.is_file() and not p.is_symlink()}:
                raise ValueError('任务清单与照片目录不一致')
            photos[phase]=[base/name for name in names]
        payload=model_payload(job,job['prompt'],job['order_id'],job['category'],photos)
        request = Request(job['api_url'], data=json.dumps(payload).encode('utf-8'),
                          headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
        with urlopen(request, timeout=300) as response:
            body = json.loads(response.read().decode('utf-8'))
        raw = body['choices'][0]['message']['content']
        (ROOT / 'raw.txt').write_text(raw, encoding='utf-8')
        result = parse_json_response(raw)
        (ROOT / 'result.json').write_text(json.dumps({
            'task_id': job['task_id'], 'status': 'success', 'result': result, 'raw': raw, 'usage': body.get('usage') or {},
        }, ensure_ascii=False), encoding='utf-8')
        return 0
    except Exception as exc:
        (ROOT / 'result.json').write_text(json.dumps({
            'task_id': job['task_id'], 'status': 'failed', 'raw':raw, 'error': f'{exc.__class__.__name__}: {exc}', 'trace': traceback.format_exc()[-2000:],
        }, ensure_ascii=False), encoding='utf-8')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
