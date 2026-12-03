"""Compare leg agility / toe tapping signal and scale definitions on a set of clips.

Stages (each cached, so later stages can be re-run without re-processing video):
  1. extract : MediaPipe Pose Heavy on every clip -> <out>/landmarks/<clip>.npz
               (2D pixels for 33 points, visibility, world landmarks, fps)
  2. score   : every signal x scale combination through the app's
               PeakfinderSignalAnalyzer -> <out>/features.csv (one row per
               clip x variant)
  3. summary : subject-level PD vs control separation (AUC, Cohen's d),
               left/right agreement (Spearman) and failure rate per variant
               -> <out>/summary.csv

Clip names follow <study>_<subject>_<visit>_<LA|TT>_<L|R>.mp4 and the group is
the top-level folder (e.g. PDL, RBD_CON). Clips are assumed pre-trimmed to the
task, so the whole clip is analysed.

Example:
    python batch_processing/lower_limb_signal_study.py --root ~/Downloads/LegAgility_ToeTapping \
        --groups PDL RBD_CON --visit V1 --subjects-per-group 12 --seed 7 --out study/ --workers 6
"""

import argparse
import csv
import glob
import json
import math
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_ROOT)
sys.path.insert(0, os.path.dirname(__file__))

TASKS = {"LA": "leg_agility", "TT": "toe_tapping"}
SIDES = {"L": "left", "R": "right"}
FEATURES = [
    "MeanAmplitude", "CVAmplitude", "MeanSpeed", "MeanRMSVelocity", "MeanOpeningSpeed",
    "MeanClosingSpeed", "Frequency", "MeanCycleDuration", "CVCycleDuration",
    "AmplitudeDecay", "VelocityDecay", "NumberofPauses", "numberofHesitations",
]
# Features whose value depends on the spatial scale.
SPATIAL = {"MeanAmplitude", "MeanSpeed", "MeanRMSVelocity", "MeanOpeningSpeed", "MeanClosingSpeed"}


# ---------------------------------------------------------------------- #
# Clip selection
# ---------------------------------------------------------------------- #
def parse_clip(path, root):
    name = os.path.splitext(os.path.basename(path))[0]
    parts = name.split("_")
    group = os.path.relpath(path, root).split(os.sep)[0]
    if len(parts) >= 5 and parts[-4] in ("ON", "OFF") and parts[-3].isdigit():
        # DBS naming: <id>_DBS_<ON|OFF>_<date>_<task>_<side>; stimulation state is the "visit".
        subject, visit = "_".join(parts[:-4]), parts[-4]
    else:
        subject, visit = "_".join(parts[:-3]), parts[-3]
    return {"clip": name, "path": path, "group": group, "subject": subject,
            "visit": visit, "task": parts[-2], "side": parts[-1]}


def select_clips(root, groups, visit, per_group, seed, exclude_subjects=()):
    clips = [parse_clip(p, root) for g in groups for p in glob.glob(os.path.join(root, g, "*", "*.mp4"))]
    clips = [c for c in clips if c["subject"] not in set(exclude_subjects)]
    clips = [c for c in clips if c["task"] in TASKS and c["side"] in SIDES and (not visit or c["visit"] == visit)]
    rng = random.Random(seed)
    chosen = []
    for g in groups:
        by_subject = {}
        for c in clips:
            if c["group"] == g:
                by_subject.setdefault(c["subject"], []).append(c)
        # Only subjects with all four clips (LA/TT x L/R) so left/right and tasks are paired.
        complete = sorted(s for s, cs in by_subject.items() if len({(c["task"], c["side"]) for c in cs}) == 4)
        for s in rng.sample(complete, min(per_group, len(complete))):
            chosen.extend(sorted(by_subject[s], key=lambda c: c["clip"]))
    return chosen


