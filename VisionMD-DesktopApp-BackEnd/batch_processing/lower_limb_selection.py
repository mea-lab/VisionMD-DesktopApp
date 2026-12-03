"""Movement-based subject selection for leg agility and toe tapping batches.

Every YOLO person candidate is analysed by the task class; this module scores
how much each candidate's *task-side* leg performs a rhythmic tapping
movement, using that candidate's own MediaPipe landmarks (``allLandMarks``):

  target signal : leg agility -> knee lift (shoulder-midpoint to knee
                  distance below its rest value), in torso lengths;
                  toe tapping -> toe height above the same-side heel, in
                  shank lengths of the other leg.  (Same definitions as signal_version v2.)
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
MIN_AMPLITUDE = {"leg_agility": 0.10, "toe_tapping": 0.045}  # torso / shank lengths (0.045 shank ~ 0.15 foot)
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
    other = "LEFT" if side == "RIGHT" else "RIGHT"
    scale = float(np.median(np.linalg.norm(P[:, MP[f"{other}_KNEE"]] - P[:, MP[f"{other}_ANKLE"]], axis=1)))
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


LEG_CONF_EXCLUDE = 0.001
DUPLICATE_CORR = 0.7           # |correlation| above which two candidates move as one
DUPLICATE_PENALTY = 0.01
DUPLICATE_MAX_LAG_S = 0.3


def _band_signals(result, key, fps):
    """Band-passed target-movement signals of both legs for one candidate."""
    task = "leg_agility" if key.startswith("leg_agility") else "toe_tapping"
    P = _poses(result)
    if len(P) < 10 or np.isnan(P).all():
        return []
    out = []
    for side in ("LEFT", "RIGHT"):
        sig = _target_signal(P, task, side)
        if sig is not None and np.isfinite(sig).all():
            out.append(_band(sig, fps))
    return out


def _max_lagged_corr(a, b, max_lag):
    n = min(len(a), len(b))
    a, b = a[:n] - a[:n].mean(), b[:n] - b[:n].mean()
    best = 0.0
    for lag in range(-max_lag, max_lag + 1):
        x, y = (a[lag:], b[:n - lag]) if lag >= 0 else (a[:n + lag], b[-lag:])
        d = float(np.linalg.norm(x) * np.linalg.norm(y))
        if len(x) > 10 and d > 0:
            best = max(best, abs(float(np.dot(x, y)) / d))
    return best


def sharpness(video, bbox, frame_count, samples=5):
    """Median variance of the Laplacian inside the box over a few frames.
    A reflection in glass or a screen is a softer, lower-contrast copy of the
    person it reflects."""
    import cv2
    x1, y1, x2, y2 = (int(v) for v in bbox)
    cap = cv2.VideoCapture(str(video))
    vals = []
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int((k + 0.5) * frame_count / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        crop = cv2.cvtColor(frame[max(0, y1):y2, max(0, x1):x2], cv2.COLOR_BGR2GRAY)
        if crop.size:
            vals.append(float(cv2.Laplacian(crop, cv2.CV_64F).var()))
    cap.release()
    return float(np.median(vals)) if vals else 0.0


def _penalise(e, factor, flag):
    e["quality_score"] = round(e["quality_score"] * factor, 9)
    e["movement"]["selection_score"] = e["quality_score"]
    e["movement"][flag] = True


def apply_context_penalties(entries, info, key=None, video=None):
    """Context rules that need all candidates of a video.  Updates
    quality_score in place.

    1. Low YOLO leg confidence: when another accepted candidate has visible
       legs, a candidate whose knees/ankles YOLO barely sees (a framed
       picture, a sliver of a person) is effectively excluded.
    2. Edge box: down-weighted when another accepted candidate is fully
       inside the frame with visible legs (an examiner partly in view).
    3. Duplicates: two candidates whose leg signals are strongly correlated
       are the same movement seen twice (the patient and a reflection in
       glass or a screen).  The sharper image is kept; the softer one is
       down-weighted and marked ``duplicate_of``.
    """
    accepted = [e for e in entries if e.get("status") == "accepted" and e.get("movement")]
    legs_ok = lambda e: (e["candidate"].get("leg_keypoint_conf") or 0) >= MIN_LEG_KEYPOINT_CONF  # noqa: E731
    inside = lambda e: not touches_edge(e["candidate"]["bbox_xyxy"], info["width"], info["height"])  # noqa: E731

    if any(legs_ok(e) for e in accepted):
        for e in accepted:
            if not legs_ok(e):
                _penalise(e, LEG_CONF_EXCLUDE, "leg_conf_excluded")

    good_inside = {id(e) for e in accepted if inside(e) and legs_ok(e)}
    for e in accepted:
        if not inside(e) and any(i != id(e) for i in good_inside):
            _penalise(e, EDGE_PENALTY, "edge_penalty")

    if key is None or video is None or len(accepted) < 2:
        return
    fps = info["fps"]
    sigs = {id(e): _band_signals(e["result"], key, fps) for e in accepted}
    lag = int(round(DUPLICATE_MAX_LAG_S * fps))
    for i, a in enumerate(accepted):
        for b in accepted[i + 1:]:
            if not sigs[id(a)] or not sigs[id(b)]:
                continue
            r = max(_max_lagged_corr(x, y, lag) for x in sigs[id(a)] for y in sigs[id(b)])
            if r < DUPLICATE_CORR:
                continue
            for e in (a, b):
                if "sharpness" not in e["movement"]:
                    e["movement"]["sharpness"] = round(sharpness(video, e["candidate"]["bbox_xyxy"], info["frame_count"]), 2)
            keep, drop = (a, b) if a["movement"]["sharpness"] >= b["movement"]["sharpness"] else (b, a)
            if not drop["movement"].get("duplicate_of"):
                _penalise(drop, DUPLICATE_PENALTY, "duplicate_penalty")
                drop["movement"]["duplicate_of"] = keep["candidate"]["candidate_id"]
                drop["movement"]["duplicate_corr"] = round(r, 3)
                keep["movement"]["has_duplicate"] = drop["candidate"]["candidate_id"]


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
    if m.get("has_duplicate"):
        reasons.append(f"{m['has_duplicate']} moves in sync with the selected person "
                       "(reflection?); kept the sharper image")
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
