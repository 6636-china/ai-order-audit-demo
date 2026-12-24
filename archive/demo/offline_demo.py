"""独立的离线演示入口。使用合成材料和预设回执，复用审单程序的队列、校验和存储。"""
import json
import os
from pathlib import Path
from contextlib import closing

HERE = Path(__file__).resolve().parents[2]
SAMPLES = {
    '上门探访': ('门框与蓝色门牌清晰可见', '同一门口，长者在门边自然交流', '固定参照与对象在场相互印证，支持本次到访。'),
    '代购': ('委托单要求购买一袋大米', '交接单标注本单已交付，品名仅为食用油', '委托与最终交接清单的唯一品名不同，需核对是否有变更记录。'),
    '信息采集': ('台面上放有空白表单', '终端停留在登录页', '缺少本次填录或提交线索，无法确认采集进度。'),
    '健康监测': ('上臂佩戴测量袖带', '袖带与工作中的测量仪相连', '装置位置和工作状态相符，支持本次测量，无法核对读数。'),
    '全日托养': ('照护区床位旁摆放个人用品', '床位已使用，床边有配套餐具', '起居安排与使用痕迹支持托养，无法确认全天时长。'),
    '其他服务': ('房间内摆放空收纳盒', '仍只见收纳盒，未注明服务项目', '缺少具体项目说明，无法将物品与本次服务关联。'),
    '助洁服务': ('待清洗衣物放在清洗盆中', '同色衣物已晾起，盆边留有水迹', '衣物与晾晒状态相互印证，支持本次助洁。'),
    '区补清洁卫生服务': ('洗手盆边缘有明显水垢', '同一洗手盆边缘洁净，旁有湿刷', '目标表面的变化支持局部清洁，其他区域未覆盖。'),
    '康复护理': ('脚踏训练器放在座椅旁', '双脚放入踏板，固定带已扣合', '器具和双脚位置相符，支持训练准备及使用，次数无法确认。'),
    '日间托养': ('活动桌旁摆有拼图材料', '长者在桌边参与拼图活动', '场地、材料与参与状态支持日间活动，时长无法确认。'),
    '清洁卫生服务': ('墙角靠放一把扫帚', '仍只见墙角，目标区域未入镜', '扫帚的摆放无法说明本次清洁范围或处理结果。'),
    '高层建筑玻璃清洁': ('窗边展开伸缩刮水器', '同一窗面可见刮水轨迹和湿润窗槽', '专用工具与窗面处理痕迹相互印证，支持玻璃清洁。'),
}
LIMITED = {'信息采集','其他服务','清洁卫生服务'}


def card(path, number, service, phase, text):
    """以说明卡片代替真人照片。"""
    from PIL import Image, ImageDraw, ImageFont
    fonts = Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'
    def font(size, bold=False):
        return ImageFont.truetype(str(fonts/('msyhbd.ttc' if bold else 'msyh.ttc')),size)
    accent = '#2667c9' if phase=='开始' else '#007d73'
    image=Image.new('RGB',(960,630),'#f1f6fc')
    draw=ImageDraw.Draw(image)
    draw.rounded_rectangle((40,40,920,590),radius=30,fill='white')
    draw.rounded_rectangle((85,91,238,151),radius=16,fill=accent)
    draw.text((162,119),phase+'阶段',fill='white',font=font(27,True),anchor='mm')
    draw.text((870,122),f'SYN  /  {number:03}',fill='#64748b',font=font(25),anchor='rm')
    draw.text((85,205),service,fill='#142f4b',font=font(47,True))
    for line,offset in enumerate(range(0,len(text),21)):
        draw.text((85,307+line*54),text[offset:offset+21],fill='#334c67',font=font(35))
    draw.line((85,465,875,465),fill='#dce6ee',width=2)
    draw.text((85,499),'合成材料   /   情境示意',font=font(25),fill='#64748b')
    for i in range(2):
        x=765+60*i
        draw.rounded_rectangle((x,514,x+48,523),radius=4,fill=accent if i==int(phase=='结束') else '#dce6ee')
    image.save(path)


def samples(root):
    from audit import audit_core, catalog
    orders={}
    for i,category in enumerate(audit_core.SERVICE_NAMES,1):
        key=category.split('（')[0]
        oid=f'SYN-{i:03}'
        folder=root/'cards'/oid
        for phase,text in zip(('开始','结束'),SAMPLES[key][:2]):
            path=folder/phase/'01.png'
            if not path.exists():
                path.parent.mkdir(parents=True,exist_ok=True)
                card(path,i,key,phase,text)
        code=f'SAMPLE-{i:02}'
        row={'被服务人编码':code,'服务地址':f'示例社区 · {i:02} 号服务点','执行人编码':f'演示组 {(i-1)%3+1}',
             '服务开始时间':f'2026-12-15 {20-i:02}:00:00','服务结束时间':f'2026-12-15 {20-i:02}:30:00'}
        orders[oid]=catalog._build(oid,row,category,folder,{code:{'name':f'示例长者 {i:02}','年龄':68+i}})
    return orders


