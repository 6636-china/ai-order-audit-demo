"""Synthetic audit receipts used only by offline regression tests."""
def example():
    """Frozen audit.v4 receipt for legacy-task and historical-display tests."""
    return {
        'schema_version':'audit.v4',
        'photo_observations':[
            {'stage':'开始','photo_id':'开始第1张','people_visible':'有',
             'suspected_older_adult':'无法判断','face_visibility':'未见人脸',
             'visible_activity':['合成场景'],'scene_description':['合成场景'],'evidence':['合成场景']},
            {'stage':'结束','photo_id':'结束第1张','people_visible':'有',
             'suspected_older_adult':'无法判断','face_visibility':'未见人脸',
             'visible_activity':['合成场景'],'scene_description':['合成场景'],'evidence':['合成场景']}
        ],
        'service_process':{'level':'仅见人员或工具','observations':[]},
        'service_evidence_sufficiency':{'level':'缺少关键服务证据','basis':'缺少过程材料','photo_ids':[]},
        'service_completion':{'level':'无法核验全程','basis':'仅有首尾照片','photo_ids':[]},
        'visual_screening_status':'证据不足','potential_flags':[],
        'evidence_gaps':['缺少本次服务关联材料'],'human_review_recommendation':'请补充本次服务的关联记录。',
        'recommendation_reference':{'kind':'补充材料','photo_ids':[]},
        'elder_identity':{'status':'无法验证','basis':'未提供可信档案底照。'},
        'service_relevance':{'level':'无法核验','basis':'无法建立服务关联','photo_ids':[],'visible_evidence':[],'limitations':['缺少可核验记录']},
        'photo_authenticity':{'status':'无法判断','basis':'合成照片无法核验原图。','photo_ids':[]},
        'scene_relation':{'level':'无法确认','visual_anchors':[],'evidence':['合成场景不可比'],'photo_ids':[]},
        'people_summary':{'start_people_visible':'有','end_people_visible':'有',
            'start_suspected_older_adult':'无法判断','end_suspected_older_adult':'无法判断',
            'start_face_visibility':'未见人脸','end_face_visibility':'未见人脸','identity_comparison':'无法验证'},
        'staff_presence':{'start':'无法判断','end':'无法判断','interpretation':'无法确认出镜人员岗位。'},
        'observable_changes':{'level':'无法判断','comparisons':[]},
        'rehabilitation_evidence':{'visible_activities':[],'visible_equipment':[],'cannot_verify':[]}
    }


def v7_example():
    """Current audit.v7 receipt with one fact source per photo and assessment."""
    return {
        'schema_version':'audit.v7',
        'photo_observations':[
            {'stage':'开始','photo_id':'开始第1张','people_visible':'有',
             'suspected_older_adult':'无法判断','face_visibility':'未见人脸',
             'staff_visible':'无法判断','visible_facts':['合成服务对象和用品线索']},
            {'stage':'结束','photo_id':'结束第1张','people_visible':'有',
             'suspected_older_adult':'无法判断','face_visibility':'未见人脸',
             'staff_visible':'无法判断','visible_facts':['合成服务结果线索']}
        ],
        'elder_identity':{'status':'无法验证','basis':'本次未提供可信档案底照，无法确认照片人物是否为订单对应老人。'},
        'service_assessment':{
            'level':'有部分服务线索','basis':'可见线索与本单服务有关，但尚不足以确认全部关键环节。',
            'photo_ids':['开始第1张','结束第1张'],
            'completion':{'level':'无法核验全程','basis':'静态照片不能证明完整操作过程或服务时长。','photo_ids':[]}
        },
        'scene_assessment':{
            'relation_level':'无法确认','change_level':'缺乏直接对照',
            'visual_anchors':[],'comparisons':[],
            'basis':'开始与结束照片缺少可比固定锚点，无法确认场景关系或前后变化。',
            'photo_ids':[]
        },
        'photo_authenticity':{'status':'无法判断','basis':'合成样例无法核验原始照片是否存在翻拍或拼接。','photo_ids':[]},
        'review_summary':{
            'status':'证据不足','findings':[],
            'evidence_gaps':['缺少能够将可见线索与本次服务明确关联的材料。'],
            'recommendation':'请补充本次服务的关联记录。',
            'recommendation_reference':{'kind':'补充材料','photo_ids':[]}
        }
    }
