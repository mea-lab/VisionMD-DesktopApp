import math
import sys
from pathlib import Path

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "batch_processing"))
from result_flags import hand_task_candidate, landmark_jump_fraction  # noqa: E402


def test_hand_candidate_uses_top_of_person_box():
    c = hand_task_candidate({"bbox_xyxy": [100, 50, 300, 1050], "candidate_id": "c1"})
    assert c["bbox_xyxy"] == [100, 50, 300, 700] and c["person_bbox_xyxy"] == [100, 50, 300, 1050]


def test_jump_fraction_counts_large_jumps():
    steady = [[[100.0 + i, 200.0]] for i in range(50)]
    assert landmark_jump_fraction({"landMarks": steady}, 1000) == 0
    jumpy = [list(f) for f in steady]
    jumpy[20] = [[900.0, 900.0]]
    assert abs(landmark_jump_fraction({"landMarks": jumpy}, 1000) - 2 / 49) < 1e-9
