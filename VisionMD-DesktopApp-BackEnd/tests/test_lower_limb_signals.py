"""Unit tests for the leg agility / toe tapping signal definitions (no video needed)."""

import math

import numpy as np
import pytest

from app.analysis.tasks._lower_limb_tap import MP, normalize_signal_version
from app.analysis.tasks.leg_agility_left import LegAgilityLeftTask
from app.analysis.tasks.leg_agility_right import LegAgilityRightTask
from app.analysis.tasks.toe_tapping_left import ToeTappingLeftTask
from app.analysis.tasks.toe_tapping_right import ToeTappingRightTask
from app.analysis.signal_analyzers.peakfinder_signal_analyzer import PeakfinderSignalAnalyzer

FPS = 30
DURATION = 8.0
LIFT_HZ = 1.0


def lift_profile(n=int(FPS * DURATION)):
    """Rest on the floor, then a quick lift every second: 0 at rest, 1 at max lift."""
    t = np.arange(n) / FPS
    phase = (t * LIFT_HZ) % 1.0
    return np.where(phase < 0.5, np.sin(phase / 0.5 * np.pi), 0.0)


def full_pose(knee_y, toe_y, heel_y=600.0, ankle_y=590.0, side="RIGHT"):
    frame = [[0.0, 0.0, 0.0] for _ in range(33)]
    frame[MP["LEFT_SHOULDER"]] = [180.0, 100.0, 0]
    frame[MP["RIGHT_SHOULDER"]] = [220.0, 100.0, 0]
    frame[MP["LEFT_HIP"]] = [185.0, 300.0, 0]
    frame[MP["RIGHT_HIP"]] = [215.0, 300.0, 0]
    frame[MP[f"{side}_KNEE"]] = [215.0, knee_y, 0]
    frame[MP[f"{side}_ANKLE"]] = [215.0, ankle_y, 0]
    frame[MP[f"{side}_HEEL"]] = [215.0, heel_y, 0]
    frame[MP[f"{side}_FOOT_INDEX"]] = [215.0, toe_y, 0]
    return frame


def essential(frame, side="RIGHT", movement="leg_agility", heel=False):
    shoulder_mid = [200.0, 100.0]
    hip_mid = [200.0, 300.0]
    target = frame[MP[f"{side}_KNEE" if movement == "leg_agility" else f"{side}_FOOT_INDEX"]][:2]
    e = [shoulder_mid, target, hip_mid]
    if heel:
        e.append(frame[MP[f"{side}_HEEL"]][:2])
    return e


def make(cls, version):
    task = cls()
    task.signal_version = version
    return task


def peak_alignment(signal, lift):
    """Correlation between the task signal and the true lift profile."""
    return float(np.corrcoef(signal, lift)[0, 1])


@pytest.mark.parametrize("cls", [LegAgilityRightTask, LegAgilityLeftTask])
def test_leg_agility_v2_peaks_at_max_lift_v1_is_inverted(cls):
    side = cls.SIDE
    lift = lift_profile()
    frames = [full_pose(knee_y=420 - 80 * l, toe_y=640, side=side) for l in lift]
    ess = [essential(f, side) for f in frames]

    v1 = make(cls, "v1").calculate_signal(ess)
    v2 = make(cls, "v2").calculate_signal(ess)

    assert peak_alignment(v1, lift) < -0.99  # legacy: largest at rest
    assert peak_alignment(v2, lift) > 0.99   # v2: largest at maximum lift
    assert min(v2) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("cls", [ToeTappingRightTask, ToeTappingLeftTask])
def test_toe_tapping_v2_follows_toe_lift_and_ignores_trunk_sway(cls):
    side = cls.SIDE
    n = int(FPS * DURATION)
    lift = lift_profile(n)
    # Trunk sways at 0.3 Hz: the shoulders move 25 px (more than the 15 px toe
    # lift) while the feet stay planted.
    sway = 25 * np.sin(2 * np.pi * 0.3 * np.arange(n) / FPS)
    ess = []
    for l, s in zip(lift, sway):
        f = full_pose(knee_y=420, toe_y=600 - 15 * l, heel_y=600, side=side)
        e = essential(f, side, "toe_tapping", heel=True)
        e[0] = [200.0, 100.0 + s]
        ess.append(e)

    v2 = make(cls, "v2").calculate_signal(ess)
    assert peak_alignment(v2, lift) > 0.99

    v1 = make(cls, "v1").calculate_signal(ess)
    assert abs(peak_alignment(v1, lift)) < 0.9  # legacy shoulder reference is contaminated


def test_toe_tapping_v2_requires_heel():
    frames = [essential(full_pose(420, 600), movement="toe_tapping") for _ in range(10)]
    with pytest.raises(Exception, match="heel"):
        make(ToeTappingRightTask, "v2").calculate_signal(frames)


@pytest.mark.parametrize("cls", [LegAgilityRightTask, ToeTappingRightTask])
def test_v1_normalization_is_same_for_essential_and_full_pose(cls):
    """The landmark-edit endpoint passes full 33-point frames; v1 used to read
    nose/eye coordinates from them instead of shoulders and hips."""
    frames = [full_pose(knee_y=420, toe_y=600) for _ in range(5)]
    movement = cls.MOVEMENT
    ess = [essential(f, "RIGHT", movement) for f in frames]
    task = make(cls, "v1")
    assert task.calculate_normalization_factor(ess) == pytest.approx(200.0)
    assert task.calculate_normalization_factor(frames) == pytest.approx(200.0)