# ---------------------------------------------------------------------- #
# Stage 1: landmarks
# ---------------------------------------------------------------------- #
def extract_one(clip, out_dir):
    import cv2
    import mediapipe as mp
    from compare_lower_limb_signals import MODEL_PATH
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision

    path = os.path.join(out_dir, "landmarks", clip["clip"] + ".npz")
    if os.path.exists(path):
        return path
    cap = cv2.VideoCapture(clip["path"])
    fps = cap.get(cv2.CAP_PROP_FPS)
    detector = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=MODEL_PATH),
        running_mode=vision.RunningMode.VIDEO,
    ))
    xy, vis, world, idx = [], [], [], 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        res = detector.detect_for_video(image, int(idx / fps * 1000))
        idx += 1
        if not res.pose_landmarks:
            xy.append(np.full((33, 2), np.nan))
            vis.append(np.zeros(33))
            world.append(np.full((33, 3), np.nan))
            continue
        lms = res.pose_landmarks[0]
        xy.append([[l.x * w, l.y * h] for l in lms])
        vis.append([l.visibility for l in lms])
        world.append([[l.x, l.y, l.z] for l in res.pose_world_landmarks[0]])
    cap.release()
    detector.close()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    np.savez_compressed(path, xy=np.array(xy, float), vis=np.array(vis, float),
                        world=np.array(world, float), fps=fps)
    return path


# ---------------------------------------------------------------------- #
# Stage 2: signals, scales, features
# ---------------------------------------------------------------------- #
def _fill(a):
    a = np.array(a, float)
    bad = np.isnan(a)
    if bad.all():
        return a
    if bad.any():
        a[bad] = np.interp(np.flatnonzero(bad), np.flatnonzero(~bad), a[~bad])
    return a


def _median_filter(x, k=15):
    from scipy.ndimage import median_filter
    return median_filter(x, size=k, mode="nearest")


def build_variants(data, task, side):
    """Return {signal_name: raw_signal} and {scale_name: factor} for one clip."""
    from app.analysis.tasks._lower_limb_tap import MP
    from compare_lower_limb_signals import make_task, world_signals

    s = side.upper()
    o = "LEFT" if s == "RIGHT" else "RIGHT"
    xy = data["xy"]
    xy = np.stack([np.stack([_fill(xy[:, j, k]) for k in range(2)], -1) for j in range(33)], 1)
    P = lambda name: xy[:, MP[name]]  # noqa: E731
    sh_mid = (P("LEFT_SHOULDER") + P("RIGHT_SHOULDER")) / 2
    hip_mid = (P("LEFT_HIP") + P("RIGHT_HIP")) / 2
    hip, knee, ankle = P(f"{s}_HIP"), P(f"{s}_KNEE"), P(f"{s}_ANKLE")
    heel, toe = P(f"{s}_HEEL"), P(f"{s}_FOOT_INDEX")
    dist = lambda a, b: np.linalg.norm(a - b, axis=1)  # noqa: E731

    # Signals: the app's v1 / v2 (via the task class) plus alternatives.
    ess = [[list(a), list(t), list(b), list(h)] for a, t, b, h in
           zip(sh_mid, knee if task == "leg_agility" else toe, hip_mid, heel)]
    signals = {
        "v1": make_task(task, side, "v1").calculate_signal(ess),
        "v2": make_task(task, side, "v2").calculate_signal(ess),
    }
    if task == "leg_agility":
        lift = hip[:, 1] - knee[:, 1]           # knee height relative to same-side hip
        signals["hip_ref"] = (lift - np.percentile(lift, 5)).tolist()
    else:
        lift = ankle[:, 1] - toe[:, 1]
        signals["ankle_ref"] = (lift - np.percentile(lift, 5)).tolist()
        # Keep heel / whole-foot lift but exclude trunk sway: reference the
        # toe to the same-side knee or hip instead of the heel or shoulder.
        for name, ref in (("knee_ref", knee), ("hip_ref", hip)):
            lift = ref[:, 1] - toe[:, 1]
            signals[name] = (lift - np.percentile(lift, 5)).tolist()
    world = [None if np.isnan(w).any() else w for w in data["world"]]
    if any(w is not None for w in world):
        signals["world_lift"], signals["world_angle"] = world_signals(task, side, world)

    torso = dist(sh_mid, hip_mid)
    scales = {
        "torso_mean": float(np.mean(torso)),                                   # app v1
        "torso_p975": float(np.percentile(_median_filter(torso), 97.5)),       # app v2 (leg agility), FT/HM convention
        "shank": float(np.median(dist(knee, ankle))),                          # same side
        "shank_other": float(np.median(dist(P(f"{o}_KNEE"), P(f"{o}_ANKLE")))),  # app v2 (toe tapping)
        "thigh": float(np.median(dist(hip, knee))),
    }
    if task == "toe_tapping":
        scales["foot"] = float(np.median(dist(heel, toe)))
    return signals, scales


