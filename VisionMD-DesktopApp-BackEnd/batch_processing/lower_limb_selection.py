"""Movement-based subject selection for leg agility and toe tapping batches.

Every YOLO person candidate is analysed by the task class; this module scores
how much each candidate's *task-side* leg performs a rhythmic tapping
movement, using that candidate's own MediaPipe landmarks (``allLandMarks``):

  target signal : leg agility -> knee lift (shoulder-midpoint to knee
                  distance below its rest value), in torso lengths;
                  toe tapping -> toe height above the same-side heel, in
                  foot lengths.  (Same definitions as signal_version v2.)
  amplitude     : 5th-95th percentile range of the 0.5-5 Hz band-passed
                  signal.
  periodicity   : highest normalised autocorrelation at lags 0.2-2 s.
  selectivity   : target-side amplitude / other-side amplitude.  The patient
                  moves one leg; an examiner or a reflection moves neither or
                  both.

  movement_score = amplitude * periodicity * min(selectivity, 4)

The candidate with the highest score is selected.  Selection problems are not
guessed away: ``review_reasons`` lists every condition that needs a human
look (close runner-up, low selectivity, weak movement, box touching the
frame edge, low YOLO leg-keypoint confidence).
"""

import math

import numpy as np
from scipy.ndimage import median_filter
from scipy.signal import butter, sosfiltfilt

LOWER_LIMB_TASKS = {"leg_agility_left", "leg_agility_right", "toe_tapping_left", "toe_tapping_right"}

MP = {"LEFT_SHOULDER": 11, "RIGHT_SHOULDER": 12, "LEFT_HIP": 23, "RIGHT_HIP": 24,
      "LEFT_KNEE": 25, "RIGHT_KNEE": 26, "LEFT_ANKLE": 27, "RIGHT_ANKLE": 28,
      "LEFT_HEEL": 29, "RIGHT_HEEL": 30, "LEFT_FOOT_INDEX": 31, "RIGHT_FOOT_INDEX": 32}

# Review thresholds (provisional; see the pilot notes in the README).
RUNNER_UP_RATIO = 1.5          # best score must exceed the runner-up by this factor
MIN_SELECTIVITY = 1.0
MIN_AMPLITUDE = {"leg_agility": 0.10, "toe_tapping": 0.15}   # torso / foot lengths
MIN_PERIODICITY = 0.3
MIN_LEG_KEYPOINT_CONF = 0.3
EDGE_MARGIN = 2                # pixels


def _side(key):
    return "LEFT" if key.endswith("_left") else "RIGHT"


def _other(side):
    return "RIGHT" if side == "LEFT" else "LEFT"


def _poses(result):
    frames = result.get("allLandMarks") or []
    arr = np.full((len(frames), 33, 2), np.nan)
    for i, f in enumerate(frames):
        if f and len(f) >= 33:
            arr[i] = np.asarray([p[:2] for p in f[:33]], float)
    for j in range(33):
        for k in range(2):
            col = arr[:, j, k]
            bad = np.isnan(col)
            if bad.any() and (~bad).any():
                col[bad] = np.interp(np.flatnonzero(bad), np.flatnonzero(~bad), col[~bad])
    return arr


def _target_signal(P, task, side):
    pick = lambda name: P[:, MP[f"{side}_{name}"]]  # noqa: E731
    if task == "leg_agility":
        sh = (P[:, MP["LEFT_SHOULDER"]] + P[:, MP["RIGHT_SHOULDER"]]) / 2
        hip = (P[:, MP["LEFT_HIP"]] + P[:, MP["RIGHT_HIP"]]) / 2
        torso = np.linalg.norm(sh - hip, axis=1)
        scale = float(np.percentile(median_filter(torso, size=15, mode="nearest"), 97.5))
        d = np.linalg.norm(sh - pick("KNEE"), axis=1)
        return (np.percentile(d, 95) - d) / scale if scale > 0 else None
    heel, toe = pick("HEEL"), pick("FOOT_INDEX")
    scale = float(np.median(np.linalg.norm(heel - toe, axis=1)))
    return (heel[:, 1] - toe[:, 1]) / scale if scale > 0 else None


def _band(x, fps):
    nyq = fps / 2
    hi = min(5.0, 0.9 * nyq)
    if len(x) < 3 * fps or hi <= 0.5:
        return x - np.mean(x)
    sos = butter(2, [0.5, hi], btype="band", fs=fps, output="sos")
    return sosfiltfilt(sos, x)


def _periodicity(x, fps):
    x = x - x.mean()
    denom = float(np.dot(x, x))
    if denom <= 0:
        return 0.0
    ac = np.correlate(x, x, mode="full")[len(x) - 1:] / denom
    lo, hi = int(0.2 * fps), min(int(2.0 * fps), len(ac) - 1)
    return float(max(0.0, ac[lo:hi + 1].max())) if hi > lo else 0.0


def movement_metrics(result, key, fps):
    task = "leg_agility" if key.startswith("leg_agility") else "toe_tapping"
    side = _side(key)
    P = _poses(result)
    if len(P) < 10 or np.isnan(P).all():
        return {"movement_score": 0.0, "error": "no landmarks"}
    out = {}
    for label, s in (("target", side), ("other", _other(side))):
        sig = _target_signal(P, task, s)
        if sig is None or not np.isfinite(sig).all():
            out[label] = (0.0, 0.0)
            continue
        b = _band(sig, fps)
        out[label] = (float(np.percentile(b, 95) - np.percentile(b, 5)), _periodicity(b, fps))
    amp, per = out["target"]
    other_amp = out["other"][0]
    selectivity = amp / other_amp if other_amp > 1e-9 else (4.0 if amp > 0 else 0.0)
    return {
        "amplitude": round(amp, 4),
        "periodicity": round(per, 4),
        "other_side_amplitude": round(other_amp, 4),
        "selectivity": round(selectivity, 3),
        "movement_score": round(amp * per * min(selectivity, 4.0), 5),
    }


