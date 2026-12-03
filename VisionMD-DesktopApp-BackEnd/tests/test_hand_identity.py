from types import SimpleNamespace as S

from app.analysis.detectors.hand_identity import HandIdentityTracker


def result(*hands):
    return S(hand_landmarks=[h[0] for h in hands], handedness=[[h[1]] for h in hands])


def hand(x, y, label='Right', score=.95):
    pts = [S(x=x, y=y)] + [S(x=x + .02 * ((i % 4) - 1), y=y - .05) for i in range(1, 21)]
    return pts, S(category_name=label, score=score)


def test_duplicate_right_labels_keep_physical_hand_when_order_changes():
    tracker = HandIdentityTracker('Right')
    assert tracker.select(result(hand(.3, .4), hand(.7, .6, 'Left')), 1000, 1000) == 0
    assert tracker.select(result(hand(.7, .6, score=.99), hand(.301, .4)), 1000, 1000) == 1


def test_side_label_flip_does_not_switch_to_other_hand():
    tracker = HandIdentityTracker('Right')
    tracker.select(result(hand(.3, .4)), 1000, 1000)
    assert tracker.select(result(hand(.7, .6), hand(.301, .4, 'Left')), 1000, 1000) == 1
    assert tracker.label_override_count == 1


def test_other_hand_only_is_missing_not_a_fallback():
    tracker = HandIdentityTracker('Right')
    tracker.select(result(hand(.3, .4)), 1000, 1000)
    assert tracker.select(result(hand(.7, .6)), 1000, 1000) is None
    assert tracker.select(result(hand(.302, .4)), 1000, 1000) == 0


def test_ambiguous_initial_or_tracked_candidates_are_missing():
    tracker = HandIdentityTracker('Right')
    assert tracker.select(result(hand(.3, .4), hand(.7, .6)), 1000, 1000) is None
    tracker.select(result(hand(.3, .4)), 1000, 1000)
    assert tracker.select(result(hand(.301, .4), hand(.302, .4)), 1000, 1000) is None


def test_left_hand_uses_same_association_and_missing_frames_preserve_anchor():
    tracker = HandIdentityTracker('Left')
    assert tracker.select(result(hand(.3, .4, 'Left')), 1000, 1000) == 0
    assert tracker.select(result(), 1000, 1000) is None
    assert tracker.select(result(hand(.301, .4, 'Right')), 1000, 1000) == 0


def test_hand_can_be_reacquired_after_raising_during_a_detection_gap():
    tracker = HandIdentityTracker('Right')
    tracker.select(result(hand(.3, .5)), 1000, 1000)
    assert tracker.select(result(), 1000, 1000) is None
    assert tracker.select(result(), 1000, 1000) is None
    # Hand travels more than the single-frame gate while detections are absent.
    assert tracker.select(result(hand(.3, .35), hand(.7, .6, 'Left')), 1000, 1000) == 0
    assert tracker.missed_frames == 0
    assert tracker.select(result(hand(.3, .349)), 1000, 1000) == 0


def test_repeated_rejections_do_not_permanently_lock_on_old_position():
    tracker = HandIdentityTracker('Right')
    tracker.select(result(hand(.3, .5)), 1000, 1000)
    assert tracker.select(result(hand(.3, .4)), 1000, 1000) is None
    assert tracker.select(result(hand(.3, .39)), 1000, 1000) == 0


def test_gap_gate_is_bounded_and_does_not_admit_distant_other_hand():
    tracker = HandIdentityTracker('Right')
    tracker.select(result(hand(.3, .4)), 1000, 1000)
    for _ in range(30):
        assert tracker.select(result(), 1000, 1000) is None
    assert tracker.select(result(hand(.7, .6)), 1000, 1000) is None
    assert tracker.select(result(hand(.301, .4)), 1000, 1000) == 0


def test_lost_track_reseeds_on_persistent_labelled_hand():
    # Seeded on a hand that then leaves the gate (e.g. a resting hand seen
    # edge-on); the labelled tapping hand elsewhere takes over after it has
    # been present for the re-seed window, not on a single frame.
    tracker = HandIdentityTracker('Right', reseed_frames=3)
    assert tracker.select(result(hand(.3, .8)), 1000, 1000) == 0
    assert tracker.select(result(hand(.6, .3)), 1000, 1000) is None
    assert tracker.select(result(hand(.6, .3)), 1000, 1000) is None
    assert tracker.select(result(hand(.6, .301)), 1000, 1000) == 0
    assert tracker.reseed_count == 1
    assert tracker.select(result(hand(.3, .8, 'Left'), hand(.601, .3)), 1000, 1000) == 1


def test_reseed_requires_a_stationary_candidate():
    tracker = HandIdentityTracker('Right', reseed_frames=3)
    tracker.select(result(hand(.3, .8)), 1000, 1000)
    for x in (.6, .1, .6, .1):
        assert tracker.select(result(hand(x, .3)), 1000, 1000) is None


def test_side_fallback_when_label_never_matches():
    # Only the requested hand is visible but MediaPipe labels it 'Left' in
    # every frame; it is on the image left of the crop, where a frontal
    # subject's right hand appears.
    tracker = HandIdentityTracker('Right', reseed_frames=3)
    assert tracker.select(result(hand(.3, .4, 'Left')), 1000, 1000) is None
    assert tracker.select(result(hand(.3, .4, 'Left')), 1000, 1000) is None
    assert tracker.select(result(hand(.3, .4, 'Left')), 1000, 1000) == 0
    assert tracker.side_fallback_count == 1
    assert tracker.select(result(hand(.301, .4, 'Left')), 1000, 1000) == 0


def test_side_fallback_never_takes_hand_on_the_other_side():
    tracker = HandIdentityTracker('Right', reseed_frames=2)
    for _ in range(5):
        assert tracker.select(result(hand(.7, .4, 'Left')), 1000, 1000) is None
