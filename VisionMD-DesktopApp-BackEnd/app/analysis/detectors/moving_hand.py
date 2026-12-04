"""Pick the hand that performs the task, not the hand MediaPipe labels.

MediaPipe's left/right label is unreliable when the palm or the back of the
hand faces the camera (the finger-tapping / hand-movement pose): it often
gives the resting hand on the lap the requested label.  Instead, every
detected hand is followed as a physical-hand track for the whole clip, the
task signal is computed for each track, and the track with the largest
movement is kept.  The label only breaks near-ties, and decides when no hand
moves clearly.

Works on landmarks already mapped to frame coordinates, so it has no
MediaPipe dependency and can be unit-tested with synthetic tracks.
"""
import numpy as np

PALM = (0, 5, 9, 13, 17)
# A track's next detection must be within this many palm sizes of its last
# position, times (1 + missed frames), capped at GAP_CAP.
MAX_STEP = 1.5
GAP_CAP = 3
# Below this movement (normalised signal range x coverage) a hand is "not
# clearly moving"; the label then decides.
MIN_MOVEMENT = 0.1
# The runner-up counts as a near-tie at this fraction of the best movement.
TIE_RATIO = 0.5
# Track fragments join a hand only within this many palm sizes of its centre.
MERGE_DISTANCE = 3.0
# The label alone may pick a hand only if it is seen in this share of frames.
MIN_LABEL_COVERAGE = 0.3
# Hands seen in at least this share of frames are not penalised for gaps.
FULL_COVERAGE = 0.6


def frame_hands(detection_result, to_frame):
    """[(21 landmark [x, y, z] in frame coordinates, label, score), ...]."""
    out = []
    for i, landmarks in enumerate(detection_result.hand_landmarks):
        if len(landmarks) != 21 or i >= len(detection_result.handedness):
            continue
        labels = detection_result.handedness[i]
        if not labels:
            continue
        out.append((to_frame(landmarks), labels[0].category_name, float(labels[0].score)))
    return out


def _palm(points):
    xy = np.asarray([points[j][:2] for j in PALM], dtype=float)
    scale = float(np.median(np.linalg.norm(xy[1:] - xy[0], axis=1)))
    return xy.mean(axis=0), scale


def _build_tracks(frames):
    """Greedy frame-to-frame association into tracks of (frame, det index)."""
    tracks = []  # dicts: frames {f: det}, last_xy, last_scale, last_frame
    for f, hands in enumerate(frames):
        palms = [_palm(h[0]) for h in hands]
        pairs = []
        for d, (xy, scale) in enumerate(palms):
            if not np.isfinite(xy).all() or not scale > 1e-6:
                continue
            for t, tr in enumerate(tracks):
                if not .5 <= scale / tr["last_scale"] <= 2:
                    continue
                gap = f - tr["last_frame"] - 1
                step = float(np.linalg.norm(xy - tr["last_xy"])) / tr["last_scale"]
                if step <= MAX_STEP * min(1 + gap, GAP_CAP):
                    pairs.append((step, d, t))
        used_d, used_t = set(), set()
        for _, d, t in sorted(pairs):
            if d in used_d or t in used_t:
                continue
            used_d.add(d)
            used_t.add(t)
            tracks[t]["frames"][f] = d
            tracks[t]["last_xy"], tracks[t]["last_scale"] = palms[d]
            tracks[t]["last_frame"] = f
        for d, (xy, scale) in enumerate(palms):
            if d not in used_d and np.isfinite(xy).all() and scale > 1e-6:
                tracks.append({"frames": {f: d}, "last_xy": xy, "last_scale": scale,
                               "last_frame": f})
    return tracks


