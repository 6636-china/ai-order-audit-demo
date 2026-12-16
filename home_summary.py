"""Hourly full-batch text summary. Only allowed aggregate integer counts reach GB10."""
import base64
import hashlib
import json
import os
import re
import shlex
import sys
import threading
import time
import uuid
from contextlib import suppress
from datetime import datetime
from pathlib import Path

import audit_core
import bridge_recovery
import screening
import store
from bridge.remote_job import parse_json_response

VISUAL=screening.FIELDS['visual_screening_status']
PROCESS=screening.FIELDS['service_process']['level']
COMPLETE=screening.FIELDS['service_completion']['level']
EVIDENCE=screening.FIELDS['service_evidence_sufficiency']['level']
FOCUS=('证据不足且仅见人员或工具','证据不足但可见操作','证据不足且场景无法确认','明确疑点且场景差异','直接证据但无法核验全程','待复核且证据不足')
KEYS=('订单总数','AI已审','待人工复核','待复核疑点','有明确疑点','证据不足','暂未发现疑点','旧口径','暂未归类',*EVIDENCE,*FOCUS)
HOUR=3600
PROMPT="""你是养老订单复核负责人。依据本批全量匿名计数写一段中文短评。不要报数、复述统计、列标题或分行。找最值得核验的证据缺口，解释它为何影响判断，给出有先后次序的具体复核动作。若待复核疑点非零，先说疑点应核对什么。结合确有数据的交叉项，区分只有在场线索、已有操作片段、场景不可比和全程无法核验，选最相关的一两点，不罗列。交叉项可重叠，不相加。只评已有证据，不能假设具体服务、个人、趋势、原因、完成或违规。无结果时只说明可核验范围。只输出标准JSON对象 {"sentences":[{"key":"输入中非零的原键","text":"短句。"}]}。每句用不同的原键作依据，正文不要写键名、数字、比例或笔数。写一至三句连贯短句，合计不超过七十二个汉字含标点，每句用句号结尾。"""


def display_band(view):
    """核验结果仅供显示。保留模型原字段，避免把无明显视觉疑点误读为服务证据充分。"""
    if view['processing'] != '已审核':
        return None
    if view['result_format'] == '旧版结果':
        return 'legacy'
    visual, evidence = view['visual_status'], view['service_status']
    if (view['result_format'] != '分项结果' or visual not in VISUAL or evidence not in EVIDENCE
            or view['process_status'] not in PROCESS or view['completion_status'] not in COMPLETE):
        return 'ungrouped'
    if visual == '发现疑点，建议人工复核':
        return 'issue'
    if visual == '暂未发现明显疑点' and evidence == '有直接服务证据':
        return 'clear'
    return 'limited'


BANDS = {'legacy':'旧口径', 'ungrouped':'暂未归类', 'issue':'有明确疑点', 'limited':'证据不足', 'clear':'暂未发现疑点'}


class Counts:
    """One existing screening_view per current order. No raw text or identifying fields are retained."""
    def __init__(self):
        self.values=dict.fromkeys(KEYS,0)
        self.local={'等待材料':0,'审核失败':0,'其他未审':0}

    def add(self,v,waiting):
        c=self.values
        c['订单总数']+=1
        c['待人工复核']+=int(waiting)
        if v['processing']!='已审核':
            self.local[v['processing'] if v['processing'] in self.local else '其他未审']+=1
            return
        c['AI已审']+=1
        band=display_band(v)
        c[BANDS[band]]+=1
        if band not in ('legacy','ungrouped'):
            c[v['service_status']]+=1
        if band=='issue':
            c['待复核疑点']+=int(waiting)
            c['明确疑点且场景差异']+=int(v.get('scene_status')=='存在明显场景差异')
        if band=='limited':
            c['待复核且证据不足']+=int(waiting)
            c['证据不足且仅见人员或工具']+=int(v['process_status']=='仅见人员或工具')
            c['证据不足但可见操作']+=int(v['process_status'] in ('可见具体服务操作','可见部分操作'))
            c['证据不足且场景无法确认']+=int(v.get('scene_status')=='无法确认')
        if band in ('issue','limited','clear'):
            c['直接证据但无法核验全程']+=int(v['service_status']=='有直接服务证据' and v['completion_status']=='无法核验全程')