def score_one(clip, out_dir):
    from compare_lower_limb_signals import analyze

    data = dict(np.load(os.path.join(out_dir, "landmarks", clip["clip"] + ".npz")))
    fps = float(data["fps"])
    n = len(data["xy"])
    duration = n / fps
    task, side = TASKS[clip["task"]], SIDES[clip["side"]]
    meta = {k: clip[k] for k in ("clip", "group", "subject", "visit", "task", "side")}
    detected = float(np.mean(~np.isnan(data["xy"][:, 0, 0])))
    s = side.upper()
    from app.analysis.tasks._lower_limb_tap import MP
    joints = [MP[f"{s}_KNEE"], MP[f"{s}_ANKLE"], MP[f"{s}_HEEL"], MP[f"{s}_FOOT_INDEX"]]
    meta.update(detected_fraction=round(detected, 3),
                mean_leg_visibility=round(float(np.mean(data["vis"][:, joints])), 3))

    signals, scales = build_variants(data, task, side)
    rows = []
    for sig, raw in signals.items():
        if sig.startswith("world"):
            pairs = [("metric", 1.0)]
        elif sig == "v1":
            pairs = [("torso_mean", scales["torso_mean"])]
        else:
            pairs = list(scales.items())
        for scale, factor in pairs:
            feats, _, status = analyze(raw, factor, 0.0, duration)
            rows.append({**meta, "signal": sig, "scale": scale, "variant": f"{sig}|{scale}",
                         "factor": round(factor, 4), "status": status,
                         **{f: (feats or {}).get(f, "") for f in FEATURES}})
    return rows


# ---------------------------------------------------------------------- #
# Stage 3: summary
# ---------------------------------------------------------------------- #
def auc(pos, neg):
    from scipy.stats import mannwhitneyu
    if len(pos) < 3 or len(neg) < 3:
        return np.nan
    return mannwhitneyu(pos, neg).statistic / (len(pos) * len(neg))


def cohen_d(a, b):
    a, b = np.asarray(a), np.asarray(b)
    sp = math.sqrt(((len(a) - 1) * a.var(ddof=1) + (len(b) - 1) * b.var(ddof=1)) / (len(a) + len(b) - 2))
    return (a.mean() - b.mean()) / sp if sp else np.nan


def summarize(rows, pd_group, control_group):
    from scipy.stats import spearmanr
    out = []
    keys = sorted({(r["task"], r["variant"]) for r in rows})
    for task, variant in keys:
        rs = [r for r in rows if r["task"] == task and r["variant"] == variant]
        fail = np.mean([r["status"] != "ok" for r in rs])
        ok = [r for r in rs if r["status"] == "ok"]
        for feat in FEATURES:
            signal, scale = variant.split("|")
            if feat not in SPATIAL and not (signal == "v1" or scale in ("shank", "metric")):
                continue  # scale does not change non-spatial features; report once per signal
            by_subj = {}
            for r in ok:
                by_subj.setdefault((r["group"], r["subject"]), {})[r["side"]] = float(r[feat])
            pd_vals = [np.mean(list(v.values())) for (g, _), v in by_subj.items() if g == pd_group]
            co_vals = [np.mean(list(v.values())) for (g, _), v in by_subj.items() if g == control_group]
            paired = [(v["L"], v["R"]) for v in by_subj.values() if "L" in v and "R" in v]
            rho = spearmanr(*zip(*paired)).statistic if len(paired) >= 5 else np.nan
            a = auc(co_vals, pd_vals)
            out.append({
                "task": task, "variant": variant, "feature": feat,
                "fail_rate": round(fail, 3), "n_pd": len(pd_vals), "n_control": len(co_vals),
                "pd_median": round(float(np.median(pd_vals)), 4) if pd_vals else "",
                "control_median": round(float(np.median(co_vals)), 4) if co_vals else "",
                # AUC for control > PD; 0.5 = no separation, distance from 0.5 is what matters.
                "auc_control_gt_pd": round(a, 3),
                "separation": round(abs(a - 0.5) * 2, 3) if not np.isnan(a) else "",
                "cohen_d": round(cohen_d(co_vals, pd_vals), 3) if len(pd_vals) > 2 and len(co_vals) > 2 else "",
                "lr_spearman": round(rho, 3) if not np.isnan(rho) else "",
            })
    return out