LOW_LEG_CONF_PENALTY = 0.1


def selection_score(movement, candidate):
    """Rank score: movement_score, strongly down-weighted when YOLO barely
    sees the candidate's knees/ankles.  Reflections (glass, TV screens) and
    slivers of an examiner at the frame edge produced exactly this pattern in
    the full run, while every real subject had leg confidence > 0.9."""
    score = movement.get("movement_score", 0.0) or 0.0
    conf = candidate.get("leg_keypoint_conf")
    if conf is not None and conf < MIN_LEG_KEYPOINT_CONF:
        score *= LOW_LEG_CONF_PENALTY
    return round(score, 6)


def touches_edge(bbox, width, height):
    x1, y1, x2, y2 = bbox
    return x1 <= EDGE_MARGIN or x2 >= width - EDGE_MARGIN


EDGE_PENALTY = 0.01


def apply_context_penalties(entries, info):
    """Down-weight a candidate whose box touches the left/right frame edge
    when another accepted candidate is fully inside the frame with visible
    legs (an examiner partly in view at the edge beat the centred patient in
    4 of 1,183 full-run videos; 0.1 was not enough for one of them).
    Updates quality_score in place."""
    accepted = [e for e in entries if e.get("status") == "accepted" and e.get("movement")]
    good_inside = {
        id(e) for e in accepted
        if not touches_edge(e["candidate"]["bbox_xyxy"], info["width"], info["height"])
        and (e["candidate"].get("leg_keypoint_conf") or 0) >= MIN_LEG_KEYPOINT_CONF
    }
    for e in accepted:
        if touches_edge(e["candidate"]["bbox_xyxy"], info["width"], info["height"]) \
                and any(i != id(e) for i in good_inside):
            e["quality_score"] = round(e["quality_score"] * EDGE_PENALTY, 6)
            e["movement"]["selection_score"] = e["quality_score"]
            e["movement"]["edge_penalty"] = True


def leg_keypoint_confidence(observations):
    """Mean YOLO (COCO) confidence of knees and ankles over a track."""
    vals = [float(np.mean(o["keypoints"][13:17, 2])) for o in observations
            if o.get("keypoints") is not None and len(o["keypoints"]) >= 17]
    return round(float(np.mean(vals)), 3) if vals else None


def review_reasons(key, selected, runner_up, info):
    task = "leg_agility" if key.startswith("leg_agility") else "toe_tapping"
    m, c = selected["movement"], selected["candidate"]
    reasons = []
    if not (selected.get("result") or {}).get("radarTable"):
        reasons.append("no complete movement cycles; features were not computed")
    if runner_up is not None:
        rank = lambda mv: mv.get("selection_score", mv.get("movement_score", 0.0))  # noqa: E731
        best, second = rank(m), rank(runner_up["movement"])
        if second > 0 and best < RUNNER_UP_RATIO * second:
            reasons.append(f"runner-up {runner_up['candidate']['candidate_id']} scores within "
                           f"{RUNNER_UP_RATIO}x ({second:.4g} vs {best:.4g})")
    if m.get("selectivity", 0) < MIN_SELECTIVITY:
        reasons.append(f"task-side leg moves less than the other leg (selectivity {m.get('selectivity')})")
    if m.get("amplitude", 0) < MIN_AMPLITUDE[task]:
        reasons.append(f"weak movement (amplitude {m.get('amplitude')} < {MIN_AMPLITUDE[task]})")
    if m.get("periodicity", 0) < MIN_PERIODICITY:
        reasons.append(f"not rhythmic (periodicity {m.get('periodicity')} < {MIN_PERIODICITY})")
    if touches_edge(c["bbox_xyxy"], info["width"], info["height"]):
        reasons.append("selected box touches the left/right frame edge")
    conf = c.get("leg_keypoint_conf")
    if conf is not None and conf < MIN_LEG_KEYPOINT_CONF:
        reasons.append(f"low YOLO knee/ankle confidence ({conf})")
    return reasons


def save_selection_overlay(video, info, entries, selected, path):
    """Middle frame with every candidate box; the selected one in green."""
    import cv2
    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_FRAMES, info["frame_count"] // 2)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        return None
    for e in entries:
        c = e.get("candidate")
        if not c:
            continue
        x1, y1, x2, y2 = (int(v) for v in c["bbox_xyxy"])
        chosen = selected is not None and c["candidate_id"] == selected["candidate"]["candidate_id"]
        color = (0, 200, 0) if chosen else (0, 0, 255) if e.get("status") == "accepted" else (128, 128, 128)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 6 if chosen else 3)
        m = e.get("movement") or {}
        label = (f"{c['candidate_id'][-3:]} s={m.get('movement_score', 0):.3g} "
                 f"a={m.get('amplitude', 0):.2f} sel={m.get('selectivity', 0):.1f}"
                 if m else f"{c['candidate_id'][-3:]} {e.get('status')}")
        cv2.putText(frame, label, (x1 + 5, max(30, y1 + 35)), cv2.FONT_HERSHEY_SIMPLEX, 1.1, color, 3)
    scale = 960 / max(frame.shape[:2])
    frame = cv2.resize(frame, None, fx=scale, fy=scale)
    cv2.imwrite(str(path), frame)
    return str(path)
