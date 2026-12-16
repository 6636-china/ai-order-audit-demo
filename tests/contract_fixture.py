def example():
    return {
        'schema_version':'audit.v4',
        'elder_identity':{'status':'无法验证','basis':'无档案照片'},
        'service_relevance':{'level':'无法核验','visible_evidence':[],'limitations':[]},
        'photo_authenticity':{'status':'无法判断','basis':'画面局部遮挡','photo_ids':['开始第1张']},
        'scene_relation':{'level':'无法确认','visual_anchors':[],'evidence':[],'photo_ids':[]},
        'visual_screening_status':'暂未发现明显疑点',
        'service_process':{'level':'仅见人员或工具','observations':[]},
        'service_completion':{'level':'无法核验全程','basis':'仅有首尾照片','photo_ids':[]},
        'service_evidence_sufficiency':{'level':'缺少关键服务证据','basis':'缺少过程材料','photo_ids':[]},
        'people_summary':{'start_people_visible':'有','end_people_visible':'有','start_suspected_older_adult':'无法判断','end_suspected_older_adult':'无法判断','start_face_visibility':'未见人脸','end_face_visibility':'未见人脸','identity_comparison':'无法验证'},
        'staff_presence':{'start':'无法判断','end':'无法判断','interpretation':'无法判断'},
        'observable_changes':{'level':'缺乏直接对照','comparisons':[]},
        'rehabilitation_evidence':{'visible_activities':[],'visible_equipment':[],'cannot_verify':[]},
        'photo_observations':[{'stage':p,'photo_id':p+'第1张','people_visible':'有','suspected_older_adult':'无法判断','face_visibility':'未见人脸','visible_activity':[],'scene_description':['室内'],'evidence':['有人站立，拖把靠墙']} for p in ('开始','结束')],
        'potential_flags':[], 'evidence_gaps':['缺少过程材料'],
        'human_review_recommendation':'建议补充开始照片和结束照片之间的操作记录。','recommendation_reference':{'kind':'补充材料','photo_ids':[]}
    }
