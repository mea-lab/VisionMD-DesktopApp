"""Compare candidate signal definitions for leg agility and toe tapping on one video.

Runs MediaPipe Pose Heavy once and scores every variant with the same
PeakfinderSignalAnalyzer the app uses:

  2D (image pixels, as used in the app)
    v1            legacy signal and torso normalization
    v2            signal_version "v2" (see app/analysis/tasks/_lower_limb_tap.py)
    v2_ankle      toe tapping only: toe lift relative to the ankle instead of the heel

  3D (MediaPipe pose_world_landmarks, metres, hip-centred; degrees for angles)
    world_lift    leg agility: knee height above the hip midpoint (m)
                  toe tapping: toe height above the heel (m)
    world_angle   leg agility: hip flexion (180 - trunk/thigh angle, deg)
                  toe tapping: ankle dorsiflexion (rest angle - shank/foot angle, deg)

Outputs <out>/<stem>_features.csv (one row per variant) and
<out>/<stem>_signals.png.

Example:
    python batch_processing/compare_lower_limb_signals.py \
        --video clip.mp4 --task leg_agility --side right --start 3 --end 13 \
        --bbox 400,120,600,900 --out comparison/
"""

import argparse
import csv
import math
import os
import sys

import cv2
import numpy as np

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_ROOT)

import mediapipe as mp  # noqa: E402
from mediapipe.tasks import python as mp_python  # noqa: E402
from mediapipe.tasks.python import vision  # noqa: E402

from app.analysis.tasks.base_task import BaseTask  # noqa: E402
from app.analysis.tasks._lower_limb_tap import MP, LowerLimbTapTask  # noqa: E402
from app.analysis.signal_analyzers.peakfinder_signal_analyzer import PeakfinderSignalAnalyzer  # noqa: E402

MODEL_PATH = os.path.join(BACKEND_ROOT, "app", "analysis", "models", "pose_landmarker_heavy.task")
KEY_FEATURES = [
    "MeanAmplitude", "CVAmplitude", "MeanSpeed", "MeanOpeningSpeed", "MeanClosingSpeed",
    "Frequency", "CVCycleDuration", "AmplitudeDecay", "VelocityDecay",
    "NumberofPauses", "numberofHesitations",
]


def make_task(task, side, version):
    cls = type("CompareTask", (LowerLimbTapTask,), {"SIDE": side.upper(), "MOVEMENT": task})
    t = cls()
    t.signal_version = version
    return t


def run_pose(video, start, end, bbox, rotation):
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS)
    detector = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=MODEL_PATH),
        running_mode=vision.RunningMode.VIDEO,
    ))
    start_idx, end_idx = round(fps * start), round(fps * end)
    cap.set(cv2.CAP_PROP_POS_FRAMES, start_idx)

    poses2d, world = [], []
    crop = None
    for idx in range(start_idx, end_idx):
        ok, frame = cap.read()
        if not ok:
            break
        rgb = BaseTask.correct_frame_orientation(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), rotation)
        if crop is None:
            h, w = rgb.shape[:2]
            if bbox:
                x, y, bw, bh = bbox
                crop = (max(0, int(x - 0.125 * bw)), max(0, int(y - 0.125 * bh)),
                        min(w, int(x + 1.125 * bw)), min(h, int(y + 1.125 * bh)))
            else:
                crop = (0, 0, w, h)
        x1, y1, x2, y2 = crop
        image = mp.Image(image_format=mp.ImageFormat.SRGB,
                         data=np.ascontiguousarray(rgb[y1:y2, x1:x2]).astype(np.uint8))
        res = detector.detect_for_video(image, int(idx / fps * 1000))
        if not res.pose_landmarks:
            poses2d.append(None)
            world.append(None)
            continue
        poses2d.append(res.pose_landmarks[0])
        world.append(np.array([[l.x, l.y, l.z] for l in res.pose_world_landmarks[0]]))
    cap.release()
    detector.close()
    return fps, crop, poses2d, world


def angle(a, b):
    cos = np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9)
    return math.degrees(math.acos(np.clip(cos, -1, 1)))


