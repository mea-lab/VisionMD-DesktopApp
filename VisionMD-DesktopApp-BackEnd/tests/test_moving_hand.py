"""Choosing the hand that performs the task, regardless of MediaPipe labels."""
import math

import numpy as np

from app.analysis.detectors.moving_hand import select_moving_hand


def hand(cx, cy, opening=0.0, size=40.0):
    """21 points: wrist, palm MCPs at ~size, thumb/index tips apart by opening."""
    pts = [[cx, cy, 0.0] for _ in range(21)]
    for j, dx in zip((5, 9, 13, 17), (-15, -5, 5, 15)):
        pts[j] = [cx + dx, cy - size, 0.0]
    pts[4] = [cx - 20 - opening / 2, cy - 1.5 * size, 0.0]
    pts[8] = [cx - 20 + opening / 2, cy - 1.5 * size, 0.0]
    for k in (12, 16):
        pts[k] = [cx, cy - 2 * size, 0.0]
    return pts


def tap_distance(p):
    return math.dist(p[4][:2], p[8][:2])


def clip(n=120, tapper_label='Left', rester_label='Right', tapper_seen=1.0):
    frames = []
    for f in range(n):
        hands = [(hand(600, 800), rester_label, .95)]  # resting hand on the lap
        if (f % 100) / 100 < tapper_seen:
            opening = 40 * (1 + math.sin(2 * math.pi * 3 * f / 30))  # 3 Hz taps
            hands.append((hand(300, 300, opening), tapper_label, .9))
        frames.append(hands)
    return frames


def test_moving_hand_wins_even_when_resting_hand_carries_the_label():
    idx, q = select_moving_hand(clip(tapper_label='Left', rester_label='Right'), 'Right', tap_distance)
    assert all(i == 1 for i in idx)
    assert q["chosen_label_agrees"] is False and q["needs_review"]


def test_moving_hand_with_matching_label_is_not_flagged():
    idx, q = select_moving_hand(clip(tapper_label='Right', rester_label='Left'), 'Right', tap_distance)
    assert all(i == 1 for i in idx)
    assert q["chosen_label_agrees"] and not q["needs_review"]


def test_only_resting_hand_detected_is_not_used_for_the_other_side():
    frames = [[(hand(600, 800), 'Left', .95)] for _ in range(60)]
    idx, q = select_moving_hand(frames, 'Right', tap_distance)
    assert idx == [None] * 60 and q["chosen"] is None


def test_distant_fragments_are_not_stitched_into_one_hand():
    # A hand at one place, then (never overlapping) a detection far away.
    frames = [[(hand(300, 300, 40 * (f % 2)), 'Right', .9)] if f < 30 else
              [(hand(1500, 300), 'Right', .9)] for f in range(60)]
    idx, q = select_moving_hand(frames, 'Right', tap_distance)
    assert q["hand_count"] == 2
    assert all(i == 0 for i in idx[:30]) and all(i is None for i in idx[30:])
