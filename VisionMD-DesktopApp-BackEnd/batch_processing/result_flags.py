"""Finger-tapping / hand-movement subject selection and review flags for the
batch, plus a landmark-jump flag shared by all batch tasks.

Hand tasks
  * The YOLO person box covers the whole body; a raised hand is then too small
    for MediaPipe's palm detector after the crop is resized, so the tapping
    hand is often never detected.  Hand tasks analyse the top HAND_BOX_TOP of
    the box: across 405 hand-validated clips the validated hand always lies in
    the top 61 % (95th percentile 40 %).
  * Candidates (people) are ranked by how much their chosen hand performs the
    task (detectors/moving_hand.py) times the YOLO person confidence and
    coverage, so a spurious "hand" found on furniture does not win.
"""
import copy

import numpy as np

HAND_TASKS = {"finger_tap_left", "finger_tap_right", "hand_movement_left", "hand_movement_right"}
HAND_BOX_TOP = 0.65
HAND_RUNNER_UP_RATIO = 1.5
LOW_HAND_COVERAGE = 0.5
# A frame "jumps" when an essential landmark moves more than JUMP_DISTANCE of
# the frame height since the previous frame; flag clips with more than
# JUMP_FRACTION of such frames.
JUMP_DISTANCE = 0.08
JUMP_FRACTION = 0.02


def hand_task_candidate(candidate):
    """Copy of a YOLO person candidate whose box is the top of the person."""
    out = copy.deepcopy(candidate)
    x1, y1, x2, y2 = out["bbox_xyxy"]
    out["bbox_xyxy"] = [x1, y1, x2, y1 + max(1, int(round((y2 - y1) * HAND_BOX_TOP)))]
    out["person_bbox_xyxy"] = [x1, y1, x2, y2]
    return out


def _chosen_hand(result):
    q = result.get("handSelectionQuality") or {}
    chosen = q.get("chosen")
    hands = q.get("hands") or []
    return q, (hands[chosen] if isinstance(chosen, int) and chosen < len(hands) else None)


def hand_selection_score(result, candidate):
    """Task movement of the chosen hand x person confidence x coverage."""
    _, hand = _chosen_hand(result)
    movement = float(hand["movement"]) if hand else 0.0
    return movement * float(candidate.get("mean_confidence") or 0) * float(candidate.get("coverage") or 0)


def landmark_jump_fraction(result, frame_height):
    """Share of frames where an essential landmark jumps > JUMP_DISTANCE x height."""
    frames = [np.asarray(f, dtype=float)[:, :2] for f in result.get("landMarks") or []
              if f and all(len(p) >= 2 for p in f)]
    if len(frames) < 3 or not frame_height:
        return 0.0
    width = min(len(f) for f in frames)
    stack = np.stack([f[:width] for f in frames])
    steps = np.linalg.norm(np.diff(stack, axis=0), axis=2).max(axis=1)
    return float((steps > JUMP_DISTANCE * frame_height).mean())


def jump_reason(result, frame_height):
    fraction = landmark_jump_fraction(result, frame_height)
    if fraction > JUMP_FRACTION:
        return (f"landmarks jump more than {JUMP_DISTANCE:.0%} of the frame height between frames "
                f"in {fraction:.0%} of frames (tracking unstable)")
    return None


def hand_review_reasons(task, selected, runner_up, info):
    side = "left" if task.endswith("left") else "right"
    q, hand = _chosen_hand(selected["result"])
    reasons = []
    if q.get("tie_doubtful"):
        reasons.append("both hands move similarly and MediaPipe's left/right label "
                       "picked the smaller movement or labels both hands the same; check the hand")
    if hand is not None and q.get("chosen_label_agrees") is False:
        reasons.append(f"MediaPipe labels the moving hand as the other side; check it is the {side} hand")
    if hand is not None and hand["coverage"] < LOW_HAND_COVERAGE:
        reasons.append(f"task hand detected in only {hand['coverage']:.0%} of frames")
    if runner_up is not None and selected.get("quality_score", 0) < HAND_RUNNER_UP_RATIO * runner_up.get("quality_score", 0):
        reasons.append("another person in the video also moves a hand; check the subject")
    jump = jump_reason(selected["result"], info.get("height"))
    if jump:
        reasons.append(jump)
    return reasons