def test_v2_leg_agility_scale_is_robust_torso_length():
    frames = [full_pose(knee_y=420, toe_y=600) for _ in range(40)]
    # A 3-frame spike (hips mis-detected low) is removed by the median filter.
    for f in frames[10:13]:
        f[MP["LEFT_HIP"]][1] = f[MP["RIGHT_HIP"]][1] = 500.0
    task = make(LegAgilityRightTask, "v2")
    assert task.calculate_normalization_factor(frames) == pytest.approx(200.0)
    # Same factor from essential frames (initial run) and full frames (edit endpoint).
    assert task.calculate_normalization_factor([essential(f) for f in frames[20:]]) == pytest.approx(200.0)


def test_v2_toe_tapping_scale_is_other_leg_shank():
    # Tapping (right) leg: knee y=420, ankle y=590 (170 px).
    # Other (left) leg: knee y=400, ankle y=580 (180 px), one outlier frame.
    frames = []
    for knee_y in (400, 400, 400, 400, 400, 200):
        f = full_pose(knee_y=420, toe_y=560, heel_y=600, ankle_y=590, side="RIGHT")
        f[MP["LEFT_KNEE"]] = [185.0, float(knee_y), 0]
        f[MP["LEFT_ANKLE"]] = [185.0, 580.0, 0]
        frames.append(f)
    assert make(ToeTappingRightTask, "v2").calculate_normalization_factor(frames) == pytest.approx(180.0)
    # Mirror: a left-foot task uses the right shank (here 170 px).
    assert make(ToeTappingLeftTask, "v2").calculate_normalization_factor(frames) == pytest.approx(170.0)


def test_v2_toe_tapping_scale_ignores_toe_lift():
    """The foot length shrinks in the image as the forefoot lifts; the scale
    must not depend on the tapping."""
    lift = lift_profile()
    def pose(toe_y):
        f = full_pose(knee_y=420, toe_y=toe_y, heel_y=600)
        f[MP["LEFT_KNEE"]], f[MP["LEFT_ANKLE"]] = [185.0, 420.0, 0], [185.0, 590.0, 0]
        return f
    still = [pose(600) for _ in lift]
    # The tapping knee/ankle also shift slightly; the other leg does not.
    tapping = [pose(600 - 30 * l) for l in lift]
    for f, l in zip(tapping, lift):
        f[MP["RIGHT_KNEE"]][1] -= 5 * l
    task = make(ToeTappingRightTask, "v2")
    assert task.calculate_normalization_factor(tapping) == pytest.approx(
        task.calculate_normalization_factor(still))


def test_v2_toe_tapping_scale_errors_without_full_pose():
    frames = [essential(full_pose(420, 600), movement="toe_tapping", heel=True) for _ in range(5)]
    with pytest.raises(ValueError, match="shank-length"):
        make(ToeTappingRightTask, "v2").calculate_normalization_factor(frames)


def test_signal_version_validation():
    assert normalize_signal_version(None) == "v2"
    assert normalize_signal_version("V2") == "v2"
    with pytest.raises(ValueError):
        normalize_signal_version("v3")


def test_v2_leg_agility_cycles_match_lifts_end_to_end():
    lift = lift_profile()
    frames = [full_pose(knee_y=420 - 80 * l, toe_y=640) for l in lift]
    ess = [essential(f) for f in frames]
    task = make(LegAgilityRightTask, "v2")
    out = PeakfinderSignalAnalyzer().analyze(
        raw_signal=task.calculate_signal(ess),
        normalization_factor=task.calculate_normalization_factor(frames),
        start_time=0.0, end_time=DURATION,
    )
    features = out["radarTable"]
    assert features is not None
    assert len(out["peaks"]["time"]) >= int(DURATION * LIFT_HZ) - 1
    # Each detected peak should sit at a lift maximum (phase 0.25 s in each 1 s cycle).
    peak_phases = [(t * LIFT_HZ) % 1.0 for t in out["peaks"]["time"]]
    assert all(abs(p - 0.25) < 0.1 for p in peak_phases)
    assert features["MeanAmplitude"] == pytest.approx(80 / 200, rel=0.2)


def test_enlarged_box_keeps_feet_at_frame_bottom():
    from app.analysis.tasks.base_task import BaseTask; enlarge_bounding_box = BaseTask.enlarge_bounding_box
    # Person box touching the bottom and right of a 1920x1080 frame.
    box = {'x': 1500, 'y': 113, 'width': 420, 'height': 967}
    e = enlarge_bounding_box(box, 1920, 1080)
    assert e['x'] + e['width'] == 1920 and e['y'] + e['height'] == 1080
    assert e['x'] <= box['x'] and e['y'] <= box['y']
    # Box well inside the frame gets the full 12.5 % margin on every side.
    e = enlarge_bounding_box({'x': 400, 'y': 200, 'width': 400, 'height': 400}, 1920, 1080)
    assert e == {'x': 350, 'y': 150, 'width': 500, 'height': 500}