def load_scores(path):
    """CSV with columns subject, visit, task (LA/TT), side (L/R), score."""
    with open(path) as fh:
        return {(r["subject"], r["visit"], r["task"], r["side"]): float(r["score"]) for r in csv.DictReader(fh)}


def score_correlations(rows, scores):
    """Side-level Spearman between each feature and the clinician item score
    (3.7 for toe tapping, 3.8 for leg agility), PD and controls pooled."""
    from scipy.stats import spearmanr
    out = []
    for task, variant in sorted({(r["task"], r["variant"]) for r in rows}):
        signal, scale = variant.split("|")
        rs = [r for r in rows if r["task"] == task and r["variant"] == variant and r["status"] == "ok"]
        for feat in FEATURES:
            if feat not in SPATIAL and not (signal == "v1" or scale in ("shank", "metric")):
                continue
            pairs = [(float(r[feat]), scores[k]) for r in rs
                     if (k := (r["subject"], r["visit"], r["task"], r["side"])) in scores]
            if len(pairs) < 8 or len({s for _, s in pairs}) < 2:
                continue
            x, y = zip(*pairs)
            res = spearmanr(x, y)
            out.append({"task": task, "variant": variant, "feature": feat, "n_sides": len(pairs),
                        "n_nonzero_score": sum(s > 0 for s in y),
                        "spearman": round(res.statistic, 3), "p": round(res.pvalue, 4)})
    return out


def write_csv(path, rows):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--groups", nargs="+", default=["PDL", "RBD_CON"],
                    help="PD group then control group; a single group skips the PD-vs-control summary")
    ap.add_argument("--visit", default="V1")
    ap.add_argument("--subjects-per-group", type=int, default=12)
    ap.add_argument("--exclude-from", nargs="*",
                    help="selected_clips.json files of earlier runs; their subjects are excluded (held-out runs)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", required=True)
    ap.add_argument("--scores", help="optional CSV: subject, visit, task (LA/TT), side (L/R), score")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    exclude = set()
    for path in args.exclude_from or []:
        with open(path) as fh:
            exclude |= {parse_clip(c + ".mp4", ".")["subject"] for c in json.load(fh)}
    clips = select_clips(os.path.expanduser(args.root), args.groups, args.visit,
                         args.subjects_per_group, args.seed, exclude)
    with open(os.path.join(args.out, "selected_clips.json"), "w") as fh:
        json.dump([c["clip"] for c in clips], fh, indent=1)
    print(f"{len(clips)} clips from {len({c['subject'] for c in clips})} subjects")

    with ProcessPoolExecutor(args.workers) as ex:
        futures = {ex.submit(extract_one, c, args.out): c for c in clips}
        for i, f in enumerate(as_completed(futures), 1):
            f.result()
            print(f"extract {i}/{len(clips)} {futures[f]['clip']}", flush=True)

    rows = []
    with ProcessPoolExecutor(args.workers) as ex:
        for f in as_completed([ex.submit(score_one, c, args.out) for c in clips]):
            rows.extend(f.result())
    rows.sort(key=lambda r: (r["clip"], r["variant"]))
    write_csv(os.path.join(args.out, "features.csv"), rows)

    print(f"Wrote {args.out}/features.csv")
    if len(args.groups) == 2:
        write_csv(os.path.join(args.out, "summary.csv"), summarize(rows, *args.groups))
        print(f"Wrote {args.out}/summary.csv")
    if args.scores:
        corr = score_correlations(rows, load_scores(args.scores))
        if corr:
            write_csv(os.path.join(args.out, "score_correlations.csv"), corr)
            print(f"Wrote {args.out}/score_correlations.csv")


if __name__ == "__main__":
    main()