def world_signals(task, side, world):
    s = side.upper()
    lift, ang = [], []
    for w in world:
        if w is None:
            lift.append(np.nan)
            ang.append(np.nan)
            continue
        hip = w[MP[f"{s}_HIP"]]
        knee, ankle = w[MP[f"{s}_KNEE"]], w[MP[f"{s}_ANKLE"]]
        heel, toe = w[MP[f"{s}_HEEL"]], w[MP[f"{s}_FOOT_INDEX"]]
        shoulder_mid = (w[MP["LEFT_SHOULDER"]] + w[MP["RIGHT_SHOULDER"]]) / 2
        hip_mid = (w[MP["LEFT_HIP"]] + w[MP["RIGHT_HIP"]]) / 2
        # MediaPipe world y points down: height = -y.
        if task == "leg_agility":
            lift.append(hip_mid[1] - knee[1])
            ang.append(180 - angle(shoulder_mid - hip, knee - hip))
        else:
            lift.append(heel[1] - toe[1])
            ang.append(angle(knee - ankle, toe - ankle))
    lift, ang = (np.asarray(v, float) for v in (lift, ang))
    for v in (lift, ang):
        bad = np.isnan(v)
        if bad.any() and (~bad).any():
            v[bad] = np.interp(np.flatnonzero(bad), np.flatnonzero(~bad), v[~bad])
    if task == "toe_tapping":
        ang = np.nanpercentile(ang, 95) - ang  # dorsiflexion closes the shank/foot angle
    lift = lift - np.nanpercentile(lift, 5)
    return lift.tolist(), ang.tolist()


def analyze(raw, norm, start, end):
    try:
        out = PeakfinderSignalAnalyzer().analyze(raw_signal=raw, normalization_factor=norm,
                                                 start_time=start, end_time=end)
    except Exception as exc:  # keep comparing the remaining variants
        return None, None, f"error: {exc}"
    feats = out.get("radarTable")
    status = "ok" if feats else (out.get("featureEstimationQuality") or {}).get("status", "no cycles")
    return feats, out["linePlot"]["data"], status


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True)
    ap.add_argument("--task", choices=["leg_agility", "toe_tapping"], required=True)
    ap.add_argument("--side", choices=["left", "right"], required=True)
    ap.add_argument("--start", type=float, required=True)
    ap.add_argument("--end", type=float, required=True)
    ap.add_argument("--bbox", help="x,y,w,h of the subject in rotated video pixels (default: full frame)")
    ap.add_argument("--rotation", type=int, default=0)
    ap.add_argument("--out", default=".")
    args = ap.parse_args()

    bbox = [float(v) for v in args.bbox.split(",")] if args.bbox else None
    fps, crop, poses2d, world = run_pose(args.video, args.start, args.end, bbox, args.rotation)
    if not any(p is not None for p in poses2d):
        sys.exit("No pose detected in the selected interval.")

    v2 = make_task(args.task, args.side, "v2")
    essential, full = [], []
    for p in poses2d:
        if p is None:
            essential.append([])
            full.append([])
        else:
            essential.append(v2.essential_from_pose(p, crop))
            full.append(BaseTask.get_all_landmarks_coord(p, crop, crop))
    essential = BaseTask.interpolate_missing_landmarks(essential)
    full = BaseTask.interpolate_missing_landmarks(full)

    v1 = make_task(args.task, args.side, "v1")
    variants = {
        "v1": (v1.calculate_signal(essential), v1.calculate_normalization_factor(essential)),
        "v2": (v2.calculate_signal(essential), v2.calculate_normalization_factor(full)),
    }
    if args.task == "toe_tapping":
        ankle = MP[f"{args.side.upper()}_ANKLE"]
        with_ankle = [e[:3] + [f[ankle][:2]] if e and f else e for e, f in zip(essential, full)]
        variants["v2_ankle"] = (v2.calculate_signal(with_ankle), variants["v2"][1])
    world_lift, world_angle = world_signals(args.task, args.side, world)
    variants["world_lift"] = (world_lift, 1.0)
    variants["world_angle"] = (world_angle, 1.0)

    os.makedirs(args.out, exist_ok=True)
    stem = f"{os.path.splitext(os.path.basename(args.video))[0]}_{args.task}_{args.side}"
    rows, plots = [], {}
    for name, (raw, norm) in variants.items():
        feats, filtered, status = analyze(raw, norm, args.start, args.end)
        rows.append({"variant": name, "normalization": round(norm, 4), "status": status,
                     **{k: (feats or {}).get(k, "") for k in KEY_FEATURES}})
        plots[name] = filtered
        print(f"{name:12s} norm={norm:9.3f} {status:10s} " +
              " ".join(f"{k}={(feats or {}).get(k, float('nan')):.3g}" for k in KEY_FEATURES[:6]))

    csv_path = os.path.join(args.out, f"{stem}_features.csv")
    with open(csv_path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, axes = plt.subplots(len(plots), 1, figsize=(10, 2.2 * len(plots)), sharex=True)
        for ax, (name, data) in zip(np.atleast_1d(axes), plots.items()):
            if data is not None:
                t = np.linspace(args.start, args.end, len(data))
                ax.plot(t, data, lw=1)
            ax.set_ylabel(name, rotation=0, ha="right")
        np.atleast_1d(axes)[-1].set_xlabel("time (s)")
        fig.tight_layout()
        fig.savefig(os.path.join(args.out, f"{stem}_signals.png"), dpi=120)
    except ImportError:
        pass
    print(f"Wrote {csv_path}")


if __name__ == "__main__":
    main()
