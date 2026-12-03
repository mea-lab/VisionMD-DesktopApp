import math
import sys
from pathlib import Path

import numpy as np

from app.analysis.tasks._lower_limb_tap import MP, repair_leg_swaps

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "batch_processing"))
from result_flags import hand_task_candidate, landmark_jump_fraction  # noqa: E402


def pose(left_x=400, right_x=600, lift=0):
    p = [[500.0, 100.0, 0.0] for _ in range(33)]
    for side, x in (("LEFT", left_x), ("RIGHT", right_x)):
        p[MP[f"{side}_HIP"]] = [x, 500.0, 0.0]
        p[MP[f"{side}_KNEE"]] = [x, 700.0 - (lift if side == "RIGHT" else 0), 0.0]
        p[MP[f"{side}_ANKLE"]] = [x, 900.0 - (lift if side == "RIGHT" else 0), 0.0]
        p[MP[f"{side}_HEEL"]] = [x - 10, 920.0, 0.0]
        p[MP[f"{side}_FOOT_INDEX"]] = [x + 30, 930.0, 0.0]
    return p


def test_brief_leg_swap_is_undone():
    frames = [pose(lift=10 * (i % 5)) for i in range(20)]
    for i in (8, 9, 10):
        frames[i] = pose(left_x=600, right_x=400, lift=10 * (i % 5))  # labels swapped
    fixed, swapped = repair_leg_swaps(frames)
    assert swapped == 3
    assert all(f[MP["LEFT_KNEE"]][0] == 400 for f in fixed)


def test_consistent_labels_are_untouched():
    frames = [pose(lift=30 * math.sin(i / 3)) for i in range(30)] + [[] for _ in range(3)]
    fixed, swapped = repair_leg_swaps(frames)
    assert swapped == 0 and fixed[-1] == []


def test_wrong_start_keeps_the_majority_labels():
    frames = [pose(left_x=600, right_x=400)] + [pose() for _ in range(10)]
    fixed, swapped = repair_leg_swaps(frames)
    assert swapped == 1 and fixed[0][MP["LEFT_KNEE"]][0] == 400


def test_hand_candidate_uses_top_of_person_box():
    c = hand_task_candidate({"bbox_xyxy": [100, 50, 300, 1050], "candidate_id": "c1"})
    assert c["bbox_xyxy"] == [100, 50, 300, 700] and c["person_bbox_xyxy"] == [100, 50, 300, 1050]


def test_jump_fraction_counts_large_jumps():
    steady = [[[100.0 + i, 200.0]] for i in range(50)]
    assert landmark_jump_fraction({"landMarks": steady}, 1000) == 0
    jumpy = [list(f) for f in steady]
    jumpy[20] = [[900.0, 900.0]]
    assert abs(landmark_jump_fraction({"landMarks": jumpy}, 1000) - 2 / 49) < 1e-9
