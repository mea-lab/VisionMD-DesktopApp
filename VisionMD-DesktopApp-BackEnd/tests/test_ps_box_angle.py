import copy
import json
import math
from rest_framework.test import APIRequestFactory
from app.views.update_ps_box_angle import update_ps_box_angle


def test_box_rotation_recalculates_from_original_without_changing_landmarks():
    angles = [30 * math.sin(2*math.pi*i/30) for i in range(180)]
    frames = [[[i, 1, 2, 3, 4, a]] for i,a in enumerate(angles)]
    data = {'landMarks': frames, 'allLandMarks': [[[1,2,0]]]*180,
            'landmark_fps':30, 'landmark_start_frame':60}
    initial = copy.deepcopy(data)
    def call(boxes, task_data=data):
        payload={'task_name':'Hand Pronation Right','start_time':2,'end_time':8,'task_data':task_data,'boxes':boxes}
        return update_ps_box_angle(APIRequestFactory().post('/', {'json_data':json.dumps(payload)}, format='multipart'))
    boxes={'90':{'angle':35,'baseline_angle':5},'91':{'angle':-175,'baseline_angle':175}}
    response=call(boxes)
    assert response.status_code == 200
    corrected=response.data['manual_ps_angle_correction']['corrected_angles']
    assert abs(corrected[30]-angles[30]-30)<1e-8
    assert abs(corrected[31]-angles[31]-10)<1e-8
    assert corrected[29]==angles[29]
    assert data == initial
    repeated=call(boxes, {**data, **response.data})
    assert repeated.data['manual_ps_angle_correction']['corrected_angles']==corrected
    assert call({'500':{'angle':0,'baseline_angle':0}}).status_code==400


def test_branch_offsets_apply_from_frame_and_can_be_undone():
    angles = [30 * math.sin(2*math.pi*i/30) for i in range(180)]
    data = {'landMarks': [[[i, 1, 2, 3, 4, a]] for i,a in enumerate(angles)],
            'landmark_fps':30, 'landmark_start_frame':60}
    original = copy.deepcopy(data)
    def call(branches, boxes=None):
        payload={'task_name':'Hand Pronation Left','start_time':2,'end_time':8,
                 'task_data':data,'boxes':boxes or {},'branch_edits':branches}
        return update_ps_box_angle(APIRequestFactory().post('/', {'json_data':json.dumps(payload)}, format='multipart'))
    edits=[{'frame':90,'offset':180},{'frame':120,'offset':-180}]
    response=call(edits, {'95':{'angle':20,'baseline_angle':0}})
    assert response.status_code == 200
    corrected=response.data['manual_ps_angle_correction']['corrected_angles']
    assert corrected[29] == angles[29]
    assert corrected[30] == angles[30]+180
    assert corrected[35] == angles[35]+200
    assert corrected[59] == angles[59]+180
    assert math.isclose(corrected[60], angles[60], abs_tol=1e-10)
    undone=call(edits[:-1]).data['manual_ps_angle_correction']['corrected_angles']
    assert undone[60] == angles[60]+180
    restored=call([]).data['manual_ps_angle_correction']['corrected_angles']
    assert restored == angles
    assert data == original
    assert call([{'frame':59,'offset':180}]).status_code == 400
    assert call([{'frame':240,'offset':180}]).status_code == 400
    assert call([{'frame':90,'offset':10}]).status_code == 400