def _group_tracks(tracks, frames):
    """Join track fragments that never co-occur into physical hands.

    Two fragments seen in the same frame are different hands.  A fragment
    joins the spatially closest hand it does not overlap in time, and only if
    it lies within MERGE_DISTANCE palm sizes of that hand; otherwise it stays
    a separate hand (stitching distant detections would make the landmarks
    jump between places).
    """
    def centre(tr):
        palms = [_palm(frames[f][d][0]) for f, d in tr["frames"].items()]
        return (np.median([p[0] for p in palms], axis=0),
                float(np.median([p[1] for p in palms])))

    hands = []  # dicts: frames {f: d}, centres [xy], scales [s]
    for tr in sorted(tracks, key=lambda t: -len(t["frames"])):
        c, scale = centre(tr)
        best, best_distance = None, None
        for h in hands:
            if set(h["frames"]) & set(tr["frames"]):
                continue
            distance = float(np.linalg.norm(np.median(h["centres"], axis=0) - c)) / \
                max(np.median(h["scales"]), scale)
            if distance <= MERGE_DISTANCE and (best is None or distance < best_distance):
                best, best_distance = h, distance
        if best is not None:
            best["frames"].update(tr["frames"])
            best["centres"].append(c)
            best["scales"].append(scale)
        else:
            hands.append({"frames": dict(tr["frames"]), "centres": [c], "scales": [scale]})
    return hands


def select_moving_hand(frames, side, signal, fps=30.0):
    """Choose the task hand.

    frames: per frame, the list from ``frame_hands``.
    side:   'Left' or 'Right' (the requested hand).
    signal: function(21 landmarks) -> task distance (pixels).
    Returns (per-frame detection index or None, quality dict).
    """
    tracks = _build_tracks(frames)
    hands = _group_tracks(tracks, frames)
    n = max(len(frames), 1)
    summaries = []
    for h in hands:
        values, votes = [], []
        for f, d in h["frames"].items():
            points, label, score = frames[f][d]
            scale = _palm(points)[1]
            values.append(signal(points) / scale)
            votes.append(score if label == side else -score)
        values = np.asarray(values, dtype=float)
        movement = float(np.percentile(values, 95) - np.percentile(values, 5)) if len(values) > 1 else 0.0
        coverage = len(h["frames"]) / n
        # Down-weight hands seen in less than FULL_COVERAGE of the clip, and by
        # up to half those whose left/right label flickers (|vote| near 0):
        # short, inconsistently labelled fragments are often partial or false
        # detections with an inflated range.  A task hand raised for only part
        # of the clip still reaches a near-tie, which the label then decides.
        consistency = abs(float(np.mean(votes)))
        summaries.append({"movement": movement * min(1.0, coverage / FULL_COVERAGE) * (0.5 + 0.5 * consistency),
                          "range": movement,
                          "coverage": coverage, "label_vote": float(np.mean(votes)),
                          "frames": h["frames"]})
    quality = {"version": "visionmd-moving-hand-v1", "hand_count": len(summaries),
               "hands": [{k: round(v, 4) for k, v in s.items() if k != "frames"} for s in summaries]}
    if not summaries:
        quality.update(chosen=None, reason="no hand detected")
        return [None] * len(frames), quality

    ranked = sorted(range(len(summaries)), key=lambda i: -summaries[i]["movement"])
    best = ranked[0]
    tie_doubtful = False
    top = summaries[best]["movement"]
    matching = [i for i in ranked if summaries[i]["label_vote"] > 0
                and summaries[i]["coverage"] >= MIN_LABEL_COVERAGE]
    if top < MIN_MOVEMENT:
        # Nothing moves clearly: trust a well-tracked labelled hand, else give up.
        if not matching:
            quality.update(chosen=None, reason="no clearly moving hand and none labelled " + side)
            return [None] * len(frames), quality
        best, reason = matching[0], "no clearly moving hand; chose the hand labelled " + side
    elif len(ranked) > 1 and summaries[ranked[1]]["movement"] >= TIE_RATIO * top:
        # Near-tie: the stronger label vote decides.  Worth a review only if
        # the label overrode the larger movement or both hands carry the
        # same label.
        best = max(ranked[:2], key=lambda i: summaries[i]["label_vote"])
        votes = [summaries[i]["label_vote"] for i in ranked[:2]]
        tie_doubtful = best != ranked[0] or (votes[0] > 0) == (votes[1] > 0)
        reason = "two hands move similarly; label broke the tie"
    else:
        reason = "largest task movement"
    chosen = summaries[best]
    quality.update(chosen=best, reason=reason, tie_doubtful=tie_doubtful,
                   chosen_label_agrees=chosen["label_vote"] > 0,
                   needs_review=chosen["label_vote"] <= 0 or tie_doubtful)
    out = [None] * len(frames)
    for f, d in chosen["frames"].items():
        out[f] = d
    return out, quality