def simulated_result(category):
    key=category.split('（')[0]
    start,end,basis=SAMPLES[key]
    issue=key=='代购'
    service_level = (
        '有部分服务线索' if issue else
        '未见服务相关线索' if key=='信息采集' else
        '仅有弱关联线索' if key in ('其他服务','清洁卫生服务') else
        '有明确服务证据'
    )
    ids=['开始第1张','结束第1张']
    visual='发现疑点，建议人工复核' if issue else '证据不足' if key in LIMITED else '暂未发现明显疑点'
    observations=[]
    for phase,pid,fact in zip(('开始','结束'),ids,(start,end)):
        observations.append(dict(stage=phase,photo_id=pid,people_visible='无',
            suspected_older_adult='未观察到',face_visibility='未见人脸',
            staff_visible='无法判断',visible_facts=[fact]))
    service_refs=[] if service_level=='未见服务相关线索' else ids
    if issue:
        review=dict(status=visual,findings=[dict(type='委托与交付信息不一致',
            photo_evidence=ids,objective_basis=basis,confidence='中')],
            evidence_gaps=[],recommendation='核对委托单与最终交接记录是否存在变更。',
            recommendation_reference=dict(kind='照片观察',photo_ids=ids))
    elif visual=='证据不足':
        review=dict(status=visual,findings=[],evidence_gaps=[basis],
            recommendation='请补充本次服务的关联记录。',
            recommendation_reference=dict(kind='补充材料',photo_ids=[]))
    else:
        review=dict(status=visual,findings=[],evidence_gaps=[],
            recommendation='',recommendation_reference=None)
    return dict(
        schema_version='audit.v7',
        photo_observations=observations,
        elder_identity=dict(status='无法验证',basis='示例未提供可信身份底照。'),
        service_assessment=dict(level=service_level,basis=basis,photo_ids=service_refs,
            completion=dict(level='无法核验全程',
                basis='示例只提供两个阶段，无法核实连续过程或服务时长。',photo_ids=[])),
        scene_assessment=dict(relation_level='无法确认',change_level='缺乏直接对照',
            visual_anchors=[],comparisons=[],
            basis='演示卡片为情境文字，不包含可核对的真实场景锚点。',photo_ids=[]),
        photo_authenticity=dict(status='无法判断',
            basis='演示卡片无法核验原始照片是否存在翻拍或拼接。',photo_ids=[]),
        review_summary=review)


def create_demo(root):
    """在独立进程中初始化，所有路径限定在演示目录。"""
    root=Path(root).resolve()
    root.mkdir(exist_ok=True,parents=True)
    os.environ.pop('DEMO_BATCH_ROOT',None)
    os.environ.update(DEMO_ROOT=str(root),DEMO_DB=str(root/'demo.sqlite3'),
                      DEMO_CONFIG=str(root/'offline.json'),DEMO_ARCHIVE=str(root/'empty'),
                      AUDIT_MODEL='模拟回执',AUDIT_EXECUTOR='simulation',AUDIT_API_URL='offline://local')
    import app
    from audit import audit_core, batch_flow, store
    from audit.worker import AuditWorker
    from bridge.remote_job import model_payload, parse_json_response
    if store.DB!=root/'demo.sqlite3' or batch_flow.ROOT is not None or audit_core.CONFIG_FILE!=root/'offline.json':
        raise RuntimeError('演示环境未隔离，请在独立进程中启动')
    orders=samples(root)

    class DemoWorker(AuditWorker):
        def run_model(self,order,start,end,config,*,job_id=None):
            category=order['category']
            prompt=audit_core.build_prompt(category)
            model_payload(config,prompt,order['order_id'],category,{'开始':start,'结束':end})
            raw=json.dumps(simulated_result(category),ensure_ascii=False)
            return parse_json_response(raw),raw,{}

        def status(self):
            return dict(executor='simulation',api_reachable=False,bridge_enabled=False,
                        running_job=self.current_job,counts=store.job_counts(),last_error=self.last_error)

        def run(self):
            while not self.stop_event.wait(.4):
                try:
                    job=store.job_claim()
                    if job:
                        self.execute(job,audit_core.load_config())
                except Exception as exc:
                    self.last_error=str(exc)

        def seed(self):
            config=audit_core.load_config()
            with closing(store.connect()) as db,db:
                db.execute("UPDATE jobs SET state='queued',started_at=NULL WHERE state='running' AND version_no IS NULL")
            for oid,order in orders.items():
                if not store.version_latest(oid):
                    store.job_enqueue(oid,batch_flow.fingerprint(order,config),'auto')
            while job := store.job_claim():
                self.execute(job,config)

    app.app.state.samples=orders
    app.app.state.demo_worker=DemoWorker
    return app.app


if __name__=='__main__':
    import socket
    import uvicorn
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',8011))
        server = uvicorn.Server(uvicorn.Config(create_demo(HERE/'runs'/'offline-demo'),host='127.0.0.1',port=8011))
        server.run(sockets=[listener])
