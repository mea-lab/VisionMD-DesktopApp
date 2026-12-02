import numpy as np

from app.analysis.tasks._ps_hand_search import track_search_quality
from app.analysis.tasks._ps_wrist_localization import _participant, _wrist_observations, _wrist_track


def test_wrist_recovery_stays_with_selected_participant_and_hand():
    selected = np.array([0., 0., 200., 400.])
    bystander = selected + [240., 0., 240., 0.]
    points = np.full((17, 3), .9)
    points[:, :2] = [100., 200.]
    points[[9, 7, 10, 8], :2] = [[70., 160.], [100., 210.], [150., 220.], [130., 180.]]
    target_box = np.array([60., 135., 90., 168.])
    other_hand = np.array([135., 195., 170., 230.])
    observations = [(i, [(bystander, .99, points + [240, 0, 0]), (selected, .55, points)],
                     [(other_hand, .99, 0), (target_box, .4, 1)]) for i in range(0, 60, 2)]
    person = _participant(observations, fps=24, subject=selected)
    assert all(np.array_equal(box, selected) for _, box, _, _ in person)
    poses = _wrist_observations(person, "L", np.arange(0, 60, 2), fps=24)
    path = _wrist_track(observations, poses, fps=24, step=2, target_side=0)
    assert len(path) == len(observations)
    assert all(np.array_equal(box, target_box) for _, box, *_ in path)


def test_wrist_recovery_cannot_pass_on_pose_without_observed_hand_boxes():
    frames = np.arange(0, 60, 2)
    poses = np.tile([[35., 35., .9], [50., 60., .9], [95., 80., .9], [85., 60., .9]],
                    (len(frames), 1, 1))
    box = np.array([15., 15., 45., 45.])
    observations = [(frame, [], [(box, .8, 0)] if frame < 20 or frame >= 38 else [])
                    for frame in frames]
    path = _wrist_track(observations, poses, fps=24, step=2, target_side=0)
    track = [(frame, box) for frame, box, *_ in path]
    assert not any(20 <= frame < 38 for frame, _ in track)
    assert not track_search_quality(track, 60, 2, 24, np.array([0, 0, 120, 120]), 120, 120)["pass"]