def encode(c):
    if (type(c) is not dict or c.keys()!=set(KEYS) or
        not all(type(v) is int and 0<=v<=10**9 for v in c.values())
        or any(c[k]>c['证据不足'] for k in (*FOCUS[:3],FOCUS[-1]))
        or c['明确疑点且场景差异']>c['有明确疑点']
        or c['直接证据但无法核验全程']>c['有直接服务证据']
        or c['待复核且证据不足']>c['待人工复核']
        or max(c['AI已审'],c['待人工复核'])>c['订单总数']
        or c['待复核疑点']>min(c['有明确疑点'],c['待人工复核'])
        or sum(c[k] for k in ('有明确疑点','证据不足','暂未发现疑点','旧口径','暂未归类'))!=c['AI已审']
        or not c['AI已审']-c['旧口径']-c['暂未归类']<=sum(c[k] for k in EVIDENCE)<=c['AI已审']-c['旧口径']):
        raise ValueError('invalid aggregate')
    return json.dumps({k:c[k] for k in KEYS},ensure_ascii=False,separators=(',',':'))


def fingerprint(c):
    return hashlib.sha256(('home-insight.v2:'+encode(c)).encode()).hexdigest()


def payload(c):
    return {'model':'Qwen4-35B-A3B','temperature':0,'max_tokens':400,
            'messages':[{'role':'system','content':PROMPT},{'role':'user','content':encode(c)}]}


def validate(raw,c):
    obj=parse_json_response(raw)
    items=obj.get('sentences')
    if set(obj)!={'sentences'} or not isinstance(items,list) or not 1<=len(items)<=3:
        raise ValueError('invalid summary shape')
    lines={}
    for item in items:
        if not isinstance(item,dict) or set(item)!={'key','text'}:
            raise ValueError('invalid summary field')
        k,s=item['key'],item['text']
        if (not isinstance(k,str) or k in lines or not c.get(k) or not isinstance(s,str) or
            not re.fullmatch(r'[\u3400-\u9fffAI，、；：‘’“”（） ]{5,71}。',s)
            or re.search('笔|占比|百分之|已完成|服务完成|服务真实|合格|通过审核|造假|伪造|违规|欺诈|属实|全部正常|确认完成|环比|同比|趋势|上涨|上升|下降|增加|减少|昨天|上周|昨日',s)):
            raise ValueError('invalid summary assertion')
        lines[k]=s
    paragraph=''.join(lines.values())
    if c['待复核疑点'] and '疑点' not in paragraph:
        raise ValueError('priority focus missing')
    if len(paragraph)>72 or not re.search('核|对照|查|补|确认|比对|建议|比照|追溯|辨|复看',paragraph):
        raise ValueError('invalid summary focus or length')
    return paragraph


def idle():
    from contextlib import closing
    with closing(store.connect()) as db:
        db.execute('BEGIN')
        rows=db.execute("SELECT j.state,s.value FROM jobs j LEFT JOIN settings s ON s.key=?||j.id WHERE j.state NOT IN ('succeeded','failed','cancelled','resubmitted')",(bridge_recovery.PREFIX,)).fetchall()
        for state,value in rows:
            if state not in ('return_pending','dispatch_unknown') or not value:
                return False
            try:
                rec=json.loads(value)
                if rec.get('stage')!='operator':
                    return False
            except (ValueError,TypeError,AttributeError):
                return False
        return True


def gb10(c,guard):
    """Existing authorized session and loopback API only. No uploads, no photo executable, no retry."""
    bridge_recovery.require_lane()
    cfg=audit_core.load_config()
    b=cfg['bridge']
    if (bridge_recovery.route(cfg)!=os.environ.get('DEMO_SUMMARY_ROUTE_SHA256', '')
        or cfg['model']!='Qwen4-35B-A3B' or cfg.get('executor') not in ('auto','bridge')
        or (b.get('api_url') or cfg['api_url'])!='http://127.0.0.1:8001/v1/chat/completions'):
        raise ValueError('bridge changed')
    workspace=Path(b['workspace'])
    sys.path.insert(0,str(workspace))
    try:
        from rdterm_send import RdtermSession
    finally:
        sys.path.remove(str(workspace))
    script=str(Path(b.get('rdterm_script') or Path.home()/'AppData/Local/rdterm/rdterm_startup.mjs'))
    packet=base64.b64encode(json.dumps(payload(c),ensure_ascii=False,separators=(',',':')).encode()).decode()
    # The key is resolved only by the existing remote host. The model receives just packet.
    nonce=uuid.uuid4().hex[:12]
    token='__HOME_'+nonce+'__'
    remote=("import base64,json,urllib.request as u;from pathlib import Path;"
        f"key=Path({b['api_key_file']!r}).read_text(encoding='utf-8').strip().splitlines()[0].strip();"
        f"req=u.Request('http://127.0.0.1:8001/v1/chat/completions',data=base64.b64decode({packet!r}),"
        "headers={'Content-Type':'application/json','Authorization':'Bearer '+key});"
        "res=json.load(u.build_opener(u.ProxyHandler({})).open(req,timeout=12));"
        "s=res['choices'][0]['message']['content'];"
        f"print('__HOME_' + {nonce!r} + '__'+base64.b64encode(s.encode()).decode(),flush=True)")
    cmd='LC_ALL=C python3 -c '+shlex.quote(remote)
    if len(cmd.encode())>=3950:raise ValueError('text request too long')
    session=RdtermSession(b.get('node_exe') or 'node',script,str(b['device']),['--new','--no-keep'])
    try:
        session.wait_for_prefix(('Opening the terminal',':~$','$ ','# '),timeout=6)
        session.send_line("LC_ALL=C printf '__RDY_%s__\\n' OK")
        session.wait_for_prefix(('__RDY_OK__',),timeout=4)
        if not guard():return None
        session.send_line(cmd)
        line=session.wait_for_prefix((token,),timeout=16)
        return base64.b64decode(line.split(token,1)[1].strip(),validate=True).decode()
    finally:
        with suppress(Exception):session.close()


def iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds') if ts else None


class Hourly:
    """Single writer under the existing lane. Persist the hour claim BEFORE sending anything."""
    def __init__(self,path,collect,*,send=gb10,idle=idle,lane=bridge_recovery.lane,clock=time.time):
        self.path,self.collect,self.send,self.idle,self.lane,self.clock=path,collect,send,idle,lane,clock
        self.stopping=threading.Event()

    def load(self):
        if not self.path.exists():return {'next':0,'rows':{}}
        return json.loads(self.path.read_text('utf8'))

    def save(self,data):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_suffix('.json.tmp')
        with tmp.open('w',encoding='utf8') as f:
            json.dump(data,f,ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,self.path)

    def view(self,c):
        key=fingerprint(c)
        out=dict(aggregate_hash=key,state='empty',text='',latency_ms=None,generated_at=None,next_due_at=None)
        if not c['订单总数']:return out
        try:
            d=self.load()
            rec=d['rows'].get(key)
            if not rec:
                out.update(state='pending',next_due_at=iso(d['next']) if d['next']>self.clock() else None)
            elif rec['state']=='ready':
                out.update(state='ready',text=validate(rec['raw'],c),latency_ms=rec['ms'],
                           generated_at=iso(rec['at']),next_due_at=iso(d['next']))
            elif rec['state']=='pending' and self.clock()-rec['at']<60:
                out.update(state='pending')
            else:
                out.update(state='unavailable',next_due_at=iso(d['next']))
        except Exception:
            out.update(state='unavailable',text='')
        return out

    def step(self):
        if self.load()['next']>self.clock() or not self.idle():return
        c=self.collect()
        if not c['订单总数']:return
        key=fingerprint(c)
        with self.lane() as owned:
            if not owned or not self.idle() or self.stopping.is_set():return
            data=self.load()
            now=self.clock()
            if data['next']>now:return
            data['next']=now+HOUR
            if key in data['rows']:
                self.save(data)
                return
            data['rows'][key]={'state':'pending','at':now}
            self.save(data)
            def guard():
                return not self.stopping.is_set() and self.idle() and fingerprint(self.collect())==key and self.idle()
            phase='transport'
            try:
                raw=self.send(c,guard)
                if raw is None:  # abandoned strictly before sending the request
                    del data['rows'][key]
                    data['next']=0
                else:
                    phase='json'
                    parse_json_response(raw)
                    phase='validation'
                    validate(raw,c)
                    finished=self.clock()
                    data['rows'][key]={'state':'ready','at':finished,'ms':round((finished-now)*1000),'raw':raw,'prompt':hashlib.sha256(PROMPT.encode()).hexdigest()}
            except Exception as exc:
                # 不缓存原始异常、终端输出或无效回执。
                if phase=='validation' and str(exc) in ('invalid summary shape','invalid summary field'):
                    phase='format'
                data['rows'][key]={'state':'unavailable','at':self.clock(),'reason':phase}
            self.save(data)

    def run(self):
        while not self.stopping.wait(2):
            try:
                due=self.load()['next']
                if due>self.clock():self.stopping.wait(min(3600,due-self.clock()))
                if not self.stopping.is_set():self.step()
            except Exception:
                self.stopping.wait(30)

    def start(self):
        self.stopping.clear()
        threading.Thread(target=self.run,name='home-summary-hourly',daemon=True).start()

    def stop(self):
        self.stopping.set()
